"""Tests d'intégration Vault L0 v1.2.1, BrainService, isolation boxes sensibles & Jalon 1."""

import subprocess
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    AuthorVoice,
    CaptureChannel,
    ClaimType,
    DomainSensitivity,
    EpistemicClass,
    SegmentOriginKind,
    SourceType,
    TrustTier,
    UserStance,
)
from brain.storage import (
    VaultImmutabilityError,
    VaultIntegrityError,
    VaultManager,
    find_frontmatter_end,
    normalize_l0_text,
    segment_l0_markdown,
)


def _git_commit_count(repo_dir: Path) -> int:
    res = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    return int(res.stdout.strip())


def test_vault_nfc_lf_normalization_and_frontmatter_immutability(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=True,
    )
    vault = VaultManager(settings)
    vault.ensure_vault_structure()
    assert (settings.vault_dir / "attachments").is_dir()

    # Contenu avec NFD (e + accent combinant) et CRLF
    nfd_body = "Cafe\u0301 et me\u0301moire.\r\n> Citation externe.\r\n"
    captured = vault.capture_to_inbox(
        nfd_body,
        SourceType.USER_NOTE,
        actor_id="user:cli",
    )
    frozen = vault.freeze_to_l0(captured.inbox_path)

    # Normalisé NFC + LF pur sur disque
    assert "\r" not in frozen.full_text
    assert unicodedata.is_normalized("NFC", frozen.full_text)
    assert vault.verify_source_integrity(frozen.relative_path, frozen.sha256_hash)

    # Segmentation démarre strictement après `---\n` et sépare `own` vs `quoted`
    _, body_start = find_frontmatter_end(frozen.full_text)
    segments = segment_l0_markdown(
        frozen.full_text,
        source_id=frozen.source_id,
        source_type=SourceType.USER_NOTE,
        actor_may_write_user_voice=True,
    )
    assert len(segments) == 2
    assert segments[0].char_start >= body_start
    assert segments[0].origin_kind == SegmentOriginKind.OWN
    assert segments[0].voice == AuthorVoice.USER
    assert segments[1].origin_kind == SegmentOriginKind.QUOTED
    assert segments[1].voice == AuthorVoice.AUGMENTED
    assert frozen.full_text[segments[0].char_start : segments[0].char_end].strip() == "Café et mémoire."

    # Toute modification même d'1 octet dans le frontmatter YAML est détectée
    modified = frozen.full_text.replace("actor_id: user:cli", "actor_id: user:alt", 1)
    frozen.full_path.write_text(normalize_l0_text(modified), encoding="utf-8", newline="\n")
    with pytest.raises(VaultIntegrityError):
        vault.verify_source_integrity(frozen.relative_path, frozen.sha256_hash)


def test_fenced_quote_and_external_paste_always_augmented(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "brain.db",
        vault_git_auto_commit=False,
    )
    vault = VaultManager(settings)

    content = (
        "Ma réflexion.\n\n"
        "```quote\n"
        "Passage collé depuis un livre.\n"
        "```\n"
    )
    c1 = vault.capture_to_inbox(content, SourceType.USER_NOTE, actor_id="user:cli")
    f1 = vault.freeze_to_l0(c1.inbox_path)
    segs1 = segment_l0_markdown(
        f1.full_text,
        source_id=f1.source_id,
        source_type=SourceType.USER_NOTE,
        actor_may_write_user_voice=True,
    )
    assert [s.origin_kind for s in segs1] == [SegmentOriginKind.OWN, SegmentOriginKind.QUOTED]
    assert [s.voice for s in segs1] == [AuthorVoice.USER, AuthorVoice.AUGMENTED]

    # `contains_external_paste: true` force tout en `quoted` / `augmented`
    c2 = vault.capture_to_inbox(
        "Texte sans > mais collé d'ailleurs.",
        SourceType.USER_NOTE,
        actor_id="user:cli",
        contains_external_paste=True,
    )
    f2 = vault.freeze_to_l0(c2.inbox_path)
    segs2 = segment_l0_markdown(
        f2.full_text,
        source_id=f2.source_id,
        source_type=SourceType.USER_NOTE,
        actor_may_write_user_voice=True,
    )
    assert len(segs2) == 1
    assert segs2[0].origin_kind == SegmentOriginKind.QUOTED
    assert segs2[0].voice == AuthorVoice.AUGMENTED

    # Immutabilité : impossible d'écraser le même L0
    dup = vault.capture_to_inbox(
        "Doublon.",
        SourceType.USER_NOTE,
        actor_id="user:cli",
        captured_at=f2.captured_at,
        source_id=f2.source_id,
    )
    with pytest.raises(VaultImmutabilityError):
        vault.freeze_to_l0(dup.inbox_path, captured_at=f2.captured_at)


def test_sensitive_box_complete_silo_isolation_and_purge(tmp_path: Path):
    """Critère §10.1 (3) :
    Ingérer et proposer un claim dans une box `is_sensitive=1` puis purger ->
    zéro trace du texte dans `brain.db`, dans l'export JSONL Git, ni dans `vault-sensitive/`.
    """
    fixed_now = datetime(2026, 12, 1, 15, 0, 0, tzinfo=UTC)
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=True,
    )
    svc = BrainService(settings, clock=lambda: fixed_now)
    svc.vault.ensure_vault_structure()
    commits_before = _git_commit_count(settings.vault_dir)

    svc.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )
    svc.register_actor(
        Actor(actor_id="mcp:claude_code", actor_kind=ActorKind.MCP_CLIENT),
        by_actor_id="user:cli",
    )

    sens_box = svc.create_box(
        slug="health-private",
        display_name="Santé Privée",
        actor_id="user:cli",
        is_sensitive=True,
    )
    silo_sqlite = settings.sensitive_db_dir / "box_health-private.sqlite"
    assert silo_sqlite.exists()

    secret_phrase = "SECRET_MEDICAL_DIAGNOSTIC_XYZ_42"
    src, segs, frozen = svc.capture_and_freeze(
        f"Note confidentielle : {secret_phrase}.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        box_id=sens_box.box_id,
    )
    assert frozen.is_sensitive is True
    assert (settings.vault_sensitive_dir / "health-private" / "sources").exists()
    # Zéro commit Git déclenché par la capture sensible
    assert _git_commit_count(settings.vault_dir) == commits_before

    claim, _evidence = svc.propose_claim_from_segment(
        claim_text=f"Suivi confidentiel : {secret_phrase}.",
        claim_type=ClaimType.FACT,
        source_id=src.source_id,
        segment=segs[0],
        evidence_quote=secret_phrase,
        actor_id="user:cli",
        author_ref="user",
        box_id=sens_box.box_id,
        user_stance=UserStance.BELIEF,
    )
    assert claim.domain_sensitivity == DomainSensitivity.SENSITIVE

    # Anti-auto-citation : source soumise via MCP -> agent_submitted -> exploratory obligatoire
    mcp_src, mcp_segs, _ = svc.capture_and_freeze(
        "Hypothèse proposée par client MCP.",
        source_type=SourceType.AGENT_REPORT,
        capture_channel=CaptureChannel.MCP,
        actor_id="mcp:claude_code",
    )
    assert mcp_src.trust_tier == TrustTier.AGENT_SUBMITTED
    mcp_claim, _ = svc.propose_claim_from_segment(
        claim_text="Hypothèse MCP exploratoire.",
        claim_type=ClaimType.POSITION,
        source_id=mcp_src.source_id,
        segment=mcp_segs[0],
        evidence_quote="Hypothèse proposée par client MCP.",
        actor_id="mcp:claude_code",
        author_ref="mcp:claude_code",
    )
    assert mcp_claim.epistemic_class == EpistemicClass.EXPLORATORY

    # Export JSONL Git de brain.db : zéro trace du secret sensible
    backup_path = svc.vault.export_events_backup(svc.store)
    assert secret_phrase not in backup_path.read_text(encoding="utf-8")
    assert secret_phrase.encode("utf-8") not in settings.db_path.read_bytes()

    # Purge physique de la box sensible
    tombstone = svc.purge_sensitive_box(sens_box.box_id, actor_id="user:cli")
    assert tombstone.event_type.value == "BOX_PURGED"
    assert not silo_sqlite.exists()
    assert not (settings.vault_sensitive_dir / "health-private").exists()
    assert secret_phrase.encode("utf-8") not in settings.db_path.read_bytes()

    svc.close()
