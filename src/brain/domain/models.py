"""Modèles Pydantic v2 du domaine (alignés sur le schéma Section 5 d'architecture.md)."""

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from brain.domain.ontology import (
    AuthorVoice,
    BoxStatus,
    ClaimScope,
    ClaimType,
    ConceptStatus,
    DomainSensitivity,
    EventType,
    MasteryLevel,
    RelationType,
    ReviewStatus,
    SourceType,
    TensionStatus,
    TrustTier,
    generate_uuidv7,
    validate_voice_status_pair,
)

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def system_now() -> datetime:
    """Retourne l'horodatage courant à l'heure du système (timezone locale incluse)."""
    return datetime.now().astimezone()


class MemoryEvent(BaseModel):
    """Événement immuable du journal `memory_events` (source de vérité de l'état)."""

    model_config = ConfigDict(frozen=True)

    event_id: str = Field(default_factory=generate_uuidv7)
    event_type: EventType
    actor_id: str = Field(min_length=1)
    payload: dict[str, Any]
    created_at: datetime = Field(default_factory=system_now)


class Source(BaseModel):
    """Niveau 3 (L0) — Source brute immuable stockée dans `vault/sources/`."""

    source_id: str = Field(default_factory=generate_uuidv7)
    file_path: str = Field(min_length=1, description="Chemin relatif à vault/sources/.")
    sha256_hash: str
    source_type: SourceType
    author_voice: AuthorVoice
    box_id: str | None = None
    trust_tier: TrustTier
    captured_at: datetime = Field(default_factory=system_now)

    @field_validator("sha256_hash")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        lowered = value.lower()
        if not _SHA256_RE.match(lowered):
            raise ValueError("sha256_hash doit être une empreinte hexadécimale de 64 caractères.")
        return lowered


class Claim(BaseModel):
    """Niveau 4 (L1) — Affirmation atomique avec preuve exacte dans une source L0."""

    claim_id: str = Field(default_factory=generate_uuidv7)
    claim_text: str = Field(min_length=1)
    claim_type: ClaimType
    voice: AuthorVoice
    author_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    evidence_quote: str = Field(min_length=1)
    evidence_char_start: int = Field(ge=0)
    evidence_char_end: int = Field(gt=0)
    box_id: str | None = None
    scope: ClaimScope = ClaimScope.BOX_LOCAL
    domain_sensitivity: DomainSensitivity = DomainSensitivity.NORMAL
    review_status: ReviewStatus
    valid_from: datetime = Field(default_factory=system_now)
    valid_to: datetime | None = None
    learned_at: datetime = Field(default_factory=system_now)
    access_count: int = Field(default=0, ge=0)
    last_accessed_at: datetime | None = None

    @model_validator(mode="after")
    def _validate_invariants(self) -> "Claim":
        if self.evidence_char_end <= self.evidence_char_start:
            raise ValueError("evidence_char_end doit être strictement supérieur à evidence_char_start.")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to ne peut pas être antérieur à valid_from.")
        validate_voice_status_pair(self.voice, self.review_status)
        return self


class Relation(BaseModel):
    """Niveau 4 (L2) — Arête épistémique typée entre deux claims (+ tensions)."""

    relation_id: str = Field(default_factory=generate_uuidv7)
    from_claim_id: str = Field(min_length=1)
    to_claim_id: str = Field(min_length=1)
    relation_type: RelationType
    rationale: str = Field(min_length=1)
    is_tension: bool = False
    tension_status: TensionStatus | None = None
    created_at: datetime = Field(default_factory=system_now)

    @model_validator(mode="after")
    def _validate_relation(self) -> "Relation":
        if self.from_claim_id == self.to_claim_id:
            raise ValueError("Une relation ne peut pas relier un claim à lui-même.")
        if self.is_tension and self.tension_status is None:
            raise ValueError("Une relation marquée is_tension=True exige un tension_status.")
        if not self.is_tension and self.tension_status is not None:
            raise ValueError("tension_status ne peut être défini que si is_tension=True.")
        return self


class Box(BaseModel):
    """Contexte dynamique isolé (`box_local`)."""

    box_id: str = Field(default_factory=generate_uuidv7)
    slug: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    status: BoxStatus = BoxStatus.PROPOSED
    created_at: datetime = Field(default_factory=system_now)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not _SLUG_RE.match(value):
            raise ValueError(
                "Le slug d'une Box doit être en minuscules avec tirets (ex: 'work-1glink')."
            )
        return value


class Concept(BaseModel):
    """Concept de l'ontologie induite par l'usage (Bigger Picture)."""

    concept_id: str = Field(default_factory=generate_uuidv7)
    canonical_name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    external_uri: str | None = None
    status: ConceptStatus = ConceptStatus.PROPOSED


class LearningState(BaseModel):
    """État de maîtrise et répétition espacée d'un concept."""

    concept_id: str = Field(min_length=1)
    mastery_level: MasteryLevel = MasteryLevel.SEEN
    error_count: int = Field(default=0, ge=0)
    next_review_at: datetime | None = None
    ease_factor: float = Field(default=2.5, ge=1.3)


class LLMUsage(BaseModel):
    """Journal de consommation et coût des appels LiteLLM."""

    usage_id: str = Field(default_factory=generate_uuidv7)
    pipeline_name: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    tokens_in: int = Field(ge=0)
    tokens_cached: int = Field(default=0, ge=0)
    tokens_out: int = Field(ge=0)
    cost_usd: float = Field(ge=0.0)
    created_at: datetime = Field(default_factory=system_now)
