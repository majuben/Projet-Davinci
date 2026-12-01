"""Gestionnaire du Vault Obsidian v1.2.1 (Unicode NFC + LF, frontmatter L0 immuable, silos sensibles)."""

import hashlib
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from brain.config import BrainSettings
from brain.domain.models import SourceSegment
from brain.domain.ontology import (
    AuthorVoice,
    ClockFn,
    DomainSensitivity,
    SegmentOriginKind,
    SegmentSpeaker,
    SourceType,
    derive_segment_voice,
    format_utc_iso,
    generate_uuidv7,
    utc_now,
)
from brain.storage.event_store import EventStore

_FENCED_QUOTE_RE = re.compile(r"^```quote\s*$")
_FENCED_END_RE = re.compile(r"^```\s*$")


class VaultError(RuntimeError):
    """Erreur générique du système de fichiers Vault."""


class VaultImmutabilityError(VaultError):
    """Levée si une opération tente de modifier ou d'écraser une preuve L0 immuable."""


class VaultIntegrityError(VaultError):
    """Levée lorsqu'une empreinte SHA-256 L0 ne correspond plus au fichier sur disque."""


@dataclass(frozen=True)
class CapturedNote:
    """Résultat d'une capture brute dans `vault/inbox/` (Niveau 2)."""

    source_id: str
    inbox_path: Path
    relative_path: str
    sha256_hash: str
    captured_at: datetime


@dataclass(frozen=True)
class FrozenSource:
    """Résultat du figeage immuable d'une note vers L0 (`sources/YYYY/MM/` ou `vault-sensitive/`)."""

    source_id: str
    relative_path: str
    full_path: Path
    sha256_hash: str
    captured_at: datetime
    full_text: str
    body_offset: int
    frontmatter: dict[str, Any]
    is_sensitive: bool = False


def normalize_l0_text(text: str) -> str:
    """Normalise strictement en Unicode NFC + fins de ligne LF (`\\n`) avant SHA-256 et offsets (§2.1)."""
    lf_text = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", lf_text)


def read_utf8_exact(path: Path) -> str:
    """Lit un fichier avec `encoding='utf-8', newline=''` pour préserver les octets/offsets exacts."""
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def sha256_bytes(data: bytes) -> str:
    """Calcule le hash SHA-256 hexadécimal (64 caractères minuscules)."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Calcule le hash SHA-256 exact d'un fichier sur disque."""
    return sha256_bytes(path.read_bytes())


def find_frontmatter_end(full_text: str) -> tuple[dict[str, Any], int]:
    """Parse le frontmatter YAML et retourne `(metadata, offset_debut_corps)` après `---\\n`."""
    if not full_text.startswith("---\n"):
        return {}, 0
    end_marker = full_text.find("\n---\n", 4)
    if end_marker == -1:
        return {}, 0
    yaml_block = full_text[4:end_marker]
    meta = yaml.safe_load(yaml_block) or {}
    if not isinstance(meta, dict):
        raise VaultError("Frontmatter YAML invalide (doit être un mapping).")
    body_start = end_marker + len("\n---\n")
    return meta, body_start


def _render_markdown_with_frontmatter(frontmatter: dict[str, Any], body: str) -> str:
    """Sérialise un frontmatter YAML + corps en texte strictement normalisé NFC + LF."""
    yaml_text = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    normalized_body = normalize_l0_text(body)
    return normalize_l0_text(f"---\n{yaml_text}\n---\n\n{normalized_body}")


def segment_l0_markdown(
    full_text: str,
    *,
    source_id: str,
    source_type: SourceType,
    actor_may_write_user_voice: bool,
    parser_version: str = "v1",
) -> list[SourceSegment]:
    """Segmentation déterministe sur le fichier L0 complet, démarrant strictement après `---\\n` (§2.2, §10.1)."""
    meta, body_start = find_frontmatter_end(full_text)
    if body_start >= len(full_text):
        return []

    # Cas 1 : fichier marqué `contains_external_paste: true` -> tout le corps est `quoted` (`augmented`)
    if meta.get("contains_external_paste") is True:
        start = body_start
        while start < len(full_text) and full_text[start] == "\n":
            start += 1
        if start >= len(full_text):
            return []
        return [
            SourceSegment(
                source_id=source_id,
                seg_index=0,
                char_start=start,
                char_end=len(full_text),
                speaker=SegmentSpeaker.EXTERNAL_AUTHOR,
                origin_kind=SegmentOriginKind.QUOTED,
                voice=AuthorVoice.AUGMENTED,
                parser_version=parser_version,
            )
        ]

    # Cas 2 : source externe non personnelle -> `external_text` (`augmented`)
    if source_type not in (SourceType.USER_NOTE, SourceType.VOICE_TRANSCRIPT):
        start = body_start
        while start < len(full_text) and full_text[start] == "\n":
            start += 1
        if start >= len(full_text):
            return []
        return [
            SourceSegment(
                source_id=source_id,
                seg_index=0,
                char_start=start,
                char_end=len(full_text),
                speaker=SegmentSpeaker.EXTERNAL_AUTHOR,
                origin_kind=SegmentOriginKind.EXTERNAL_TEXT,
                voice=AuthorVoice.AUGMENTED,
                parser_version=parser_version,
            )
        ]

    # Cas 3 : `user_note` / `voice_transcript` — découpage déterministe `own` vs `> ` / ```quote
    segments: list[SourceSegment] = []
    pos = body_start
    in_fenced_quote = False
    cur_kind: SegmentOriginKind | None = None
    cur_start: int | None = None
    cur_end: int = pos

    def _flush() -> None:
        nonlocal cur_kind, cur_start, cur_end
        if cur_kind is None or cur_start is None or cur_end <= cur_start:
            cur_kind = None
            cur_start = None
            return
        voice = derive_segment_voice(cur_kind, actor_may_write_user_voice)
        speaker = (
            SegmentSpeaker.USER
            if cur_kind == SegmentOriginKind.OWN
            else SegmentSpeaker.EXTERNAL_AUTHOR
        )
        segments.append(
            SourceSegment(
                source_id=source_id,
                seg_index=len(segments),
                char_start=cur_start,
                char_end=cur_end,
                speaker=speaker,
                origin_kind=cur_kind,
                voice=voice,
                parser_version=parser_version,
            )
        )
        cur_kind = None
        cur_start = None

    for line in full_text[body_start:].splitlines(keepends=True):
        line_start = pos
        line_end = pos + len(line)
        pos = line_end
        stripped = line.rstrip("\n")

        if in_fenced_quote:
            if cur_kind != SegmentOriginKind.QUOTED:
                _flush()
                cur_kind = SegmentOriginKind.QUOTED
                cur_start = line_start
            cur_end = line_end
            if _FENCED_END_RE.match(stripped):
                in_fenced_quote = False
                _flush()
            continue

        if _FENCED_QUOTE_RE.match(stripped):
            _flush()
            in_fenced_quote = True
            cur_kind = SegmentOriginKind.QUOTED
            cur_start = line_start
            cur_end = line_end
            continue

        if not stripped.strip():
            _flush()
            continue

        line_kind = (
            SegmentOriginKind.QUOTED if stripped.lstrip().startswith(">") else SegmentOriginKind.OWN
        )
        if cur_kind != line_kind:
            _flush()
            cur_kind = line_kind
            cur_start = line_start
        cur_end = line_end

    _flush()
    return segments


class VaultManager:
    """Pilote le Vault Obsidian standard (Git), `attachments/` et `vault-sensitive/` (hors Git)."""

    def __init__(self, settings: BrainSettings, *, clock: ClockFn = utc_now) -> None:
        self.settings = settings
        self.vault_dir = settings.vault_dir.resolve()
        self.vault_sensitive_dir = settings.vault_sensitive_dir.resolve()
        self._clock = clock

    # ------------------------------------------------------------------
    # Initialisation du Vault standard & dépôt Git séparé
    # ------------------------------------------------------------------

    def ensure_vault_structure(self, *, init_git: bool | None = None) -> None:
        """Crée l'arborescence Obsidian (`vault/`), `attachments/` et le dépôt Git séparé."""
        directories = (
            self.vault_dir,
            self.vault_dir / "self",
            self.vault_dir / "inbox",
            self.vault_dir / "sources",
            self.vault_dir / "attachments",
            self.vault_dir / "boxes",
            self.vault_dir / "concepts",
            self.vault_dir / "events_backup",
            self.vault_dir / "archive",
        )
        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)

        now_iso = format_utc_iso(self._clock())

        profile_path = self.vault_dir / "self" / "profile.md"
        if not profile_path.exists():
            profile_content = _render_markdown_with_frontmatter(
                {"type": "self_profile", "updated_at": now_iso, "token_budget_max": 800},
                "# Profil Noyau\n\n<!-- Préférences durables et objectifs (< 800 tokens). -->\n",
            )
            profile_path.write_text(profile_content, encoding="utf-8", newline="\n")

        health_path = self.vault_dir / "self" / "health.md"
        if not health_path.exists():
            health_content = _render_markdown_with_frontmatter(
                {"type": "self_health", "updated_at": now_iso, "isolated": True},
                "# Santé (Domaine Isolé)\n\n<!-- Chargé uniquement sur demande explicite. -->\n",
            )
            health_path.write_text(health_content, encoding="utf-8", newline="\n")

        gitignore_path = self.vault_dir / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text(
                ".obsidian/workspace.json\n.obsidian/workspace-mobile.json\n.DS_Store\n",
                encoding="utf-8",
                newline="\n",
            )

        should_init_git = self.settings.vault_git_auto_commit if init_git is None else init_git
        if should_init_git:
            self._ensure_git_repo()

    def _run_git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self.vault_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=check,
        )

    def _ensure_git_repo(self) -> None:
        if not (self.vault_dir / ".git").exists():
            self._run_git("init", "-b", "main")

        name_check = self._run_git("config", "--get", "user.name", check=False)
        if name_check.returncode != 0 or not name_check.stdout.strip():
            self._run_git("config", "user.name", "Second Brain Vault")

        email_check = self._run_git("config", "--get", "user.email", check=False)
        if email_check.returncode != 0 or not email_check.stdout.strip():
            self._run_git("config", "user.email", "vault@second-brain.local")

        head_check = self._run_git("rev-parse", "--verify", "HEAD", check=False)
        if head_check.returncode != 0:
            self._commit_all("chore(vault): initialize second-brain vault structure")

    def _commit_all(self, message: str) -> str | None:
        if not (self.vault_dir / ".git").exists():
            return None
        self._run_git("add", "-A")
        status = self._run_git("status", "--porcelain")
        if not status.stdout.strip():
            return None
        self._run_git("commit", "-m", message)
        return self._run_git("rev-parse", "HEAD").stdout.strip()

    # ------------------------------------------------------------------
    # Niveau 2 : Capture brute normalisée NFC + LF
    # ------------------------------------------------------------------

    def capture_to_inbox(
        self,
        content: str,
        source_type: SourceType,
        *,
        actor_id: str,
        sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
        box_slug: str | None = None,
        contains_external_paste: bool = False,
        metadata: dict[str, Any] | None = None,
        captured_at: datetime | None = None,
        source_id: str | None = None,
    ) -> CapturedNote:
        """Écrit une capture normalisée NFC/LF dans `vault/inbox/` (ou dossier temporaire sensible)."""
        if not content or not content.strip():
            raise VaultError("Le contenu capturé ne peut pas être vide.")

        ts = captured_at or self._clock()
        sid = source_id or generate_uuidv7()
        short_id = sid.split("-")[0]
        filename = f"{ts.strftime('%Y-%m-%d_%H%M%S')}_{short_id}_{sid[-6:]}.md"

        if sensitivity_level == DomainSensitivity.SENSITIVE and box_slug:
            inbox_dir = self.vault_sensitive_dir / box_slug / ".inbox"
            inbox_dir.mkdir(parents=True, exist_ok=True)
            inbox_path = inbox_dir / filename
            rel_path = inbox_path.relative_to(self.vault_sensitive_dir).as_posix()
        else:
            self.ensure_vault_structure(init_git=False)
            inbox_path = self.vault_dir / "inbox" / filename
            rel_path = inbox_path.relative_to(self.vault_dir).as_posix()

        frontmatter: dict[str, Any] = {
            "source_id": sid,
            "source_type": source_type.value,
            "actor_id": actor_id,
            "sensitivity_level": sensitivity_level.value,
            "captured_at": format_utc_iso(ts),
        }
        if box_slug is not None:
            frontmatter["box_slug"] = box_slug
        if contains_external_paste:
            frontmatter["contains_external_paste"] = True
        if metadata:
            frontmatter["metadata"] = metadata

        rendered = _render_markdown_with_frontmatter(frontmatter, content)
        inbox_path.write_text(rendered, encoding="utf-8", newline="\n")

        return CapturedNote(
            source_id=sid,
            inbox_path=inbox_path,
            relative_path=rel_path,
            sha256_hash=sha256_file(inbox_path),
            captured_at=ts,
        )

    # ------------------------------------------------------------------
    # Niveau 3 (L0) : Figeage immuable (standard Git ou silo sensible hors Git)
    # ------------------------------------------------------------------

    def freeze_to_l0(
        self,
        inbox_path: Path,
        *,
        is_sensitive_box: bool = False,
        box_slug: str | None = None,
        captured_at: datetime | None = None,
        commit_message: str | None = None,
    ) -> FrozenSource:
        """Normalise NFC+LF, fige en L0 immuable, calcule SHA-256 et commit Git (si non sensible)."""
        resolved_inbox = inbox_path.resolve()
        if not resolved_inbox.exists():
            raise VaultError(f"Fichier inbox introuvable : {resolved_inbox}")

        # Lecture exacte + re-normalisation NFC/LF avant calcul du SHA-256 et des offsets
        raw_text = normalize_l0_text(read_utf8_exact(resolved_inbox))
        meta, body_offset = find_frontmatter_end(raw_text)

        sid = str(meta.get("source_id") or generate_uuidv7())
        ts = captured_at
        if ts is None:
            raw_ts = meta.get("captured_at")
            ts = datetime.fromisoformat(raw_ts) if isinstance(raw_ts, str) else self._clock()

        if is_sensitive_box:
            if not box_slug:
                raise VaultError("Une box sensible exige `box_slug` pour le stockage isolé.")
            l0_root = (self.vault_sensitive_dir / box_slug / "sources").resolve()
        else:
            l0_root = (self.vault_dir / "sources").resolve()

        month_dir = l0_root / ts.strftime("%Y") / ts.strftime("%m")
        month_dir.mkdir(parents=True, exist_ok=True)
        dest_path = month_dir / f"{ts.strftime('%Y%m%d_%H%M%S')}_{sid}.md"

        if dest_path.exists():
            raise VaultImmutabilityError(
                f"Refus d'écraser une source L0 immuable existante : {dest_path}"
            )

        # Écriture atomique normalisée NFC + LF puis suppression du brouillon inbox
        dest_path.write_text(raw_text, encoding="utf-8", newline="\n")
        resolved_inbox.unlink()

        digest = sha256_file(dest_path)
        rel_to_root = dest_path.relative_to(l0_root).as_posix()

        # Politique stricte (§8 & §10.1) : aucun commit Git si box sensible
        if not is_sensitive_box and self.settings.vault_git_auto_commit:
            self._ensure_git_repo()
            msg = commit_message or f"feat(l0): freeze source {rel_to_root}"
            self._commit_all(msg)

        return FrozenSource(
            source_id=sid,
            relative_path=rel_to_root,
            full_path=dest_path,
            sha256_hash=digest,
            captured_at=ts,
            full_text=raw_text,
            body_offset=body_offset,
            frontmatter=meta,
            is_sensitive=is_sensitive_box,
        )

    # ------------------------------------------------------------------
    # Binaires originaux (`vault/attachments/`) & Vérification L0
    # ------------------------------------------------------------------

    def store_attachment(self, source_file: Path, *, source_id: str) -> tuple[str, str]:
        """Copie un binaire original (PDF/EPUB) dans `vault/attachments/` et retourne `(rel_path, sha256)`."""
        if not source_file.is_file():
            raise VaultError(f"Pièce jointe introuvable : {source_file}")
        self.ensure_vault_structure(init_git=False)
        dest_name = f"{source_id}_{source_file.name}"
        dest = (self.vault_dir / "attachments" / dest_name).resolve()
        if dest.exists():
            raise VaultImmutabilityError(f"Pièce jointe déjà existante : {dest}")
        shutil.copy2(source_file, dest)
        return dest.relative_to(self.vault_dir / "attachments").as_posix(), sha256_file(dest)

    def resolve_l0_path(
        self, relative_path: str, *, sensitive_box_slug: str | None = None
    ) -> Path:
        if sensitive_box_slug:
            root = (self.vault_sensitive_dir / sensitive_box_slug / "sources").resolve()
        else:
            root = (self.vault_dir / "sources").resolve()
        candidate = (root / relative_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise VaultError(f"Chemin L0 hors racine interdit : {relative_path}") from exc
        return candidate

    def read_l0_text(
        self, relative_path: str, *, sensitive_box_slug: str | None = None
    ) -> str:
        path = self.resolve_l0_path(relative_path, sensitive_box_slug=sensitive_box_slug)
        if not path.exists():
            raise VaultIntegrityError(f"Source L0 manquante sur disque : {path}")
        return read_utf8_exact(path)

    def locate_quote_in_l0(
        self,
        relative_path: str,
        quote: str,
        *,
        segment: SourceSegment | None = None,
        sensitive_box_slug: str | None = None,
    ) -> tuple[int, int]:
        """Trouve la position exacte `[start, end)` d'une citation après `---\\n` (dans un seul segment)."""
        full_text = self.read_l0_text(relative_path, sensitive_box_slug=sensitive_box_slug)
        _, body_start = find_frontmatter_end(full_text)

        if segment is not None:
            seg_slice = full_text[segment.char_start : segment.char_end]
            rel_idx = seg_slice.find(quote)
            if rel_idx == -1:
                raise VaultError(
                    f"Citation introuvable mot-pour-mot dans le segment {segment.segment_id}."
                )
            start = segment.char_start + rel_idx
            return start, start + len(quote)

        start = full_text.find(quote, body_start)
        if start == -1:
            raise VaultError(f"Citation introuvable mot-pour-mot dans le corps de {relative_path!r}.")
        return start, start + len(quote)

    def verify_source_integrity(
        self,
        relative_path: str,
        expected_sha256: str,
        *,
        sensitive_box_slug: str | None = None,
    ) -> bool:
        """Vérifie le SHA-256 du fichier L0 COMPLET (frontmatter inclus : toute altération échoue)."""
        path = self.resolve_l0_path(relative_path, sensitive_box_slug=sensitive_box_slug)
        if not path.exists():
            raise VaultIntegrityError(f"Source L0 absente : {path}")
        actual = sha256_file(path)
        if actual != expected_sha256.lower():
            raise VaultIntegrityError(
                f"Corruption détectée sur {relative_path} (frontmatter ou corps modifié) : "
                f"attendu {expected_sha256}, lu {actual}."
            )
        return True

    def purge_sensitive_box_files(self, slug: str) -> None:
        """Supprime physiquement le dossier `vault-sensitive/<slug>/` lors d'un purge."""
        target = (self.vault_sensitive_dir / slug).resolve()
        root = self.vault_sensitive_dir.resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise VaultError(f"Slug sensible invalide pour purge : {slug}") from exc
        if target.exists():
            shutil.rmtree(target)

    # ------------------------------------------------------------------
    # Sauvegarde JSONL (vault standard uniquement, jamais boxes sensibles)
    # ------------------------------------------------------------------

    def export_events_backup(
        self,
        event_store: EventStore,
        *,
        backup_date: date | None = None,
    ) -> Path:
        self.ensure_vault_structure(init_git=False)
        day = backup_date or self._clock().date()
        backup_path = self.vault_dir / "events_backup" / f"events_{day.isoformat()}.jsonl"
        event_store.export_events_jsonl(backup_path)

        if self.settings.vault_git_auto_commit:
            self._ensure_git_repo()
            self._commit_all(f"chore(events): export backup {day.isoformat()}")

        return backup_path
