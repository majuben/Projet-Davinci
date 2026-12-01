"""Tests de sécurité (auth, scanner secrets), segmentation et `import_local` (Étape 2.1)."""

from pathlib import Path

import pytest

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    AuthorVoice,
    CaptureChannel,
    DomainSensitivity,
    EventType,
    ExtractionPolicy,
    OntologyViolationError,
    SegmentOriginKind,
    SourceType,
    TrustTier,
)
from brain.pipelines import IngestionError, import_local
from brain.security import (
    AuthenticationError,
    SecretDetectedError,
    authenticate_api_key,
    issue_client_key,
    revoke_client_key,
    scan_and_handle_secrets,
)
from brain.storage import chunk_l0_segments, segment_l0_markdown


def _build_minimal_pdf(path: Path, text_line: str) -> None:
    """Écrit un PDF minimal valide 1 page contenant `text_line` lisible par pypdf."""
    escaped = text_line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >>\nstream\n".encode("latin-1")
        + stream
        + b"endstream\nendobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    path.write_bytes(bytes(out))


def test_api_key_lifecycle_and_authentication(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
    svc.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )

    actor, raw_key = issue_client_key(
        svc.store,
        actor_id="mcp:claude_code",
        actor_kind=ActorKind.MCP_CLIENT,
        by_actor_id="user:cli",
    )
    assert raw_key.startswith("sb_")
    assert actor.api_key_hash != raw_key

    authed = authenticate_api_key(svc.db, raw_key)
    assert authed.actor_id == "mcp:claude_code"
    assert authed.may_resolve == 0
    assert authed.may_write_user_voice == 0

    with pytest.raises(AuthenticationError):
        authenticate_api_key(svc.db, "sb_wrong_key")

    revoke_client_key(svc.store, target_actor_id="mcp:claude_code", by_actor_id="user:cli")
    with pytest.raises(AuthenticationError):
        authenticate_api_key(svc.db, raw_key)

    svc.close()


def test_secrets_scanner_reject_vs_hook_redaction(tmp_path: Path):
    leaky = "Voici ma clé sk-ant-api03-1234567890abcdef1234 et token ghp_abcdef1234567890abcdef1234."

    # Mode CLI / import -> rejet strict
    with pytest.raises(SecretDetectedError):
        scan_and_handle_secrets(leaky, redact=False)

    # Mode hook -> rédaction `[REDACTED_SECRET]`
    res = scan_and_handle_secrets(leaky, redact=True)
    assert res.redacted is True
    assert "sk-ant-" not in res.cleaned_text
    assert "ghp_" not in res.cleaned_text
    assert res.cleaned_text.count("[REDACTED_SECRET]") == 2

    # Bout en bout via BrainService
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
    svc.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )
    svc.register_actor(
        Actor(
            actor_id="hook:claude_code",
            actor_kind=ActorKind.TRUSTED_HOOK,
            may_write_user_voice=True,
        ),
        by_actor_id="user:cli",
    )

    with pytest.raises(SecretDetectedError):
        svc.capture_and_freeze(
            leaky,
            source_type=SourceType.USER_NOTE,
            capture_channel=CaptureChannel.CLI,
            actor_id="user:cli",
        )

    src, _, frozen = svc.capture_and_freeze(
        "## [USER]\nUtilise la clé sk-ant-api03-1234567890abcdef1234.\n",
        source_type=SourceType.CODE_SESSION,
        capture_channel=CaptureChannel.CLAUDE_CODE_HOOK,
        actor_id="hook:claude_code",
    )
    assert "[REDACTED_SECRET]" in frozen.full_text
    assert "sk-ant-" not in frozen.full_text
    redacted_events = [
        ev for ev in svc.store.list_events() if ev.event_type == EventType.SECRET_REDACTED
    ]
    assert len(redacted_events) == 1
    assert redacted_events[0].payload["source_id"] == src.source_id
    assert "sk-ant-" not in str(redacted_events[0].payload)
    svc.close()


def test_code_session_segmentation_and_chunking():
    doc = (
        "---\n"
        "source_id: s1\n"
        "---\n\n"
        "## [USER]\n"
        "Corrige ce bug.\n"
        "## [TOOL_RESULT]\n"
        "Exit code 1\n"
        "## [ASSISTANT]\n"
        "Voici le correctif.\n"
    )
    segs = segment_l0_markdown(
        doc,
        source_id="s1",
        source_type=SourceType.CODE_SESSION,
        actor_may_write_user_voice=True,
    )
    assert len(segs) == 3
    assert [s.origin_kind for s in segs] == [
        SegmentOriginKind.OWN,
        SegmentOriginKind.TOOL_OUTPUT,
        SegmentOriginKind.ASSISTANT_TEXT,
    ]
    assert [s.voice for s in segs] == [
        AuthorVoice.USER,
        AuthorVoice.AUGMENTED,
        AuthorVoice.AUGMENTED,
    ]

    chunks = chunk_l0_segments(doc, segs, chunk_size=12, chunk_overlap=4)
    assert len(chunks) >= 3
    for ch in chunks:
        assert doc[ch.char_start : ch.char_end] == ch.text


def test_import_local_markdown_and_pdf_with_attachments(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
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

    # Un client MCP ne peut pas appeler import_local (canal humain uniquement)
    md_file = tmp_path / "paper.md"
    md_file.write_text("Le principe d'immutabilité protège la mémoire.", encoding="utf-8")
    with pytest.raises(OntologyViolationError):
        import_local(svc, md_file, actor_id="mcp:claude_code")

    res_md = import_local(
        svc,
        md_file,
        actor_id="user:cli",
        source_type=SourceType.PEER_REVIEWED,
        sensitivity_level=DomainSensitivity.NORMAL,
    )
    assert res_md.source.trust_tier == TrustTier.VERIFIED_REF
    assert res_md.source.extraction_policy == ExtractionPolicy.ALL_SEGMENTS
    assert res_md.source.attachment_path is None

    # Import PDF réel : archive le binaire dans vault/attachments/ et règle passages_only
    pdf_file = tmp_path / "book_ch1.pdf"
    _build_minimal_pdf(pdf_file, "Evidence based memory systems preserve raw sources.")
    res_pdf = import_local(svc, pdf_file, actor_id="user:cli")

    assert res_pdf.source.source_type == SourceType.BOOK_CHAPTER
    assert res_pdf.source.trust_tier == TrustTier.VERIFIED_REF
    assert res_pdf.source.extraction_policy == ExtractionPolicy.PASSAGES_ONLY
    assert res_pdf.source.attachment_path is not None
    assert (settings.attachments_dir / res_pdf.source.attachment_path).is_file()
    assert res_pdf.attachment_sha256 is not None
    assert "Evidence based memory systems" in res_pdf.frozen.full_text

    # Extension non supportée rejetée proprement
    bad_file = tmp_path / "archive.zip"
    bad_file.write_bytes(b"PK\x03\x04")
    with pytest.raises(IngestionError):
        import_local(svc, bad_file, actor_id="user:cli")

    svc.close()
