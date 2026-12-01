"""Squelette épistémique fixe v1.2, horloge UTC, UUIDv7 et dérivation voix/confiance."""

import os
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum

# Seuls 3 invariants système dans le Vault (§2.5)
SYSTEM_VAULT_INVARIANTS: tuple[str, ...] = ("self", "inbox", "archive")

# Type d'horloge injectable pour des tests déterministes
ClockFn = Callable[[], datetime]


class OntologyViolationError(ValueError):
    """Levée lorsqu'une opération viole un principe fondateur ou une règle épistémique."""


def utc_now() -> datetime:
    """Retourne l'horodatage courant en UTC."""
    return datetime.now(UTC)


def format_utc_iso(dt: datetime) -> str:
    """Formate un datetime en ISO-8601 UTC à précision fixe (`...Z`), conforme §5.1."""
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=UTC)
    else:
        utc_dt = dt.astimezone(UTC)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def generate_uuidv7() -> str:
    """Génère un identifiant UUIDv7 (RFC 9562) ordonné chronologiquement."""
    unix_ms = time.time_ns() // 1_000_000
    rand_bytes = bytearray(os.urandom(10))
    rand_a = ((rand_bytes[0] & 0x0F) << 8) | rand_bytes[1]
    rand_b = int.from_bytes(rand_bytes[2:10], "big") & ((1 << 62) - 1)
    value = (unix_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return str(uuid.UUID(int=value))


class ActorKind(StrEnum):
    """Catégorie d'acteur authentifié (§5.1)."""

    HUMAN_CHANNEL = "human_channel"
    TRUSTED_HOOK = "trusted_hook"
    SYSTEM = "system"
    AGENT = "agent"
    MCP_CLIENT = "mcp_client"


class AuthorVoice(StrEnum):
    """Séparation stricte et dérivée des deux voix (§2.2)."""

    USER = "user"
    AUGMENTED = "augmented"


class SourceType(StrEnum):
    USER_NOTE = "user_note"
    VOICE_TRANSCRIPT = "voice_transcript"
    BOOK_CHAPTER = "book_chapter"
    PEER_REVIEWED = "peer_reviewed"
    TEXTBOOK = "textbook"
    OFFICIAL_DOC = "official_doc"
    PREPRINT = "preprint"
    PRESS = "press"
    BLOG = "blog"
    CODE_SESSION = "code_session"
    AGENT_REPORT = "agent_report"
    CODE_MAP = "code_map"
    WEB_CLIP = "web_clip"


class CaptureChannel(StrEnum):
    CLI = "cli"
    TELEGRAM = "telegram"
    CLAUDE_CODE_HOOK = "claude_code_hook"
    IMPORT_LOCAL = "import_local"
    FETCH_SOURCE = "fetch_source"
    MCP = "mcp"


class TrustTier(StrEnum):
    USER_VERBATIM = "user_verbatim"
    VERIFIED_REF = "verified_ref"
    TOOL_GENERATED = "tool_generated"
    UNVERIFIED_WEB = "unverified_web"
    AGENT_SUBMITTED = "agent_submitted"


class ExtractionPolicy(StrEnum):
    OWN_SEGMENTS = "own_segments"
    ALL_SEGMENTS = "all_segments"
    PASSAGES_ONLY = "passages_only"
    ON_DEMAND = "on_demand"


class SegmentSpeaker(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    EXTERNAL_AUTHOR = "external_author"
    UNKNOWN = "unknown"


class SegmentOriginKind(StrEnum):
    OWN = "own"
    QUOTED = "quoted"
    ASSISTANT_TEXT = "assistant_text"
    TOOL_OUTPUT = "tool_output"
    EXTERNAL_TEXT = "external_text"


class DependencyType(StrEnum):
    CITES = "cites"
    REPLICATES = "replicates"
    SUMMARIZES = "summarizes"
    CONTESTS = "contests"
    SAME_AUTHOR = "same_author"
    NEAR_DUPLICATE = "near_duplicate"


class ClaimType(StrEnum):
    FACT = "fact"
    POSITION = "position"
    PROCEDURE = "procedure"
    EVENT = "event"
    PREFERENCE = "preference"
    DECISION = "decision"
    GAP = "gap"


class UserStance(StrEnum):
    """Non redondant avec `epistemic_mode` (§2.2, §5.3)."""

    BELIEF = "belief"
    LEARNING_NOTE = "learning_note"
    DECISION = "decision"
    PREFERENCE = "preference"


class EpistemicMode(StrEnum):
    ASSERTED = "asserted"
    REPORTED = "reported"
    HYPOTHETICAL = "hypothetical"
    QUESTION = "question"


class ClaimScope(StrEnum):
    BOX_LOCAL = "box_local"
    GLOBAL_TRANSVERSAL = "global_transversal"


class DomainSensitivity(StrEnum):
    NORMAL = "normal"
    SENSITIVE = "sensitive"


class VolatilityTier(StrEnum):
    EPHEMERAL = "ephemeral"
    FAST_MOVING = "fast_moving"
    SLOW_MOVING = "slow_moving"
    TIMELESS = "timeless"


class ReviewState(StrEnum):
    """État orthogonal de revue humaine (§5.3)."""

    SELF_AUTHORED = "self_authored"
    UNREVIEWED = "unreviewed"
    VALIDATED = "validated"
    REJECTED = "rejected"


class RejectionKind(StrEnum):
    GARBAGE = "garbage"
    REFUTED = "refuted"


class EpistemicClass(StrEnum):
    STANDARD = "standard"
    EXPLORATORY = "exploratory"


class NliVerdict(StrEnum):
    ENTAILS = "entails"
    NEUTRAL = "neutral"
    CONTRADICTS = "contradicts"


class RelationType(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    REFINES = "refines"
    SUPERSEDES = "supersedes"
    DEPENDS_ON = "depends_on"


class TensionKind(StrEnum):
    DIRECT_CONFLICT = "direct_conflict"
    SCOPE_DIFFERENCE = "scope_difference"
    TEMPORAL_DIFFERENCE = "temporal_difference"
    SOURCE_DISAGREEMENT = "source_disagreement"


class TensionStatus(StrEnum):
    OPEN = "open"
    RESOLVED_KEEP_USER = "resolved_keep_user"
    RESOLVED_ADOPT_NEW = "resolved_adopt_new"
    RESOLVED_COEXIST = "resolved_coexist"
    DEFERRED_INVESTIGATE = "deferred_investigate"


class BoxStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    COOLED = "cooled"
    ARCHIVED = "archived"
    DELETED = "deleted"
    PURGED = "purged"


class ConceptStatus(StrEnum):
    PROPOSED = "proposed"
    VALIDATED = "validated"


class MasteryLevel(StrEnum):
    SEEN = "seen"
    UNDERSTOOD = "understood"
    MASTERED = "mastered"
    GAP = "gap"


class DigestItemStatus(StrEnum):
    PENDING = "pending"
    DECIDED = "decided"
    EXPIRED = "expired"


class EventType(StrEnum):
    """Événements métier canoniques de `memory_events` (§5.1, 37 types, sans `CLAIM_EXPOSED`)."""

    # Acteurs
    ACTOR_REGISTERED = "ACTOR_REGISTERED"
    ACTOR_KEY_REVOKED = "ACTOR_KEY_REVOKED"

    # Sources & Sécurité
    SOURCE_INGESTED = "SOURCE_INGESTED"
    SOURCE_DEPENDENCY_RECORDED = "SOURCE_DEPENDENCY_RECORDED"
    SOURCE_RELIABILITY_UPDATED = "SOURCE_RELIABILITY_UPDATED"
    SOURCE_RETRACTED = "SOURCE_RETRACTED"
    SOURCE_PURGED = "SOURCE_PURGED"
    SECRET_REDACTED = "SECRET_REDACTED"

    # Claims
    CLAIM_PROPOSED = "CLAIM_PROPOSED"
    EVIDENCE_VERIFIED = "EVIDENCE_VERIFIED"
    CLAIM_VALIDATED = "CLAIM_VALIDATED"
    CLAIM_REJECTED = "CLAIM_REJECTED"
    CLAIM_REOPENED = "CLAIM_REOPENED"
    CLAIM_MARKED_RECHECK = "CLAIM_MARKED_RECHECK"
    CLAIM_RECHECK_CLEARED = "CLAIM_RECHECK_CLEARED"
    CLAIM_EXPIRED_UNREVIEWED = "CLAIM_EXPIRED_UNREVIEWED"
    CLAIM_PROMOTED_GLOBAL = "CLAIM_PROMOTED_GLOBAL"

    # Usage utile & escalade
    CLAIM_CITED = "CLAIM_CITED"
    DIGEST_ESCALATED = "DIGEST_ESCALATED"

    # Relations
    RELATION_CREATED = "RELATION_CREATED"
    TENSION_RESOLVED = "TENSION_RESOLVED"
    TENSION_DEFERRED = "TENSION_DEFERRED"

    # Boxes & Concepts
    BOX_PROPOSED = "BOX_PROPOSED"
    BOX_CREATED = "BOX_CREATED"
    BOX_COOLED = "BOX_COOLED"
    BOX_ARCHIVED = "BOX_ARCHIVED"
    BOX_PURGED = "BOX_PURGED"
    BOX_BOUND = "BOX_BOUND"
    CONCEPT_PROPOSED = "CONCEPT_PROPOSED"
    CONCEPT_VALIDATED = "CONCEPT_VALIDATED"
    CONCEPT_MERGED = "CONCEPT_MERGED"
    CONCEPT_RELATION_PROPOSED = "CONCEPT_RELATION_PROPOSED"
    CONCEPT_RELATION_VALIDATED = "CONCEPT_RELATION_VALIDATED"

    # Apprentissage & Digest
    LEARNING_ATTEMPT_RECORDED = "LEARNING_ATTEMPT_RECORDED"
    DIGEST_ITEM_CREATED = "DIGEST_ITEM_CREATED"
    DIGEST_ITEM_DECIDED = "DIGEST_ITEM_DECIDED"
    DIGEST_ITEM_EXPIRED = "DIGEST_ITEM_EXPIRED"


# ----------------------------------------------------------------------
# Dérivation stricte de la voix et du trust_tier (§2.2, §2.8, §5.2)
# ----------------------------------------------------------------------


def derive_segment_voice(
    origin_kind: SegmentOriginKind,
    actor_may_write_user_voice: bool,
) -> AuthorVoice:
    """La voix est dérivée du segment et de l'acteur : jamais déclarée par l'appelant."""
    if origin_kind == SegmentOriginKind.OWN and actor_may_write_user_voice:
        return AuthorVoice.USER
    return AuthorVoice.AUGMENTED


def derive_trust_tier(
    actor_kind: ActorKind,
    capture_channel: CaptureChannel,
    source_type: SourceType,
) -> TrustTier:
    """Dérive le niveau de confiance d'une source depuis l'acteur, le canal et le type."""
    # `fetch_source` télécharge une URL externe côté serveur (jamais auto-rédigé par l'agent)
    if capture_channel == CaptureChannel.FETCH_SOURCE:
        return TrustTier.UNVERIFIED_WEB

    # Anti-auto-citation (§2.8) : tout contenu soumis directement par un agent ou client MCP est `agent_submitted`
    if actor_kind in (ActorKind.AGENT, ActorKind.MCP_CLIENT) or capture_channel == CaptureChannel.MCP:
        return TrustTier.AGENT_SUBMITTED

    if actor_kind == ActorKind.HUMAN_CHANNEL and capture_channel in (
        CaptureChannel.CLI,
        CaptureChannel.TELEGRAM,
    ):
        return TrustTier.USER_VERBATIM

    if actor_kind == ActorKind.TRUSTED_HOOK and capture_channel == CaptureChannel.CLAUDE_CODE_HOOK:
        if source_type == SourceType.CODE_MAP:
            return TrustTier.TOOL_GENERATED
        return TrustTier.USER_VERBATIM

    if capture_channel == CaptureChannel.IMPORT_LOCAL and source_type in (
        SourceType.BOOK_CHAPTER,
        SourceType.PEER_REVIEWED,
        SourceType.TEXTBOOK,
        SourceType.OFFICIAL_DOC,
        SourceType.PREPRINT,
    ):
        return TrustTier.VERIFIED_REF

    if source_type == SourceType.CODE_MAP:
        return TrustTier.TOOL_GENERATED

    if capture_channel == CaptureChannel.FETCH_SOURCE or source_type in (
        SourceType.WEB_CLIP,
        SourceType.BLOG,
        SourceType.PRESS,
    ):
        return TrustTier.UNVERIFIED_WEB

    return TrustTier.VERIFIED_REF
