"""Squelette épistémique fixe, transitions autorisées et garde-fous non négociables."""

import os
import time
import uuid
from enum import StrEnum

# Seuls 3 invariants système dans le Vault (aucune taxonomie codée en dur)
SYSTEM_VAULT_INVARIANTS: tuple[str, ...] = ("self", "inbox", "archive")

HUMAN_ACTOR_ID = "user"


class OntologyViolationError(ValueError):
    """Levée lorsqu'une opération viole un principe fondateur ou une transition autorisée."""


class AuthorVoice(StrEnum):
    """Séparation stricte entre la voix de l'utilisateur et les connaissances augmentées."""

    USER = "user"
    AUGMENTED = "augmented"


class SourceType(StrEnum):
    USER_NOTE = "user_note"
    VOICE_TRANSCRIPT = "voice_transcript"
    BOOK_CHAPTER = "book_chapter"
    CODE_RETRO = "code_retro"
    AGENT_REPORT = "agent_report"
    WEB_CLIP = "web_clip"


class TrustTier(StrEnum):
    USER_VERBATIM = "user_verbatim"
    VERIFIED_REF = "verified_ref"
    UNVERIFIED_WEB = "unverified_web"


class ClaimType(StrEnum):
    FACT = "fact"
    POSITION = "position"
    PROCEDURE = "procedure"
    EVENT = "event"
    PREFERENCE = "preference"
    DECISION = "decision"
    GAP = "gap"


class ClaimScope(StrEnum):
    BOX_LOCAL = "box_local"
    GLOBAL_TRANSVERSAL = "global_transversal"


class DomainSensitivity(StrEnum):
    NORMAL = "normal"
    SENSITIVE = "sensitive"


class ReviewStatus(StrEnum):
    USER_VERBATIM = "user_verbatim"
    VALIDATED = "validated"
    UNVALIDATED = "unvalidated"
    REJECTED = "rejected"
    EXPIRED_UNREVIEWED = "expired_unreviewed"


class RelationType(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    REFINES = "refines"
    SUPERSEDES = "supersedes"
    DEPENDS_ON = "depends_on"


class TensionStatus(StrEnum):
    OPEN = "open"
    RESOLVED_KEEP_USER = "resolved_keep_user"
    RESOLVED_ADOPT_NEW = "resolved_adopt_new"
    RESOLVED_COEXIST = "resolved_coexist"


class BoxStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    COOLED = "cooled"
    ARCHIVED = "archived"
    DELETED = "deleted"


class ConceptStatus(StrEnum):
    PROPOSED = "proposed"
    VALIDATED = "validated"


class MasteryLevel(StrEnum):
    SEEN = "seen"
    UNDERSTOOD = "understood"
    MASTERED = "mastered"
    GAP = "gap"


class EventType(StrEnum):
    SOURCE_INGESTED = "SOURCE_INGESTED"
    CLAIM_PROPOSED = "CLAIM_PROPOSED"
    CLAIM_VALIDATED = "CLAIM_VALIDATED"
    CLAIM_REJECTED = "CLAIM_REJECTED"
    CLAIM_EXPIRED = "CLAIM_EXPIRED"
    RELATION_CREATED = "RELATION_CREATED"
    TENSION_RESOLVED = "TENSION_RESOLVED"
    BOX_CREATED = "BOX_CREATED"
    BOX_ACTIVATED = "BOX_ACTIVATED"
    BOX_COOLED = "BOX_COOLED"
    BOX_ARCHIVED = "BOX_ARCHIVED"
    CLAIM_PROMOTED_GLOBAL = "CLAIM_PROMOTED_GLOBAL"
    CONCEPT_PROPOSED = "CONCEPT_PROPOSED"
    CONCEPT_VALIDATED = "CONCEPT_VALIDATED"
    CONCEPT_MERGED = "CONCEPT_MERGED"


# Transitions autorisées pour `claims.review_status`
ALLOWED_REVIEW_STATUS_TRANSITIONS: dict[ReviewStatus, frozenset[ReviewStatus]] = {
    ReviewStatus.USER_VERBATIM: frozenset({ReviewStatus.USER_VERBATIM}),
    ReviewStatus.UNVALIDATED: frozenset(
        {
            ReviewStatus.VALIDATED,
            ReviewStatus.REJECTED,
            ReviewStatus.EXPIRED_UNREVIEWED,
        }
    ),
    ReviewStatus.EXPIRED_UNREVIEWED: frozenset(
        {
            ReviewStatus.VALIDATED,
            ReviewStatus.REJECTED,
        }
    ),
    ReviewStatus.VALIDATED: frozenset({ReviewStatus.REJECTED}),
    ReviewStatus.REJECTED: frozenset(),
}

# Transitions autorisées pour `boxes.status`
ALLOWED_BOX_STATUS_TRANSITIONS: dict[BoxStatus, frozenset[BoxStatus]] = {
    BoxStatus.PROPOSED: frozenset({BoxStatus.ACTIVE, BoxStatus.ARCHIVED, BoxStatus.DELETED}),
    BoxStatus.ACTIVE: frozenset({BoxStatus.COOLED, BoxStatus.ARCHIVED, BoxStatus.DELETED}),
    BoxStatus.COOLED: frozenset({BoxStatus.ACTIVE, BoxStatus.ARCHIVED, BoxStatus.DELETED}),
    BoxStatus.ARCHIVED: frozenset({BoxStatus.ACTIVE, BoxStatus.DELETED}),
    BoxStatus.DELETED: frozenset(),
}

# Transitions autorisées pour `relations.tension_status`
ALLOWED_TENSION_TRANSITIONS: dict[TensionStatus, frozenset[TensionStatus]] = {
    TensionStatus.OPEN: frozenset(
        {
            TensionStatus.RESOLVED_KEEP_USER,
            TensionStatus.RESOLVED_ADOPT_NEW,
            TensionStatus.RESOLVED_COEXIST,
        }
    ),
    TensionStatus.RESOLVED_KEEP_USER: frozenset(),
    TensionStatus.RESOLVED_ADOPT_NEW: frozenset(),
    TensionStatus.RESOLVED_COEXIST: frozenset(),
}

HUMAN_ONLY_EVENTS: frozenset[EventType] = frozenset(
    {
        EventType.CLAIM_VALIDATED,
        EventType.CLAIM_REJECTED,
        EventType.TENSION_RESOLVED,
        EventType.CLAIM_PROMOTED_GLOBAL,
        EventType.BOX_ACTIVATED,
        EventType.CONCEPT_VALIDATED,
        EventType.CONCEPT_MERGED,
    }
)


def generate_uuidv7() -> str:
    """Génère un identifiant UUIDv7 (RFC 9562) ordonné chronologiquement."""
    unix_ms = time.time_ns() // 1_000_000
    rand_bytes = bytearray(os.urandom(10))
    # 48 bits timestamp ms | 4 bits version (0111) | 12 bits rand_a | 2 bits variant (10) | 62 bits rand_b
    rand_a = ((rand_bytes[0] & 0x0F) << 8) | rand_bytes[1]
    rand_b = int.from_bytes(rand_bytes[2:10], "big") & ((1 << 62) - 1)

    value = (unix_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return str(uuid.UUID(int=value))


def is_human_actor(actor_id: str) -> bool:
    """Retourne True uniquement pour l'utilisateur humain."""
    return actor_id == HUMAN_ACTOR_ID


def assert_human_actor(actor_id: str, action: str) -> None:
    """Interdit aux agents/workers d'exécuter une action réservée à l'humain."""
    if not is_human_actor(actor_id):
        raise OntologyViolationError(
            f"L'acteur '{actor_id}' ne peut pas exécuter '{action}' : action réservée à '{HUMAN_ACTOR_ID}'."
        )


def validate_voice_status_pair(voice: AuthorVoice, status: ReviewStatus) -> None:
    """Vérifie la cohérence stricte entre voix (`user` vs `augmented`) et statut."""
    if voice == AuthorVoice.USER and status != ReviewStatus.USER_VERBATIM:
        raise OntologyViolationError(
            f"Un claim de voix 'user' doit avoir le statut 'user_verbatim', pas '{status}'."
        )
    if voice == AuthorVoice.AUGMENTED and status == ReviewStatus.USER_VERBATIM:
        raise OntologyViolationError(
            "Un claim de voix 'augmented' ne peut jamais avoir le statut 'user_verbatim'."
        )


def validate_actor_claim_proposal(
    actor_id: str,
    voice: AuthorVoice,
    review_status: ReviewStatus,
) -> None:
    """Applique les garde-fous lors de l'enregistrement d'un claim."""
    validate_voice_status_pair(voice, review_status)
    if not is_human_actor(actor_id):
        if voice == AuthorVoice.USER:
            raise OntologyViolationError(
                f"L'acteur '{actor_id}' ne peut pas usurper la voix 'user'."
            )
        if review_status != ReviewStatus.UNVALIDATED:
            raise OntologyViolationError(
                f"L'acteur '{actor_id}' ne peut proposer que des claims 'unvalidated' (reçu '{review_status}')."
            )


def validate_review_transition(current: ReviewStatus, target: ReviewStatus) -> None:
    """Vérifie qu'une transition de `review_status` est permise."""
    allowed = ALLOWED_REVIEW_STATUS_TRANSITIONS[current]
    if target not in allowed:
        raise OntologyViolationError(
            f"Transition de statut de revue interdite : '{current}' -> '{target}'."
        )


def validate_box_transition(current: BoxStatus, target: BoxStatus) -> None:
    """Vérifie qu'une transition de `boxes.status` est permise."""
    allowed = ALLOWED_BOX_STATUS_TRANSITIONS[current]
    if target not in allowed:
        raise OntologyViolationError(
            f"Transition de statut de Box interdite : '{current}' -> '{target}'."
        )


def validate_tension_transition(current: TensionStatus, target: TensionStatus) -> None:
    """Vérifie qu'une transition de `tension_status` est permise."""
    allowed = ALLOWED_TENSION_TRANSITIONS[current]
    if target not in allowed:
        raise OntologyViolationError(
            f"Transition de tension interdite : '{current}' -> '{target}'."
        )
