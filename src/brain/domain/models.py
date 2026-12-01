"""Modèles Pydantic v2 du domaine (alignés sur architecture.md v1.2.1, §5 — 23 tables)."""

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from brain.domain.ontology import (
    ActorKind,
    AuthorVoice,
    BoxStatus,
    CaptureChannel,
    ClaimScope,
    ClaimType,
    ConceptStatus,
    DependencyType,
    DigestItemStatus,
    DomainSensitivity,
    EpistemicClass,
    EpistemicMode,
    EventType,
    ExtractionPolicy,
    MasteryLevel,
    NliVerdict,
    RejectionKind,
    RelationType,
    ReviewState,
    SegmentOriginKind,
    SegmentSpeaker,
    SourceType,
    TensionKind,
    TensionStatus,
    TrustTier,
    UserStance,
    VolatilityTier,
    format_utc_iso,
    generate_uuidv7,
    utc_now,
)

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Format canonique (§2.2) : 'user' | 'agent:<slug>' | 'mcp:<client_id>' | 'book:<id>' | 'source:<source_id>'
_AUTHOR_REF_RE = re.compile(r"^(?:user|(?:agent|mcp|book|source):[A-Za-z0-9._:/-]+)$")


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class Actor(BaseModel):
    """Acteur authentifié (§5.1) dont les droits déterminent la voix et la validation."""

    actor_id: str = Field(min_length=1)
    actor_kind: ActorKind
    may_write_user_voice: bool = False
    may_resolve: bool = False
    api_key_hash: str | None = None
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_rights(self) -> "Actor":
        if self.may_resolve and self.actor_kind != ActorKind.HUMAN_CHANNEL:
            raise ValueError("Seul un acteur 'human_channel' peut avoir may_resolve=True.")
        if self.may_write_user_voice and self.actor_kind not in (
            ActorKind.HUMAN_CHANNEL,
            ActorKind.TRUSTED_HOOK,
        ):
            raise ValueError(
                "Seul un 'human_channel' ou 'trusted_hook' peut écrire sur la voix 'user'."
            )
        return self


class MemoryEvent(BaseModel):
    """Événement métier immuable de `memory_events` (§5.1, horodatage UTC fixe `...Z`)."""

    model_config = ConfigDict(frozen=True)

    seq: int | None = None
    event_id: str = Field(default_factory=generate_uuidv7)
    schema_version: int = Field(default=1, ge=1)
    event_type: EventType
    actor_id: str = Field(min_length=1)
    payload: dict[str, Any]
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("created_at")
    @classmethod
    def _normalize_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return format_utc_iso(value)


class Source(BaseModel):
    """Niveau 3 (L0) — Source brute immuable (sans `author_voice`, portée par les segments)."""

    source_id: str = Field(default_factory=generate_uuidv7)
    file_path: str = Field(min_length=1, description="Chemin relatif à vault/sources/ ou vault-sensitive/<slug>/.")
    attachment_path: str | None = None
    sha256_hash: str
    source_type: SourceType
    source_origin: str = Field(min_length=1)
    capture_channel: CaptureChannel
    actor_id: str = Field(min_length=1)
    box_id: str | None = None
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL
    trust_tier: TrustTier
    extraction_policy: ExtractionPolicy = ExtractionPolicy.OWN_SEGMENTS
    captured_at: datetime = Field(default_factory=utc_now)

    @field_validator("sha256_hash")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        lowered = value.lower()
        if not _SHA256_RE.match(lowered):
            raise ValueError("sha256_hash doit être une empreinte hexadécimale de 64 caractères.")
        return lowered


class SourceSegment(BaseModel):
    """Segment L0 portant l'attribution du locuteur et la voix dérivée (§5.2)."""

    segment_id: str = Field(default_factory=generate_uuidv7)
    source_id: str = Field(min_length=1)
    seg_index: int = Field(ge=0)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    speaker: SegmentSpeaker
    origin_kind: SegmentOriginKind
    voice: AuthorVoice
    parser_version: str = Field(default="v1")

    @model_validator(mode="after")
    def _validate_bounds(self) -> "SourceSegment":
        if self.char_end <= self.char_start:
            raise ValueError("char_end doit être strictement supérieur à char_start.")
        return self


class SourceDependency(BaseModel):
    """Dépendance entre deux sources pour le clustering B+ (§5.2)."""

    dep_id: str = Field(default_factory=generate_uuidv7)
    from_source_id: str = Field(min_length=1)
    to_source_id: str = Field(min_length=1)
    dependency_type: DependencyType
    p_dep: float = Field(default=1.0, ge=0.0, le=1.0)
    signals: dict[str, Any] = Field(default_factory=dict)
    detector_version: str = Field(default="v1")
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_diff(self) -> "SourceDependency":
        if self.from_source_id == self.to_source_id:
            raise ValueError("Une source ne peut pas dépendre d'elle-même.")
        return self


class ClaimEmbedding(BaseModel):
    """23e table (§5.2) — Suivi versionné des embeddings de claims."""

    claim_id: str = Field(min_length=1)
    embedding_model_id: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=utc_now)


class Claim(BaseModel):
    """Niveau 4 (L1) — Affirmation atomique à états orthogonaux et traçabilité 10–15 ans."""

    claim_id: str = Field(default_factory=generate_uuidv7)
    claim_text: str = Field(min_length=1)
    claim_type: ClaimType
    user_stance: UserStance | None = None
    epistemic_mode: EpistemicMode = EpistemicMode.ASSERTED
    attribution: str | None = None
    qualifier: str | None = None
    voice: AuthorVoice
    proposed_by: str = Field(min_length=1)
    author_ref: str = Field(min_length=1)
    box_id: str | None = None
    scope: ClaimScope = ClaimScope.BOX_LOCAL
    domain_sensitivity: DomainSensitivity = DomainSensitivity.NORMAL
    volatility_override: VolatilityTier | None = None

    # États orthogonaux
    review_state: ReviewState
    rejection_kind: RejectionKind | None = None
    refutation_rationale: str | None = None
    epistemic_class: EpistemicClass = EpistemicClass.STANDARD
    needs_recheck: bool = False
    expired_unreviewed: bool = False

    # Traçabilité 10-15 ans (§5.3)
    derived_by_model: str | None = None
    derived_by_prompt: str | None = None
    derived_by_version: str | None = None

    # Bi-temporel
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    learned_at: datetime = Field(default_factory=utc_now)

    @field_validator("author_ref")
    @classmethod
    def _validate_author_ref(cls, value: str) -> str:
        if not _AUTHOR_REF_RE.match(value):
            raise ValueError(
                "author_ref doit respecter le format canonique : "
                "'user' | 'agent:<slug>' | 'mcp:<client_id>' | 'book:<id>' | 'source:<source_id>'."
            )
        return value

    @model_validator(mode="after")
    def _validate_invariants(self) -> "Claim":
        if self.rejection_kind is not None and self.review_state != ReviewState.REJECTED:
            raise ValueError("rejection_kind ne peut être défini que si review_state='rejected'.")
        if self.rejection_kind == RejectionKind.REFUTED and (
            self.refutation_rationale is None or not self.refutation_rationale.strip()
        ):
            raise ValueError("rejection_kind='refuted' exige un refutation_rationale non vide.")
        if self.epistemic_mode == EpistemicMode.REPORTED and (
            self.attribution is None or not self.attribution.strip()
        ):
            raise ValueError("epistemic_mode='reported' exige une attribution non vide.")
        if self.user_stance is not None and self.voice != AuthorVoice.USER:
            raise ValueError("user_stance ne s'applique qu'à un claim de voix 'user'.")
        if self.valid_from is not None and self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to ne peut pas être antérieur à valid_from.")
        return self


class ClaimEvidence(BaseModel):
    """Preuve exacte reliant un claim à un segment L0 (§5.3)."""

    evidence_id: str = Field(default_factory=generate_uuidv7)
    claim_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    segment_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    is_primary: bool = True
    source_origin: str = Field(min_length=1)
    nli_verdict: NliVerdict | None = None
    nli_model_id: str | None = None
    verified_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_quote_bounds(self) -> "ClaimEvidence":
        if self.char_end <= self.char_start:
            raise ValueError("char_end doit être strictement supérieur à char_start.")
        return self


class ClaimUsage(BaseModel):
    """Projection d'usage utile issue uniquement de `CLAIM_CITED` (§5.3)."""

    claim_id: str = Field(min_length=1)
    cited_count: int = Field(default=0, ge=0)
    last_cited_at: datetime | None = None


class Relation(BaseModel):
    """Arête épistémique L2 entre deux claims (§5.4)."""

    relation_id: str = Field(default_factory=generate_uuidv7)
    from_claim_id: str = Field(min_length=1)
    to_claim_id: str = Field(min_length=1)
    relation_type: RelationType
    rationale: str = Field(min_length=1)
    detected_by: str = Field(min_length=1)
    is_tension: bool = False
    tension_kind: TensionKind | None = None
    tension_status: TensionStatus | None = None
    snoozed_until: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_relation(self) -> "Relation":
        if self.from_claim_id == self.to_claim_id:
            raise ValueError("Une relation ne peut pas relier un claim à lui-même.")
        if self.is_tension and self.tension_status is None:
            raise ValueError("Une relation marquée is_tension=True exige un tension_status.")
        if not self.is_tension and (self.tension_status is not None or self.tension_kind is not None):
            raise ValueError("tension_status / tension_kind exigent is_tension=True.")
        if self.snoozed_until is not None and self.tension_status != TensionStatus.DEFERRED_INVESTIGATE:
            raise ValueError("snoozed_until n'est valide que si tension_status='deferred_investigate'.")
        return self


class Box(BaseModel):
    """Contexte dynamique isolé (§5.4)."""

    box_id: str = Field(default_factory=generate_uuidv7)
    slug: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    status: BoxStatus = BoxStatus.PROPOSED
    is_sensitive: bool = False
    db_path: str | None = None
    volatility_tier: VolatilityTier = VolatilityTier.SLOW_MOVING
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not _SLUG_RE.match(value):
            raise ValueError(
                "Le slug d'une Box doit être en minuscules avec tirets (ex: 'work-1glink')."
            )
        return value


class BoxBinding(BaseModel):
    box_id: str = Field(min_length=1)
    binding_id: str = Field(default_factory=generate_uuidv7)
    binding_type: str = Field(min_length=1)
    binding_value: str = Field(min_length=1)


class Concept(BaseModel):
    concept_id: str = Field(default_factory=generate_uuidv7)
    canonical_name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    external_uri: str | None = None
    status: ConceptStatus = ConceptStatus.PROPOSED


class ConceptRelation(BaseModel):
    from_concept_id: str = Field(min_length=1)
    to_concept_id: str = Field(min_length=1)
    relation_type: str = Field(min_length=1)
    status: ConceptStatus = ConceptStatus.PROPOSED

    @model_validator(mode="after")
    def _validate_diff(self) -> "ConceptRelation":
        if self.from_concept_id == self.to_concept_id:
            raise ValueError("Une relation de concept ne peut pas être réflexive.")
        return self


class LearningState(BaseModel):
    concept_id: str = Field(min_length=1)
    mastery_level: MasteryLevel = MasteryLevel.SEEN
    error_count: int = Field(default=0, ge=0)
    next_review_at: datetime | None = None
    fsrs_state: dict[str, Any] = Field(default_factory=dict)


class DigestItem(BaseModel):
    item_id: str = Field(default_factory=generate_uuidv7)
    item_type: str = Field(min_length=1)
    ref_id: str = Field(min_length=1)
    priority_tier: int = Field(ge=1)
    priority_inputs: dict[str, Any] = Field(default_factory=dict)
    status: DigestItemStatus = DigestItemStatus.PENDING
    decision: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    decided_at: datetime | None = None


class ExposureTelemetry(BaseModel):
    """Télémétrie opérationnelle haute fréquence — hors `memory_events` (§5.4)."""

    claim_id: str = Field(min_length=1)
    exposed_count: int = Field(default=0, ge=0)
    exposed_since_last_decision: int = Field(default=0, ge=0)
    last_exposed_at: datetime | None = None
    escalated_at: datetime | None = None


class LLMUsage(BaseModel):
    usage_id: str = Field(default_factory=generate_uuidv7)
    pipeline_name: str = Field(min_length=1)
    source_id: str | None = None
    model_id: str = Field(min_length=1)
    sensitivity_route: DomainSensitivity = DomainSensitivity.NORMAL
    tokens_in: int = Field(ge=0)
    tokens_cached: int = Field(default=0, ge=0)
    tokens_out: int = Field(ge=0)
    cost_usd: float = Field(ge=0.0)
    created_at: datetime = Field(default_factory=utc_now)
