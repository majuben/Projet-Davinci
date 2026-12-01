"""Hook Claude Code v1.2.1 (zéro LLM, §6.B) : parsing `content[]`, rédaction secrets & `box_bindings`."""

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import select

from brain.core.service import BrainService
from brain.domain.models import Actor, Source, SourceSegment
from brain.domain.ontology import (
    ActorKind,
    CaptureChannel,
    DomainSensitivity,
    ExtractionPolicy,
    SourceType,
)
from brain.storage.database import ActorRow, SessionBufferRow, SourceRow
from brain.storage.vault_fs import FrozenSource, read_utf8_exact

_SYSTEM_TAG_RE = re.compile(
    r"<(?:system-reminder|local-command-caveat|local-command-stdout|"
    r"command-name|command-message|command-args)>\s*[\s\S]*?"
    r"</(?:system-reminder|local-command-caveat|local-command-stdout|"
    r"command-name|command-message|command-args)>",
    re.IGNORECASE,
)
_TURN_MARKER_LINE_RE = re.compile(r"^([ \t]*)##\s+\[(USER|ASSISTANT|TOOL_RESULT)\]", re.MULTILINE)
_SLASH_ONLY_COMMAND_RE = re.compile(r"^/[a-zA-Z0-9_-]+(?:\s+.*)?$")
_NON_CONVERSATION_TYPES = frozenset({"system", "summary", "progress", "file-history-snapshot"})


@dataclass(frozen=True)
class TranscriptTurn:
    """Tour normalisé issu d'un bloc `content[]` Claude Code."""

    role: Literal["USER", "ASSISTANT", "TOOL_RESULT"]
    text: str


@dataclass(frozen=True)
class ParsedClaudeSession:
    """Résultat déterministe (zéro LLM) de l'analyse d'un transcript JSONL Claude Code."""

    markdown_body: str
    turns: tuple[TranscriptTurn, ...]
    session_id: str | None
    cwd: str | None
    user_turn_count: int
    assistant_turn_count: int
    tool_result_count: int
    body_sha256: str


@dataclass(frozen=True)
class ClaudeCodeCaptureResult:
    """Résultat de capture d'une session Claude Code en L0 (ou no-op si inchangée)."""

    source: Source
    segments: list[SourceSegment]
    frozen: FrozenSource | None
    parsed: ParsedClaudeSession
    git_commit: str | None
    resolved_box_id: str | None
    deduplicated: bool = False


def resolve_git_commit(repo_path: Path | None) -> str | None:
    """Récupère le hash de commit Git courant du dépôt (zéro échec bloquant)."""
    if repo_path is None or not repo_path.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    commit = proc.stdout.strip()
    return commit or None


def _sanitize_turn_body(text: str) -> str:
    """Neutralise d'éventuels faux marqueurs `## [ROLE]` dans un contenu brut."""
    return _TURN_MARKER_LINE_RE.sub(r"\1# [\2]", text)


def _strip_injected_system_text(text: str) -> str:
    cleaned = _SYSTEM_TAG_RE.sub("", text).strip()
    if not cleaned:
        return ""
    if _SLASH_ONLY_COMMAND_RE.match(cleaned) and "\n" not in cleaned:
        return ""
    return _sanitize_turn_body(cleaned)


def _extract_tool_result_text(raw_content: object) -> str:
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif item is not None:
                parts.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(parts)
    if raw_content is None:
        return ""
    return json.dumps(raw_content, ensure_ascii=False)


def _format_tool_result(block: dict, *, max_excerpt_chars: int) -> str:
    raw = _extract_tool_result_text(block.get("content"))
    raw_bytes = raw.encode("utf-8", errors="replace")
    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    tool_use_id = str(block.get("tool_use_id") or "unknown")
    collapsed = " ".join(raw.split())
    cleaned = _sanitize_turn_body(collapsed)
    if len(cleaned) > max_excerpt_chars:
        excerpt = cleaned[: max_excerpt_chars - 3].rstrip() + "..."
    else:
        excerpt = cleaned
    header = f"[tool_result tool_use_id={tool_use_id} size={len(raw_bytes)}B sha256={digest}]"
    return f"{header} {excerpt}".strip()


def parse_claude_code_jsonl(
    jsonl_text: str,
    *,
    max_tool_excerpt_chars: int = 240,
) -> ParsedClaudeSession:
    """Parse un transcript JSONL Claude Code bloc par bloc (`content[]`, zéro LLM)."""
    turns: list[TranscriptTurn] = []
    session_id: str | None = None
    cwd: str | None = None
    user_count = 0
    assistant_count = 0
    tool_count = 0

    for line_no, raw_line in enumerate(jsonl_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            entry = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Ligne JSONL invalide ({line_no}) dans le transcript Claude Code.") from exc
        if not isinstance(entry, dict):
            continue

        if session_id is None and isinstance(entry.get("sessionId"), str):
            session_id = entry["sessionId"]
        elif session_id is None and isinstance(entry.get("session_id"), str):
            session_id = entry["session_id"]

        if cwd is None and isinstance(entry.get("cwd"), str):
            cwd = entry["cwd"]

        entry_type = str(entry.get("type") or "")
        if entry.get("isMeta") is True or entry_type in _NON_CONVERSATION_TYPES:
            continue

        msg = entry.get("message")
        if isinstance(msg, dict):
            role = str(msg.get("role") or entry_type).lower()
            content = msg.get("content")
        else:
            role = entry_type.lower()
            content = entry.get("content")

        if role not in ("user", "assistant"):
            continue

        if role == "user":
            if isinstance(content, str):
                cleaned = _strip_injected_system_text(content)
                if cleaned:
                    turns.append(TranscriptTurn(role="USER", text=cleaned))
                    user_count += 1
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = str(block.get("type") or "")
                    # RÈGLE CRITIQUE §6.B : tout `tool_result` sous `role='user'` -> `tool_output` (`augmented`)
                    if btype == "tool_result":
                        turns.append(
                            TranscriptTurn(
                                role="TOOL_RESULT",
                                text=_format_tool_result(
                                    block, max_excerpt_chars=max_tool_excerpt_chars
                                ),
                            )
                        )
                        tool_count += 1
                    elif btype == "text":
                        cleaned = _strip_injected_system_text(str(block.get("text") or ""))
                        if cleaned:
                            turns.append(TranscriptTurn(role="USER", text=cleaned))
                            user_count += 1
                    else:
                        turns.append(
                            TranscriptTurn(
                                role="TOOL_RESULT",
                                text=f"[non_text_block type={btype or 'unknown'}]",
                            )
                        )
                        tool_count += 1
        else:
            if isinstance(content, str):
                cleaned = _sanitize_turn_body(_SYSTEM_TAG_RE.sub("", content).strip())
                if cleaned:
                    turns.append(TranscriptTurn(role="ASSISTANT", text=cleaned))
                    assistant_count += 1
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = str(block.get("type") or "")
                    if btype == "text":
                        cleaned = _sanitize_turn_body(
                            _SYSTEM_TAG_RE.sub("", str(block.get("text") or "")).strip()
                        )
                        if cleaned:
                            turns.append(TranscriptTurn(role="ASSISTANT", text=cleaned))
                            assistant_count += 1
                    elif btype == "tool_use":
                        tool_name = str(block.get("name") or "unknown")
                        tool_id = str(block.get("id") or "")
                        turns.append(
                            TranscriptTurn(
                                role="ASSISTANT",
                                text=f"[tool_use name={tool_name} id={tool_id}]".strip(),
                            )
                        )
                        assistant_count += 1

    rendered = "\n\n".join(f"## [{t.role}]\n{t.text}" for t in turns)
    body_sha256 = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    return ParsedClaudeSession(
        markdown_body=rendered,
        turns=tuple(turns),
        session_id=session_id,
        cwd=cwd,
        user_turn_count=user_count,
        assistant_turn_count=assistant_count,
        tool_result_count=tool_count,
        body_sha256=body_sha256,
    )


def _ensure_hook_actor(service: BrainService, actor_id: str) -> None:
    with service.db.session() as session:
        if session.get(ActorRow, actor_id) is not None:
            return
    service.ensure_default_actors(include_hook=True)
    with service.db.session() as session:
        if session.get(ActorRow, actor_id) is not None:
            return
    service.register_actor(
        Actor(
            actor_id=actor_id,
            actor_kind=ActorKind.TRUSTED_HOOK,
            may_write_user_voice=True,
            may_resolve=False,
            created_at=service.clock(),
        ),
        by_actor_id="user:cli",
    )


def capture_claude_code_jsonl(
    service: BrainService,
    jsonl_text: str,
    *,
    session_name: str = "session.jsonl",
    actor_id: str = "hook:claude_code",
    box_id: str | None = None,
    repo_path: Path | None = None,
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
    git_commit: str | None = None,
    max_tool_excerpt_chars: int = 240,
    deduplicate: bool = True,
) -> ClaudeCodeCaptureResult:
    """Capture un transcript JSONL Claude Code dans le Vault L0 (zéro LLM, secrets rédigés)."""
    _ensure_hook_actor(service, actor_id)
    parsed = parse_claude_code_jsonl(jsonl_text, max_tool_excerpt_chars=max_tool_excerpt_chars)
    if not parsed.markdown_body.strip():
        raise ValueError("Aucun tour exploitable trouvé dans le transcript Claude Code.")

    effective_repo: Path | None = repo_path or (Path(parsed.cwd) if parsed.cwd else None)
    resolved_box_id = box_id
    if resolved_box_id is None and effective_repo is not None:
        matched_box = service.resolve_box_by_binding("repo_path", str(effective_repo))
        if matched_box is not None:
            resolved_box_id = matched_box.box_id

    commit = git_commit if git_commit is not None else resolve_git_commit(effective_repo)
    session_key = parsed.session_id or session_name
    buffer_id = f"cc:{resolved_box_id or 'main'}:{session_key}"
    target_store, _box_row = service._get_store_for_box(resolved_box_id)
    if _box_row and _box_row.is_sensitive:
        service._sync_actor_to_silo(target_store, actor_id)

    if deduplicate:
        with target_store.db.session() as session:
            existing_buf = session.get(SessionBufferRow, buffer_id)
            if existing_buf is not None and existing_buf.file_path == parsed.body_sha256:
                src_row = (
                    session.execute(
                        select(SourceRow)
                        .where(SourceRow.source_origin == f"claude_code:{session_key}")
                        .order_by(SourceRow.captured_at.desc())
                    )
                    .scalars()
                    .first()
                )
                if src_row is not None:
                    src = Source(
                        source_id=src_row.source_id,
                        file_path=src_row.file_path,
                        attachment_path=src_row.attachment_path,
                        sha256_hash=src_row.sha256_hash,
                        source_type=SourceType(src_row.source_type),
                        source_origin=src_row.source_origin,
                        capture_channel=CaptureChannel(src_row.capture_channel),
                        actor_id=src_row.actor_id,
                        box_id=src_row.box_id,
                        sensitivity_level=DomainSensitivity(src_row.sensitivity_level),
                        trust_tier=src_row.trust_tier,
                        extraction_policy=ExtractionPolicy(src_row.extraction_policy),
                        captured_at=src_row.captured_at,
                    )
                    return ClaudeCodeCaptureResult(
                        source=src,
                        segments=[],
                        frozen=None,
                        parsed=parsed,
                        git_commit=commit,
                        resolved_box_id=resolved_box_id,
                        deduplicated=True,
                    )

    source, segments, frozen = service.capture_and_freeze(
        parsed.markdown_body,
        source_type=SourceType.CODE_SESSION,
        capture_channel=CaptureChannel.CLAUDE_CODE_HOOK,
        actor_id=actor_id,
        source_origin=f"claude_code:{session_key}",
        box_id=resolved_box_id,
        sensitivity_level=sensitivity_level,
        extraction_policy=ExtractionPolicy.OWN_SEGMENTS,
        metadata={
            "session_id": parsed.session_id,
            "git_commit": commit,
            "repo_path": str(effective_repo) if effective_repo else None,
            "user_turns": parsed.user_turn_count,
            "assistant_turns": parsed.assistant_turn_count,
            "tool_results": parsed.tool_result_count,
            "body_sha256": parsed.body_sha256,
        },
    )

    from brain.domain.ontology import format_utc_iso

    with target_store.db.session() as session:
        existing_buf = session.get(SessionBufferRow, buffer_id)
        now_iso = format_utc_iso(service.clock())
        if existing_buf is None:
            session.add(
                SessionBufferRow(
                    buffer_id=buffer_id,
                    file_path=parsed.body_sha256,
                    actor_id=actor_id,
                    box_id=resolved_box_id,
                    captured_at=now_iso,
                    status="frozen",
                )
            )
        else:
            existing_buf.file_path = parsed.body_sha256
            existing_buf.captured_at = now_iso
            existing_buf.status = "frozen"

    return ClaudeCodeCaptureResult(
        source=source,
        segments=segments,
        frozen=frozen,
        parsed=parsed,
        git_commit=commit,
        resolved_box_id=resolved_box_id,
        deduplicated=False,
    )


def ingest_claude_code_session(
    service: BrainService,
    transcript_path: Path,
    *,
    actor_id: str = "hook:claude_code",
    box_id: str | None = None,
    repo_path: Path | None = None,
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
    git_commit: str | None = None,
    max_tool_excerpt_chars: int = 240,
    deduplicate: bool = True,
) -> ClaudeCodeCaptureResult:
    """Lit un fichier JSONL Claude Code sur disque et le fige en L0 (zéro LLM)."""
    resolved = transcript_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Transcript Claude Code introuvable : {resolved}")
    raw_jsonl = read_utf8_exact(resolved)
    return capture_claude_code_jsonl(
        service,
        raw_jsonl,
        session_name=resolved.name,
        actor_id=actor_id,
        box_id=box_id,
        repo_path=repo_path,
        sensitivity_level=sensitivity_level,
        git_commit=git_commit,
        max_tool_excerpt_chars=max_tool_excerpt_chars,
        deduplicate=deduplicate,
    )
