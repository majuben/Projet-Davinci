"""Gestionnaire du Vault Obsidian (Niveau 2 inbox/, Niveau 3 L0 immuable, SHA-256 & Git)."""

import hashlib
import subprocess
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from brain.config import BrainSettings
from brain.domain.models import system_now
from brain.domain.ontology import AuthorVoice, SourceType, generate_uuidv7
from brain.storage.event_store import EventStore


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
    """Résultat du figeage immuable d'une note vers `vault/sources/YYYY/MM/` (L0)."""

    source_id: str
    relative_path: str
    full_path: Path
    sha256_hash: str
    captured_at: datetime
    full_text: str
    body_text: str


def sha256_bytes(data: bytes) -> str:
    """Calcule le hash SHA-256 hexadécimal (64 caractères minuscules)."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Calcule le hash SHA-256 exact des octets d'un fichier sur disque."""
    return sha256_bytes(path.read_bytes())


def _split_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    """Sépare le frontmatter YAML d'un fichier Markdown de son corps brut."""
    if not raw_text.startswith("---\n"):
        return {}, raw_text
    end_marker = raw_text.find("\n---\n", 4)
    if end_marker == -1:
        return {}, raw_text
    yaml_block = raw_text[4:end_marker]
    body = raw_text[end_marker + 5 :]
    meta = yaml.safe_load(yaml_block) or {}
    if not isinstance(meta, dict):
        raise VaultError("Frontmatter YAML invalide (doit être un mapping).")
    return meta, body


def _render_markdown_with_frontmatter(frontmatter: dict[str, Any], body: str) -> str:
    """Sérialise un frontmatter YAML suivi exactement du contenu brut."""
    yaml_text = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    normalized_body = body.replace("\r\n", "\n")
    return f"---\n{yaml_text}\n---\n\n{normalized_body}"


class VaultManager:
    """Pilote le Vault Obsidian (dépôt Git séparé, captures inbox/ et preuves L0 immuables)."""

    def __init__(self, settings: BrainSettings) -> None:
        self.settings = settings
        self.vault_dir = settings.vault_dir.resolve()

    # ------------------------------------------------------------------
    # Initialisation du Vault & Git séparé
    # ------------------------------------------------------------------

    def ensure_vault_structure(self, *, init_git: bool | None = None) -> None:
        """Crée l'arborescence complète du Vault, les fichiers `self/` initiaux et le repo Git."""
        directories = (
            self.vault_dir,
            self.vault_dir / "self",
            self.vault_dir / "inbox",
            self.vault_dir / "sources",
            self.vault_dir / "boxes",
            self.vault_dir / "concepts",
            self.vault_dir / "events_backup",
            self.vault_dir / "archive",
        )
        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)

        profile_path = self.vault_dir / "self" / "profile.md"
        if not profile_path.exists():
            now_iso = system_now().isoformat()
            profile_content = _render_markdown_with_frontmatter(
                {
                    "type": "self_profile",
                    "updated_at": now_iso,
                    "token_budget_max": 800,
                },
                "# Profil Noyau\n\n<!-- Décris ici tes préférences durables, objectifs et principes (< 800 tokens). -->\n",
            )
            profile_path.write_text(profile_content, encoding="utf-8", newline="\n")

        health_path = self.vault_dir / "self" / "health.md"
        if not health_path.exists():
            now_iso = system_now().isoformat()
            health_content = _render_markdown_with_frontmatter(
                {
                    "type": "self_health",
                    "updated_at": now_iso,
                    "isolated": True,
                },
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

        # Fallback local uniquement si aucune identité Git n'est configurée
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
        """Ajoute les changements du Vault et crée un commit Git si le working tree n'est pas vide."""
        if not (self.vault_dir / ".git").exists():
            return None
        self._run_git("add", "-A")
        status = self._run_git("status", "--porcelain")
        if not status.stdout.strip():
            return None
        self._run_git("commit", "-m", message)
        rev = self._run_git("rev-parse", "HEAD")
        return rev.stdout.strip()

    # ------------------------------------------------------------------
    # Niveau 2 : Capture brute vers vault/inbox/
    # ------------------------------------------------------------------

    def capture_to_inbox(
        self,
        content: str,
        source_type: SourceType,
        voice: AuthorVoice,
        *,
        box_slug: str | None = None,
        metadata: dict[str, Any] | None = None,
        captured_at: datetime | None = None,
        source_id: str | None = None,
    ) -> CapturedNote:
        """Écrit une capture brute horodatée (heure système) dans `vault/inbox/`."""
        if not content or not content.strip():
            raise VaultError("Le contenu capturé ne peut pas être vide.")

        self.ensure_vault_structure(init_git=False)
        ts = captured_at or system_now()
        sid = source_id or generate_uuidv7()
        short_id = sid.split("-")[0]
        filename = f"{ts.strftime('%Y-%m-%d_%H%M%S')}_{short_id}_{sid[-6:]}.md"
        inbox_path = self.vault_dir / "inbox" / filename

        frontmatter: dict[str, Any] = {
            "source_id": sid,
            "source_type": source_type.value,
            "author_voice": voice.value,
            "captured_at": ts.isoformat(),
        }
        if box_slug is not None:
            frontmatter["box_slug"] = box_slug
        if metadata:
            frontmatter["metadata"] = metadata

        rendered = _render_markdown_with_frontmatter(frontmatter, content)
        inbox_path.write_text(rendered, encoding="utf-8", newline="\n")

        return CapturedNote(
            source_id=sid,
            inbox_path=inbox_path,
            relative_path=inbox_path.relative_to(self.vault_dir).as_posix(),
            sha256_hash=sha256_file(inbox_path),
            captured_at=ts,
        )

    # ------------------------------------------------------------------
    # Niveau 3 (L0) : Figeage immuable vers vault/sources/YYYY/MM/
    # ------------------------------------------------------------------

    def freeze_to_l0(
        self,
        inbox_path: Path,
        *,
        captured_at: datetime | None = None,
        commit_message: str | None = None,
    ) -> FrozenSource:
        """Fige un fichier `inbox/` vers `vault/sources/YYYY/MM/` avec SHA-256 et commit Git."""
        resolved_inbox = inbox_path.resolve()
        inbox_root = (self.vault_dir / "inbox").resolve()
        if not resolved_inbox.exists():
            raise VaultError(f"Fichier inbox introuvable : {resolved_inbox}")
        try:
            resolved_inbox.relative_to(inbox_root)
        except ValueError as exc:
            raise VaultError(
                f"Le fichier à figer doit se trouver dans {inbox_root} (reçu {resolved_inbox})."
            ) from exc

        raw_text = resolved_inbox.read_bytes().decode("utf-8")
        meta, body = _split_frontmatter(raw_text)

        sid = str(meta.get("source_id") or generate_uuidv7())
        ts = captured_at
        if ts is None:
            raw_ts = meta.get("captured_at")
            ts = datetime.fromisoformat(raw_ts) if isinstance(raw_ts, str) else system_now()

        month_dir = self.vault_dir / "sources" / ts.strftime("%Y") / ts.strftime("%m")
        month_dir.mkdir(parents=True, exist_ok=True)
        dest_filename = f"{ts.strftime('%Y%m%d_%H%M%S')}_{sid}.md"
        dest_path = month_dir / dest_filename

        if dest_path.exists():
            raise VaultImmutabilityError(
                f"Refus d'écraser une source L0 immuable existante : {dest_path}"
            )

        resolved_inbox.replace(dest_path)
        digest = sha256_file(dest_path)
        rel_to_sources = dest_path.relative_to(self.vault_dir / "sources").as_posix()

        if self.settings.vault_git_auto_commit:
            self._ensure_git_repo()
            msg = commit_message or f"feat(l0): freeze source {rel_to_sources}"
            self._commit_all(msg)

        return FrozenSource(
            source_id=sid,
            relative_path=rel_to_sources,
            full_path=dest_path,
            sha256_hash=digest,
            captured_at=ts,
            full_text=raw_text,
            body_text=body,
        )

    # ------------------------------------------------------------------
    # Lecture & Vérification d'intégrité L0
    # ------------------------------------------------------------------

    def resolve_l0_path(self, relative_to_sources: str) -> Path:
        """Résout en toute sécurité un chemin relatif à `vault/sources/`."""
        sources_root = (self.vault_dir / "sources").resolve()
        candidate = (sources_root / relative_to_sources).resolve()
        try:
            candidate.relative_to(sources_root)
        except ValueError as exc:
            raise VaultError(f"Chemin L0 hors de vault/sources/ interdit : {relative_to_sources}") from exc
        return candidate

    def read_l0_text(self, relative_to_sources: str) -> str:
        """Lit le texte exact UTF-8 d'une source L0."""
        path = self.resolve_l0_path(relative_to_sources)
        if not path.exists():
            raise VaultIntegrityError(f"Source L0 manquante sur disque : {path}")
        return path.read_bytes().decode("utf-8")

    def locate_quote_in_l0(self, relative_to_sources: str, quote: str) -> tuple[int, int]:
        """Trouve la position exacte `[start, end)` d'une citation mot-pour-mot dans le fichier L0."""
        text = self.read_l0_text(relative_to_sources)
        start = text.find(quote)
        if start == -1:
            raise VaultError(
                f"Citation introuvable mot-pour-mot dans {relative_to_sources!r}."
            )
        return start, start + len(quote)

    def verify_source_integrity(self, relative_to_sources: str, expected_sha256: str) -> bool:
        """Vérifie que l'empreinte SHA-256 d'un fichier L0 correspond à celle enregistrée en base."""
        path = self.resolve_l0_path(relative_to_sources)
        if not path.exists():
            raise VaultIntegrityError(f"Source L0 absente : {path}")
        actual = sha256_file(path)
        if actual != expected_sha256.lower():
            raise VaultIntegrityError(
                f"Corruption détectée sur {relative_to_sources} : attendu {expected_sha256}, lu {actual}."
            )
        return True

    # ------------------------------------------------------------------
    # Sauvegarde JSONL du journal d'événements dans le Vault
    # ------------------------------------------------------------------

    def export_events_backup(
        self,
        event_store: EventStore,
        backup_date: date | None = None,
    ) -> Path:
        """Exporte `memory_events` dans `vault/events_backup/` et commit dans le repo du Vault."""
        self.ensure_vault_structure(init_git=False)
        day = backup_date or system_now().date()
        backup_path = self.vault_dir / "events_backup" / f"events_{day.isoformat()}.jsonl"
        event_store.export_events_jsonl(backup_path)

        if self.settings.vault_git_auto_commit:
            self._ensure_git_repo()
            self._commit_all(f"chore(events): export backup {day.isoformat()}")

        return backup_path
