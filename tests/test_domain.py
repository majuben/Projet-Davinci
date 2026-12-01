"""Tests unitaires du domaine v1.2, dérivation voix/confiance et machine à états (Étape 1.A)."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from brain.domain import (
    Actor,
    ActorKind,
    AuthorVoice,
    Box,
    BoxStatus,
    CaptureChannel,
    Claim,
    ClaimEvidence,
    ClaimScope,
    ClaimType,
    Concept,
    ConceptRelation,
    ConceptStatus,
    EpistemicClass,
    EpistemicMode,
    EventType,
    ExtractionPolicy,
    LLMUsage,
    MemoryEvent,
    OntologyViolationError,
    RejectionKind,
    Relation,
    RelationType,
    ReviewState,
    SegmentOriginKind,
    SegmentSpeaker,
    Source,
    SourceSegment,
    SourceType,
    TensionKind,
    TensionStatus,
    TrustTier,
    UserStance,
    VolatilityTier,
    assert_actor_may_resolve,
    derive_segment_voice,
    derive_trust_tier,
    format_utc_iso,
    generate_uuidv7,
    validate_box_transition,
    validate_claim_proposal,
    validate_claim_reopen,
    validate_review_transition,
    validate_tension_transition,
)

SAMPLE_SHA = hashlib.sha256(b"contenu L0").hexdigest()


def test_uuidv7_and_fixed_precision_utc_iso():
    id1 = generate_uuidv7()
    id2 = generate_uuidv7()
    assert uuid.UUID(id1).version == 7
    assert uuid.UUID(id2).version == 7
    assert id1 != id2

    dt = datetime(2026, 12, 1, 18, 30, 0, 123, tzinfo=UTC)
    assert format_utc_iso(dt) == "2026-12-01T18:30:00.000123Z"

    ev = MemoryEvent(
        event_type=EventType.SOURCE_INGESTED,
        actor_id="user:cli",
        payload={"source_id": "s1"},
        created_at=dt,
    )
    dumped = ev.model_dump(mode="json")
    assert dumped["created_at"] == "2026-12-01T18:30:00.000123Z"
    assert dumped["schema_version"] == 1
    assert "CLAIM_EXPOSED" not in {e.value for e in EventType}
    assert EventType.DIGEST_ESCALATED in EventType
    assert EventType.CLAIM_CITED in EventType


def test_actor_and_derivation_rules():
    human = Actor(
        actor_id="user:cli",
        actor_kind=ActorKind.HUMAN_CHANNEL,
        may_write_user_voice=True,
        may_resolve=True,
    )
    hook = Actor(
        actor_id="hook:claude_code",
        actor_kind=ActorKind.TRUSTED_HOOK,
        may_write_user_voice=True,
        may_resolve=False,
    )
    mcp_client = Actor(actor_id="mcp:claude_code", actor_kind=ActorKind.MCP_CLIENT)

    # Un client MCP / agent ne peut jamais avoir may_resolve ou may_write_user_voice
    with pytest.raises(ValidationError):
        Actor(actor_id="mcp:bad", actor_kind=ActorKind.MCP_CLIENT, may_resolve=True)
    with pytest.raises(ValidationError):
        Actor(actor_id="agent:bad", actor_kind=ActorKind.AGENT, may_write_user_voice=True)

    # Dérivation stricte de la voix par segment + acteur
    assert derive_segment_voice(SegmentOriginKind.OWN, human.may_write_user_voice) == AuthorVoice.USER
    assert derive_segment_voice(SegmentOriginKind.OWN, hook.may_write_user_voice) == AuthorVoice.USER
    assert derive_segment_voice(SegmentOriginKind.QUOTED, human.may_write_user_voice) == AuthorVoice.AUGMENTED
    assert derive_segment_voice(SegmentOriginKind.ASSISTANT_TEXT, True) == AuthorVoice.AUGMENTED
    assert derive_segment_voice(SegmentOriginKind.OWN, mcp_client.may_write_user_voice) == AuthorVoice.AUGMENTED

    # Dérivation stricte du trust_tier (anti-auto-citation)
    assert derive_trust_tier(ActorKind.MCP_CLIENT, CaptureChannel.MCP, SourceType.PEER_REVIEWED) == TrustTier.AGENT_SUBMITTED
    assert derive_trust_tier(ActorKind.AGENT, CaptureChannel.CLI, SourceType.AGENT_REPORT) == TrustTier.AGENT_SUBMITTED
    assert derive_trust_tier(ActorKind.HUMAN_CHANNEL, CaptureChannel.CLI, SourceType.USER_NOTE) == TrustTier.USER_VERBATIM
    assert derive_trust_tier(ActorKind.HUMAN_CHANNEL, CaptureChannel.IMPORT_LOCAL, SourceType.TEXTBOOK) == TrustTier.VERIFIED_REF
    assert derive_trust_tier(ActorKind.HUMAN_CHANNEL, CaptureChannel.FETCH_SOURCE, SourceType.WEB_CLIP) == TrustTier.UNVERIFIED_WEB
    assert derive_trust_tier(ActorKind.TRUSTED_HOOK, CaptureChannel.CLAUDE_CODE_HOOK, SourceType.CODE_MAP) == TrustTier.TOOL_GENERATED


def test_source_segment_claim_and_evidence_invariants():
    src = Source(
        file_path="2026/12/note.md",
        sha256_hash=SAMPLE_SHA,
        source_type=SourceType.USER_NOTE,
        source_origin="local:cli",
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        trust_tier=TrustTier.USER_VERBATIM,
        extraction_policy=ExtractionPolicy.OWN_SEGMENTS,
    )
    seg = SourceSegment(
        source_id=src.source_id,
        seg_index=0,
        char_start=120,
        char_end=180,
        speaker=SegmentSpeaker.USER,
        origin_kind=SegmentOriginKind.OWN,
        voice=AuthorVoice.USER,
    )
    claim = Claim(
        claim_text="Je préfère SQLite en mode WAL.",
        claim_type=ClaimType.PREFERENCE,
        user_stance=UserStance.PREFERENCE,
        voice=AuthorVoice.USER,
        proposed_by="user:cli",
        author_ref="user",
        review_state=ReviewState.SELF_AUTHORED,
    )
    ev = ClaimEvidence(
        claim_id=claim.claim_id,
        source_id=src.source_id,
        segment_id=seg.segment_id,
        quote="SQLite en mode WAL",
        char_start=131,
        char_end=149,
        source_origin="local:cli",
    )
    assert claim.scope == ClaimScope.BOX_LOCAL
    assert claim.valid_from is None
    assert ev.is_primary is True

    # CHECK constraints reproduits dans Pydantic
    with pytest.raises(ValidationError, match="rejection_kind"):
        Claim(
            claim_text="Test",
            claim_type=ClaimType.FACT,
            voice=AuthorVoice.AUGMENTED,
            proposed_by="sleep_worker",
            author_ref="book:1",
            review_state=ReviewState.UNREVIEWED,
            rejection_kind=RejectionKind.GARBAGE,
        )

    with pytest.raises(ValidationError, match="refutation_rationale"):
        Claim(
            claim_text="Test",
            claim_type=ClaimType.FACT,
            voice=AuthorVoice.AUGMENTED,
            proposed_by="sleep_worker",
            author_ref="book:1",
            review_state=ReviewState.REJECTED,
            rejection_kind=RejectionKind.REFUTED,
        )

    with pytest.raises(ValidationError, match="attribution"):
        Claim(
            claim_text="Le taux va monter",
            claim_type=ClaimType.POSITION,
            epistemic_mode=EpistemicMode.REPORTED,
            voice=AuthorVoice.AUGMENTED,
            proposed_by="sleep_worker",
            author_ref="source:press-1",
            review_state=ReviewState.UNREVIEWED,
        )

    with pytest.raises(ValidationError, match="author_ref"):
        Claim(
            claim_text="Test",
            claim_type=ClaimType.FACT,
            voice=AuthorVoice.AUGMENTED,
            proposed_by="sleep_worker",
            author_ref="invalid-ref",
            review_state=ReviewState.UNREVIEWED,
        )

    assert {s.value for s in UserStance} == {"belief", "learning_note", "decision", "preference"}

    with pytest.raises(ValidationError, match="user_stance"):
        Claim(
            claim_text="Test",
            claim_type=ClaimType.FACT,
            user_stance=UserStance.BELIEF,
            voice=AuthorVoice.AUGMENTED,
            proposed_by="sleep_worker",
            author_ref="book:1",
            review_state=ReviewState.UNREVIEWED,
        )


def test_state_machine_guards_and_anti_self_citation():
    assert_actor_may_resolve(ActorKind.HUMAN_CHANNEL, True, "CLAIM_VALIDATED")

    with pytest.raises(OntologyViolationError):
        assert_actor_may_resolve(ActorKind.MCP_CLIENT, False, "CLAIM_VALIDATED")
    with pytest.raises(OntologyViolationError):
        assert_actor_may_resolve(ActorKind.HUMAN_CHANNEL, False, "CLAIM_VALIDATED")

    # Anti-auto-citation : source agent_submitted -> exploratory obligatoire
    with pytest.raises(OntologyViolationError, match="exploratory"):
        validate_claim_proposal(
            actor_kind=ActorKind.MCP_CLIENT,
            segment_voice=AuthorVoice.AUGMENTED,
            claim_voice=AuthorVoice.AUGMENTED,
            review_state=ReviewState.UNREVIEWED,
            epistemic_class=EpistemicClass.STANDARD,
            trust_tier=TrustTier.AGENT_SUBMITTED,
        )

    validate_claim_proposal(
        actor_kind=ActorKind.MCP_CLIENT,
        segment_voice=AuthorVoice.AUGMENTED,
        claim_voice=AuthorVoice.AUGMENTED,
        review_state=ReviewState.UNREVIEWED,
        epistemic_class=EpistemicClass.EXPLORATORY,
        trust_tier=TrustTier.AGENT_SUBMITTED,
    )

    # Transitions revue + réouverture AGM
    validate_review_transition(ReviewState.UNREVIEWED, ReviewState.VALIDATED)
    validate_review_transition(
        ReviewState.UNREVIEWED,
        ReviewState.REJECTED,
        rejection_kind=RejectionKind.REFUTED,
        refutation_rationale="Contredit par benchmark reproductible.",
    )
    with pytest.raises(OntologyViolationError):
        validate_review_transition(
            ReviewState.UNREVIEWED,
            ReviewState.REJECTED,
            rejection_kind=RejectionKind.REFUTED,
            refutation_rationale="   ",
        )

    validate_claim_reopen(
        ReviewState.REJECTED,
        RejectionKind.REFUTED,
        AuthorVoice.AUGMENTED,
        ReviewState.UNREVIEWED,
    )
    with pytest.raises(OntologyViolationError):
        validate_claim_reopen(
            ReviewState.REJECTED,
            RejectionKind.GARBAGE,
            AuthorVoice.AUGMENTED,
            ReviewState.UNREVIEWED,
        )

    # Tensions & Boxes
    validate_tension_transition(TensionStatus.OPEN, TensionStatus.DEFERRED_INVESTIGATE)
    validate_tension_transition(TensionStatus.DEFERRED_INVESTIGATE, TensionStatus.RESOLVED_COEXIST)
    validate_box_transition(BoxStatus.PROPOSED, BoxStatus.ACTIVE)
    validate_box_transition(BoxStatus.ACTIVE, BoxStatus.PURGED)
    with pytest.raises(OntologyViolationError):
        validate_box_transition(BoxStatus.PURGED, BoxStatus.ACTIVE)


def test_relation_box_concept_and_usage_models():
    snooze = datetime.now(UTC) + timedelta(days=7)
    rel = Relation(
        from_claim_id="c1",
        to_claim_id="c2",
        relation_type=RelationType.CONTRADICTS,
        rationale="Conflit temporel",
        detected_by="sleep_worker",
        is_tension=True,
        tension_kind=TensionKind.TEMPORAL_DIFFERENCE,
        tension_status=TensionStatus.DEFERRED_INVESTIGATE,
        snoozed_until=snooze,
    )
    assert rel.snoozed_until == snooze

    with pytest.raises(ValidationError):
        Relation(
            from_claim_id="c1",
            to_claim_id="c2",
            relation_type=RelationType.CONTRADICTS,
            rationale="snooze invalide",
            detected_by="sleep_worker",
            is_tension=True,
            tension_status=TensionStatus.OPEN,
            snoozed_until=snooze,
        )

    box = Box(
        slug="health-personal",
        display_name="Santé",
        is_sensitive=True,
        volatility_tier=VolatilityTier.FAST_MOVING,
    )
    assert box.is_sensitive is True

    c1 = Concept(canonical_name="Subjective Logic", status=ConceptStatus.VALIDATED)
    c2 = Concept(canonical_name="Dempster-Shafer")
    crel = ConceptRelation(
        from_concept_id=c1.concept_id,
        to_concept_id=c2.concept_id,
        relation_type="generalizes",
    )
    usage = LLMUsage(
        pipeline_name="sleep_extract",
        source_id="s1",
        model_id="deepseek/deepseek-chat",
        tokens_in=500,
        tokens_out=120,
        cost_usd=0.0005,
    )
    assert crel.status == ConceptStatus.PROPOSED
    assert usage.sensitivity_route.value == "normal"
