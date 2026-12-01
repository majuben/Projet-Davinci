"""Ingestion locale (`brain import`, §6.B) & web durcie anti-SSRF (`fetch_source`, Jalon 3)."""

from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import httpx
from pypdf import PdfReader

from brain.core.service import BrainService
from brain.domain.models import Source, SourceSegment
from brain.domain.ontology import (
    ActorKind,
    CaptureChannel,
    DomainSensitivity,
    ExtractionPolicy,
    SourceType,
    generate_uuidv7,
)
from brain.domain.state_machine import assert_actor_may_resolve
from brain.security.secrets_scanner import scan_and_handle_secrets
from brain.security.ssrf_guard import (
    DnsResolver,
    default_dns_resolver,
    safe_fetch_bytes,
)
from brain.storage.vault_fs import FrozenSource, read_utf8_exact


class IngestionError(RuntimeError):
    """Erreur levée lors de l'import d'un document local ou du téléchargement d'une URL."""


@dataclass(frozen=True)
class ImportResult:
    source: Source
    segments: list[SourceSegment]
    frozen: FrozenSource
    attachment_sha256: str | None


@dataclass(frozen=True)
class FetchResult:
    """Résultat de `fetch_source(url)` après garde-fou SSRF, extraction texte et figeage L0."""

    source: Source
    segments: list[SourceSegment]
    frozen: FrozenSource
    requested_url: str
    final_url: str
    resolved_ip: str
    content_type: str


class _ReadableHTMLParser(HTMLParser):
    """Extracteur HTML -> texte lisible en Python pur (ignore scripts, styles et SVG)."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})
    _BLOCK_TAGS = frozenset(
        {"p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if t == "title":
            self._in_title = False
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def _html_to_text(html_body: str) -> str:
    parser = _ReadableHTMLParser()
    parser.feed(html_body)
    parser.close()
    title = " ".join("".join(parser.title_parts).split()).strip()
    raw_lines = [line.strip() for line in "".join(parser.text_parts).splitlines()]
    non_empty = [ln for ln in raw_lines if ln]
    body = "\n\n".join(non_empty)
    if title:
        return f"# {title}\n\n{body}" if body else f"# {title}"
    return body


def _extract_pdf_text(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append(f"## Page {idx}\n\n{txt}")
    return "\n\n".join(pages)


def _default_policy(source_type: SourceType, suffix: str) -> ExtractionPolicy:
    if suffix == ".pdf" or source_type in (SourceType.BOOK_CHAPTER, SourceType.TEXTBOOK):
        return ExtractionPolicy.PASSAGES_ONLY
    if source_type in (SourceType.USER_NOTE, SourceType.VOICE_TRANSCRIPT):
        return ExtractionPolicy.OWN_SEGMENTS
    return ExtractionPolicy.ALL_SEGMENTS


def import_local(
    service: BrainService,
    path: Path,
    *,
    actor_id: str,
    box_id: str | None = None,
    source_type: SourceType | None = None,
    source_origin: str | None = None,
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
    extraction_policy: ExtractionPolicy | None = None,
) -> ImportResult:
    """Importe un fichier local (`.md`, `.txt`, `.pdf`) via le canal humain (`brain import`, §6.B)."""
    actor_row = service.store._get_actor(actor_id)
    assert_actor_may_resolve(
        ActorKind(actor_row.actor_kind),
        bool(actor_row.may_resolve),
        "import_local",
    )

    resolved = path.resolve()
    if not resolved.is_file():
        raise IngestionError(f"Fichier introuvable : {resolved}")

    suffix = resolved.suffix.lower()
    effective_type = source_type or (
        SourceType.BOOK_CHAPTER if suffix == ".pdf" else SourceType.OFFICIAL_DOC
    )
    effective_policy = extraction_policy or _default_policy(effective_type, suffix)

    if suffix in (".md", ".txt"):
        extracted_text = read_utf8_exact(resolved)
        is_binary = False
    elif suffix == ".pdf":
        extracted_text = _extract_pdf_text(resolved)
        is_binary = True
    else:
        raise IngestionError(
            f"Format non supporté pour `brain import` : '{suffix}' (attendu .md, .txt ou .pdf)."
        )

    if not extracted_text.strip():
        raise IngestionError(f"Aucun texte exploitable extrait de {resolved.name}.")

    # Contrôle secrets AVANT de copier le binaire dans attachments/ (zéro fichier orphelin)
    scan_and_handle_secrets(extracted_text, redact=False)

    sid = generate_uuidv7()
    _, box_row = service._get_store_for_box(box_id)
    is_sensitive_box = bool(box_row and box_row.is_sensitive)
    box_slug = box_row.slug if box_row else None

    attachment_path: str | None = None
    attachment_sha256: str | None = None
    if is_binary:
        attachment_path, attachment_sha256 = service.vault.store_attachment(
            resolved,
            source_id=sid,
            sensitive_box_slug=box_slug if is_sensitive_box else None,
        )

    origin = source_origin or f"file:{resolved.name}"
    source, segments, frozen = service.capture_and_freeze(
        extracted_text,
        source_type=effective_type,
        capture_channel=CaptureChannel.IMPORT_LOCAL,
        actor_id=actor_id,
        source_origin=origin,
        box_id=box_id,
        sensitivity_level=sensitivity_level,
        extraction_policy=effective_policy,
        attachment_path=attachment_path,
        source_id=sid,
        metadata={"original_filename": resolved.name},
    )
    return ImportResult(
        source=source,
        segments=segments,
        frozen=frozen,
        attachment_sha256=attachment_sha256,
    )


def _extract_web_text(body_bytes: bytes, *, content_type: str, encoding: str) -> str:
    try:
        decoded = body_bytes.decode(encoding, errors="replace")
    except LookupError:
        decoded = body_bytes.decode("utf-8", errors="replace")

    lower_ct = content_type.lower()
    if "html" in lower_ct or decoded.lstrip().lower().startswith(("<!doctype html", "<html")):
        return _html_to_text(decoded)
    return decoded


def fetch_source(
    service: BrainService,
    url: str,
    *,
    actor_id: str,
    box_id: str | None = None,
    source_type: SourceType = SourceType.WEB_CLIP,
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
    extraction_policy: ExtractionPolicy = ExtractionPolicy.ALL_SEGMENTS,
    allowed_domains: list[str] | None = None,
    max_bytes: int | None = None,
    dns_resolver: DnsResolver = default_dns_resolver,
    transport: httpx.BaseTransport | None = None,
) -> FetchResult:
    """Télécharge une URL côté serveur sous garde-fou SSRF puis fige la source en L0 (§6.B & §7.1)."""
    service.store._get_actor(actor_id)
    effective_allowlist = (
        allowed_domains if allowed_domains is not None else service.settings.fetch_allowed_domains
    )
    effective_max_bytes = (
        service.settings.fetch_max_bytes if max_bytes is None else max_bytes
    )

    payload = safe_fetch_bytes(
        url,
        allowed_domains=effective_allowlist,
        max_bytes=effective_max_bytes,
        timeout_seconds=service.settings.fetch_timeout_seconds,
        dns_resolver=dns_resolver,
        transport=transport,
    )
    extracted = _extract_web_text(
        payload.body_bytes,
        content_type=payload.content_type,
        encoding=payload.encoding,
    )
    if not extracted.strip():
        raise IngestionError(f"Aucun texte exploitable extrait de '{payload.final_url}'.")

    # Contrôle secrets avant figeage L0 + anti-auto-citation via CaptureChannel.FETCH_SOURCE (`unverified_web`)
    scan_and_handle_secrets(extracted, redact=False)

    source, segments, frozen = service.capture_and_freeze(
        extracted,
        source_type=source_type,
        capture_channel=CaptureChannel.FETCH_SOURCE,
        actor_id=actor_id,
        source_origin=payload.final_url,
        box_id=box_id,
        sensitivity_level=sensitivity_level,
        extraction_policy=extraction_policy,
        contains_external_paste=True,
        metadata={
            "requested_url": payload.requested_url,
            "final_url": payload.final_url,
            "resolved_ip": payload.resolved_ip,
            "content_type": payload.content_type,
        },
    )
    return FetchResult(
        source=source,
        segments=segments,
        frozen=frozen,
        requested_url=payload.requested_url,
        final_url=payload.final_url,
        resolved_ip=payload.resolved_ip,
        content_type=payload.content_type,
    )
