"""Ingestion locale (`brain import`, §6.B) : Markdown, TXT et PDF avec archivage binaire."""

from dataclasses import dataclass
from pathlib import Path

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
from brain.storage.vault_fs import FrozenSource, read_utf8_exact


class IngestionError(RuntimeError):
    """Erreur levée lors de l'import d'un document local."""


@dataclass(frozen=True)
class ImportResult:
    source: Source
    segments: list[SourceSegment]
    frozen: FrozenSource
    attachment_sha256: str | None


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
