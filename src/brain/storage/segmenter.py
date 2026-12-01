"""Segmentation déterministe L0 et découpage en passages (`source_chunks`, §2.2, §5.2, §6.B)."""

import re
from dataclasses import dataclass

from brain.domain.models import SourceSegment
from brain.domain.ontology import (
    AuthorVoice,
    SegmentOriginKind,
    SegmentSpeaker,
    SourceType,
    derive_segment_voice,
)

_FENCED_QUOTE_RE = re.compile(r"^```quote\s*$")
_FENCED_END_RE = re.compile(r"^```\s*$")
_TRANSCRIPT_TURN_RE = re.compile(r"^## \[(USER|ASSISTANT|TOOL_RESULT)\]\s*$")


@dataclass(frozen=True)
class TextChunkSpan:
    """Portion d'un segment L0 prête pour l'indexation de la voie `passages`."""

    segment_id: str | None
    char_start: int
    char_end: int
    text: str


def find_frontmatter_end(full_text: str) -> tuple[dict, int]:
    """Parse le frontmatter YAML et retourne `(metadata, offset_debut_corps)` après `---\\n`."""
    import yaml

    if not full_text.startswith("---\n"):
        return {}, 0
    end_marker = full_text.find("\n---\n", 4)
    if end_marker == -1:
        return {}, 0
    yaml_block = full_text[4:end_marker]
    meta = yaml.safe_load(yaml_block) or {}
    if not isinstance(meta, dict):
        raise TypeError("Frontmatter YAML invalide (doit être un mapping).")
    return meta, end_marker + len("\n---\n")


def segment_l0_markdown(
    full_text: str,
    *,
    source_id: str,
    source_type: SourceType,
    actor_may_write_user_voice: bool,
    parser_version: str = "v1",
) -> list[SourceSegment]:
    """Segmentation déterministe sur le fichier L0 complet, démarrant strictement après `---\\n`."""
    meta, body_start = find_frontmatter_end(full_text)
    if body_start >= len(full_text):
        return []

    # 1. `contains_external_paste: true` => tout le corps en `quoted` (`augmented`)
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

    # 2. Session de code structurée (`## [USER]`, `## [ASSISTANT]`, `## [TOOL_RESULT]`)
    if source_type == SourceType.CODE_SESSION:
        return _segment_code_session(
            full_text,
            body_start=body_start,
            source_id=source_id,
            actor_may_write_user_voice=actor_may_write_user_voice,
            parser_version=parser_version,
        )

    # 3. Sources externes -> `external_text` ou `tool_output` (`augmented`)
    if source_type not in (SourceType.USER_NOTE, SourceType.VOICE_TRANSCRIPT):
        start = body_start
        while start < len(full_text) and full_text[start] == "\n":
            start += 1
        if start >= len(full_text):
            return []
        origin = (
            SegmentOriginKind.TOOL_OUTPUT
            if source_type == SourceType.CODE_MAP
            else SegmentOriginKind.EXTERNAL_TEXT
        )
        speaker = (
            SegmentSpeaker.TOOL
            if source_type == SourceType.CODE_MAP
            else SegmentSpeaker.EXTERNAL_AUTHOR
        )
        return [
            SourceSegment(
                source_id=source_id,
                seg_index=0,
                char_start=start,
                char_end=len(full_text),
                speaker=speaker,
                origin_kind=origin,
                voice=AuthorVoice.AUGMENTED,
                parser_version=parser_version,
            )
        ]

    # 4. Notes personnelles / transcriptions -> découpage `own` vs `>` / ```quote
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


def _segment_code_session(
    full_text: str,
    *,
    body_start: int,
    source_id: str,
    actor_may_write_user_voice: bool,
    parser_version: str,
) -> list[SourceSegment]:
    """Découpe un transcript de session code structuré par marqueurs `## [ROLE]`."""
    segments: list[SourceSegment] = []
    pos = body_start
    cur_role: str | None = None
    cur_start: int | None = None
    cur_end = pos

    role_map = {
        "USER": (SegmentSpeaker.USER, SegmentOriginKind.OWN),
        "ASSISTANT": (SegmentSpeaker.ASSISTANT, SegmentOriginKind.ASSISTANT_TEXT),
        "TOOL_RESULT": (SegmentSpeaker.TOOL, SegmentOriginKind.TOOL_OUTPUT),
    }

    def _flush() -> None:
        nonlocal cur_role, cur_start, cur_end
        if cur_role is None or cur_start is None or cur_end <= cur_start:
            cur_start = None
            return
        slice_text = full_text[cur_start:cur_end]
        if not slice_text.strip():
            cur_start = None
            return
        speaker, origin = role_map[cur_role]
        voice = derive_segment_voice(origin, actor_may_write_user_voice)
        segments.append(
            SourceSegment(
                source_id=source_id,
                seg_index=len(segments),
                char_start=cur_start,
                char_end=cur_end,
                speaker=speaker,
                origin_kind=origin,
                voice=voice,
                parser_version=parser_version,
            )
        )
        cur_start = None

    for line in full_text[body_start:].splitlines(keepends=True):
        line_start = pos
        line_end = pos + len(line)
        pos = line_end
        m = _TRANSCRIPT_TURN_RE.match(line.rstrip("\n"))
        if m:
            _flush()
            cur_role = m.group(1)
            cur_start = line_end
            cur_end = line_end
        elif cur_role is not None:
            if cur_start is None:
                cur_start = line_start
            cur_end = line_end

    _flush()

    if not segments:
        start = body_start
        while start < len(full_text) and full_text[start] == "\n":
            start += 1
        if start < len(full_text):
            segments.append(
                SourceSegment(
                    source_id=source_id,
                    seg_index=0,
                    char_start=start,
                    char_end=len(full_text),
                    speaker=SegmentSpeaker.TOOL,
                    origin_kind=SegmentOriginKind.TOOL_OUTPUT,
                    voice=AuthorVoice.AUGMENTED,
                    parser_version=parser_version,
                )
            )
    return segments


def chunk_l0_segments(
    full_text: str,
    segments: list[SourceSegment],
    *,
    chunk_size: int = 900,
    chunk_overlap: int = 150,
) -> list[TextChunkSpan]:
    """Découpe les segments L0 en passages bornés avec chevauchement pour la voie `passages`."""
    if chunk_size <= chunk_overlap:
        raise ValueError("chunk_size doit être strictement supérieur à chunk_overlap.")

    chunks: list[TextChunkSpan] = []
    step = chunk_size - chunk_overlap

    for seg in segments:
        seg_len = seg.char_end - seg.char_start
        if seg_len <= 0:
            continue
        if seg_len <= chunk_size:
            text = full_text[seg.char_start : seg.char_end]
            if text.strip():
                chunks.append(
                    TextChunkSpan(
                        segment_id=seg.segment_id,
                        char_start=seg.char_start,
                        char_end=seg.char_end,
                        text=text,
                    )
                )
            continue

        offset = seg.char_start
        while offset < seg.char_end:
            end = min(offset + chunk_size, seg.char_end)
            text = full_text[offset:end]
            if text.strip():
                chunks.append(
                    TextChunkSpan(
                        segment_id=seg.segment_id,
                        char_start=offset,
                        char_end=end,
                        text=text,
                    )
                )
            if end >= seg.char_end:
                break
            offset += step

    return chunks
