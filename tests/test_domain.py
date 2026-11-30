"""Tests unitaires du domaine et des garde-fous épistémiques (Étape 1.2)."""

import hashlib
import uuid
from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from brain.domain import (
    AuthorVoice,
    Box,
    BoxStatus,
    Claim,
    ClaimScope,
    ClaimType,
    Concept,
    ConceptStatus,
    EventType,
    LearningState,
    LLMUsage,
    MasteryLevel,
    MemoryEvent,
    OntologyViolationError,
    Relation,
    RelationType,
    ReviewStatus,
    Source,
    SourceType,
    TensionStatus,
    TrustTier,
    generate_uuidv7,
)
from brain.domain.ontology import (
    assert_human_actor,
    validate_actor_claim_proposal,
    validate_box_transition,
    validate_review_transition,
    validate_tension_transition,
)

SAMPLE_SHA = hashlib.sha256(b"contenu L0").hexdigest()


def test_uuidv7_is_valid_and_ordered():
    id1 = generate_uuidv7()
    id2 = generate_uuidv7()

    parsed = uuid.UUID(id1)
    assert parsed.version == 7
    assert uuid.UUID(id2).version == 7
    assert id1 != id2


def test_source_requires_valid_sha256():
    src = Source(
        file_path="2026/11/note.md",
        sha256_hash=SAMPLE_SHA.upper(),
        source_type=SourceType.USER_NOTE,
        author_voice=AuthorVoice.USER,
        trust_tier=TrustTier.USER_VERBATIM,
    )
    assert src.sha256_hash == SAMPLE_SHA

    with pytest.raises(ValidationError):
        Source(
            file_path="2026/11/note.md",
            sha256_hash="invalid-hash",
            source_type=SourceType.USER_NOTE,
            author_voice=AuthorVoice.USER,
            trust_tier=TrustTier.USER_VERBATIM,
        )


def test_claim_enforces_voice_status_separation_and_quote_bounds():
    user_claim = Claim(
        claim_text="Je préfère SQLite en mode WAL pour la partie locale.",
        claim_type=ClaimType.PREFERENCE,
        voice=AuthorVoice.USER,
        author_id="user",
        source_id="src-1",
        evidence_quote="SQLite en mode WAL",
        evidence_char_start=11,
        evidence_char_end=29,
        review_status=ReviewStatus.USER_VERBATIM,
    )
    assert user_claim.scope == ClaimScope.BOX_LOCAL

    # Un claim 'augmented' ne peut jamais être 'user_verbatim'
    with pytest.raises(ValidationError, match="user_verbatim"):
        Claim(
            claim_text="Postgres est requis",
            claim_type=ClaimType.FACT,
            voice=AuthorVoice.AUGMENTED,
            author_id="agent:arch",
            source_id="src-2",
            evidence_quote="Postgres est requis",
            evidence_char_start=0,
            evidence_char_end=19,
            review_status=ReviewStatus.USER_VERBATIM,
        )

    # Un claim 'user' ne peut pas être 'unvalidated'
    with pytest.raises(ValidationError, match="user_verbatim"):
        Claim(
            claim_text="Ma note",
            claim_type=ClaimType.POSITION,
            voice=AuthorVoice.USER,
            author_id="user",
            source_id="src-1",
            evidence_quote="Ma note",
            evidence_char_start=0,
            evidence_char_end=7,
            review_status=ReviewStatus.UNVALIDATED,
        )

    # Bornes de citation invalides
    with pytest.raises(ValidationError):
        Claim(
            claim_text="Ma note",
            claim_type=ClaimType.POSITION,
            voice=AuthorVoice.USER,
            author_id="user",
            source_id="src-1",
            evidence_quote="Ma note",
            evidence_char_start=10,
            evidence_char_end=10,
            review_status=ReviewStatus.USER_VERBATIM,
        )


def test_claim_temporal_bounds():
    now = datetime.now().astimezone()
    assert now.tzinfo is not None
    with pytest.raises(ValidationError):
        Claim(
            claim_text="Décision passée",
            claim_type=ClaimType.DECISION,
            voice=AuthorVoice.USER,
            author_id="user",
            source_id="src-1",
            evidence_quote="Décision passée",
            evidence_char_start=0,
            evidence_char_end=15,
            review_status=ReviewStatus.USER_VERBATIM,
            valid_from=now,
            valid_to=now - timedelta(days=1),
        )


def test_actor_guards_prevent_agent_usurpation_or_validation():
    validate_actor_claim_proposal("user", AuthorVoice.USER, ReviewStatus.USER_VERBATIM)
    validate_actor_claim_proposal("agent:finance", AuthorVoice.AUGMENTED, ReviewStatus.UNVALIDATED)

    with pytest.raises(OntologyViolationError):
        validate_actor_claim_proposal("mcp:claude_code", AuthorVoice.USER, ReviewStatus.USER_VERBATIM)

    with pytest.raises(OntologyViolationError):
        validate_actor_claim_proposal("sleep_worker", AuthorVoice.AUGMENTED, ReviewStatus.VALIDATED)

    assert_human_actor("user", "CLAIM_VALIDATED")
    with pytest.raises(OntologyViolationError):
        assert_human_actor("agent:finance", "CLAIM_VALIDATED")


def test_relation_and_tension_rules():
    rel = Relation(
        from_claim_id="c1",
        to_claim_id="c2",
        relation_type=RelationType.CONTRADICTS,
        rationale="Contradiction avec la décision utilisateur.",
        is_tension=True,
        tension_status=TensionStatus.OPEN,
    )
    assert rel.is_tension is True

    with pytest.raises(ValidationError):
        Relation(
            from_claim_id="c1",
            to_claim_id="c1",
            relation_type=RelationType.SUPPORTS,
            rationale="Boucle interdite",
        )

    with pytest.raises(ValidationError):
        Relation(
            from_claim_id="c1",
            to_claim_id="c2",
            relation_type=RelationType.CONTRADICTS,
            rationale="Statut manquant",
            is_tension=True,
        )


def test_status_transitions():
    validate_review_transition(ReviewStatus.UNVALIDATED, ReviewStatus.VALIDATED)
    validate_review_transition(ReviewStatus.UNVALIDATED, ReviewStatus.EXPIRED_UNREVIEWED)
    validate_review_transition(ReviewStatus.EXPIRED_UNREVIEWED, ReviewStatus.VALIDATED)

    with pytest.raises(OntologyViolationError):
        validate_review_transition(ReviewStatus.REJECTED, ReviewStatus.VALIDATED)

    validate_box_transition(BoxStatus.PROPOSED, BoxStatus.ACTIVE)
    validate_box_transition(BoxStatus.ACTIVE, BoxStatus.ARCHIVED)
    with pytest.raises(OntologyViolationError):
        validate_box_transition(BoxStatus.DELETED, BoxStatus.ACTIVE)

    validate_tension_transition(TensionStatus.OPEN, TensionStatus.RESOLVED_KEEP_USER)
    with pytest.raises(OntologyViolationError):
        validate_tension_transition(
            TensionStatus.RESOLVED_KEEP_USER,
            TensionStatus.RESOLVED_ADOPT_NEW,
        )


def test_box_concept_learning_usage_and_event_models():
    box = Box(slug="work-1glink", display_name="1GLink", status=BoxStatus.ACTIVE)
    assert box.slug == "work-1glink"

    with pytest.raises(ValidationError):
        Box(slug="Work_1GLink!", display_name="Invalid")

    concept = Concept(canonical_name="Event Sourcing", aliases=["ES"], status=ConceptStatus.PROPOSED)
    state = LearningState(concept_id=concept.concept_id, mastery_level=MasteryLevel.UNDERSTOOD)
    usage = LLMUsage(
        pipeline_name="sleep_extract",
        model_id="deepseek/deepseek-chat",
        tokens_in=1000,
        tokens_out=250,
        cost_usd=0.0012,
    )
    event = MemoryEvent(
        event_type=EventType.BOX_CREATED,
        actor_id="user",
        payload={"box_id": box.box_id, "slug": box.slug},
    )

    assert state.ease_factor == 2.5
    assert usage.tokens_cached == 0
    assert event.event_type == EventType.BOX_CREATED
