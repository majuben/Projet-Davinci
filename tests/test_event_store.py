"""Tests de l'Event Store v1.2.1 : BEGIN IMMEDIATE, rejeu intégral JSONL, acteurs & télémétrie."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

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
    DependencyType,
    DomainSensitivity,
    EventType,
    ExtractionPolicy,
    OntologyViolationError,
    RejectionKind,
    Relation,
    RelationType,
    ReviewState,
    SegmentOriginKind,
    SegmentSpeaker,
    Source,
    SourceDependency,
    SourceSegment,
    SourceType,
    TensionStatus,
    TrustTier,
    UserStance,
    derive_segment_voice,
)
from brain.storage import DatabaseManager, EventStore


def _sha(text_val: str) -> str:
    return hashlib.sha256(text_val.encode("utf-8")).hexdigest()


def _make_test_clock(start: datetime):
    state = {"t": start}

    def _clock() -> datetime:
        current = state["t"]
        state["t"] = current + timedelta(seconds=1)
        return current

    return _clock


def test_full_event_lifecycle_and_blank_db_jsonl_replay(tmp_path: Path):
    clock = _make_test_clock(datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC))
    db = DatabaseManager(tmp_path / "event_v121.db")
    db.init_schema()
    store = EventStore(db, clock=clock)

    # 1. Enregistrement des acteurs (devient rejouable depuis JSONL)
    human = Actor(
        actor_id="user:cli",
        actor_kind=ActorKind.HUMAN_CHANNEL,
        may_write_user_voice=True,
        may_resolve=True,
    )
    worker = Actor(actor_id="sleep_worker", actor_kind=ActorKind.SYSTEM)
    mcp = Actor(actor_id="mcp:claude_code", actor_kind=ActorKind.MCP_CLIENT)
    store.register_actor(human)
    store.register_actor(worker, by_actor_id="user:cli")
    store.register_actor(mcp, by_actor_id="user:cli")

    # 2. Création et activation d'une Box
    box = Box(slug="work-1glink", display_name="1GLink", status=BoxStatus.PROPOSED)
    store.create_box(box, actor_id="sleep_worker")
    store.transition_box(box.box_id, BoxStatus.ACTIVE, actor_id="user:cli")

    # 3. Source utilisateur + segment + claim self_authored
    src_user = Source(
        file_path="2026/12/user_note.md",
        sha256_hash=_sha("note user"),
        source_type=SourceType.USER_NOTE,
        source_origin="user",
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        box_id=box.box_id,
        trust_tier=TrustTier.USER_VERBATIM,
        extraction_policy=ExtractionPolicy.OWN_SEGMENTS,
    )
    seg_user = SourceSegment(
        source_id=src_user.source_id,
        seg_index=0,
        char_start=80,
        char_end=111,
        speaker=SegmentSpeaker.USER,
        origin_kind=SegmentOriginKind.OWN,
        voice=derive_segment_voice(SegmentOriginKind.OWN, True),
    )
    store.ingest_source(src_user, [seg_user], actor_id="user:cli")

    c_user = Claim(
        claim_text="SQLite WAL suffit pour le socle local.",
        claim_type=ClaimType.DECISION,
        user_stance=UserStance.DECISION,
        voice=AuthorVoice.USER,
        proposed_by="user:cli",
        author_ref="user",
        box_id=box.box_id,
        review_state=ReviewState.SELF_AUTHORED,
    )
    ev_user = ClaimEvidence(
        claim_id=c_user.claim_id,
        source_id=src_user.source_id,
        segment_id=seg_user.segment_id,
        quote="SQLite WAL suffit pour le socle",
        char_start=80,
        char_end=111,
        source_origin="user",
    )
    store.propose_claim(c_user, ev_user, actor_id="user:cli")

    # 4. Source externe + dépendance B+ + claim augmented unreviewed + contradiction
    src_ext = Source(
        file_path="2026/12/article.md",
        sha256_hash=_sha("article"),
        source_type=SourceType.WEB_CLIP,
        source_origin="url:https://example.org/neo4j",
        capture_channel=CaptureChannel.FETCH_SOURCE,
        actor_id="sleep_worker",
        box_id=box.box_id,
        sensitivity_level=DomainSensitivity.NORMAL,
        trust_tier=TrustTier.UNVERIFIED_WEB,
        extraction_policy=ExtractionPolicy.ALL_SEGMENTS,
    )
    seg_ext = SourceSegment(
        source_id=src_ext.source_id,
        seg_index=0,
        char_start=90,
        char_end=127,
        speaker=SegmentSpeaker.EXTERNAL_AUTHOR,
        origin_kind=SegmentOriginKind.EXTERNAL_TEXT,
        voice=AuthorVoice.AUGMENTED,
    )
    store.ingest_source(src_ext, [seg_ext], actor_id="sleep_worker")
    store.record_source_dependency(
        SourceDependency(
            from_source_id=src_ext.source_id,
            to_source_id=src_user.source_id,
            dependency_type=DependencyType.CONTESTS,
            p_dep=0.9,
            signals={"shared_terms": 2},
        ),
        actor_id="sleep_worker",
    )

    c_aug = Claim(
        claim_text="Il faut déployer Neo4j dès le début.",
        claim_type=ClaimType.POSITION,
        voice=AuthorVoice.AUGMENTED,
        proposed_by="sleep_worker",
        author_ref=f"source:{src_ext.source_id}",
        box_id=box.box_id,
        review_state=ReviewState.UNREVIEWED,
        derived_by_model="deepseek-chat",
        derived_by_prompt="extract_v1",
        derived_by_version="1.0",
    )
    ev_aug = ClaimEvidence(
        claim_id=c_aug.claim_id,
        source_id=src_ext.source_id,
        segment_id=seg_ext.segment_id,
        quote="Il faut déployer Neo4j dès le début.",
        char_start=90,
        char_end=127,
        source_origin=src_ext.source_origin,
    )
    store.propose_claim(c_aug, ev_aug, actor_id="sleep_worker")

    # Télémétrie hors Event Store -> escalade unique au seuil 2
    assert store.record_exposure([c_aug.claim_id], escalation_threshold=2) == []
    escalations = store.record_exposure([c_aug.claim_id], escalation_threshold=2)
    assert len(escalations) == 1
    assert escalations[0].event_type == EventType.DIGEST_ESCALATED
    assert store.record_exposure([c_aug.claim_id], escalation_threshold=2) == []
    assert all(ev.event_type.value != "CLAIM_EXPOSED" for ev in store.list_events())

    # Contradiction sur position user active (valid_to IS NULL) -> tension ouverte forcée
    rel = Relation(
        from_claim_id=c_aug.claim_id,
        to_claim_id=c_user.claim_id,
        relation_type=RelationType.CONTRADICTS,
        rationale="Neo4j contredit SQLite WAL.",
        detected_by="sleep_worker",
    )
    store.create_relation(rel, actor_id="sleep_worker")

    # Résolution, rejet No-Go puis réouverture AGM, citation, concepts
    store.defer_tension(
        rel.relation_id,
        datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC),
        actor_id="user:cli",
        rationale="À revoir dans 7 jours.",
    )
    store.resolve_tension(
        rel.relation_id,
        TensionStatus.RESOLVED_KEEP_USER,
        actor_id="user:cli",
        rationale="SQLite + NetworkX validé.",
    )
    store.reject_claim(
        c_aug.claim_id,
        RejectionKind.REFUTED,
        actor_id="user:cli",
        rationale="Trop lourd en RAM.",
    )
    store.reopen_claim(c_aug.claim_id, actor_id="user:cli", rationale="Nouvel argument.")
    store.validate_claim(c_aug.claim_id, actor_id="user:cli")
    store.promote_claim_global(c_user.claim_id, actor_id="user:cli")
    store.cite_claim(c_user.claim_id, actor_id="mcp:claude_code", assembly_id="asm-1")

    cpt1 = Concept(canonical_name="Event Sourcing")
    cpt2 = Concept(canonical_name="ES", aliases=["CQRS-ES"])
    store.propose_concept(cpt1, actor_id="sleep_worker", claim_ids=[c_user.claim_id])
    store.propose_concept(cpt2, actor_id="sleep_worker", claim_ids=[c_user.claim_id])
    store.validate_concept(cpt1.concept_id, actor_id="user:cli")
    store.merge_concepts(cpt2.concept_id, cpt1.concept_id, actor_id="user:cli")

    cpt3 = Concept(canonical_name="SQLite WAL")
    store.propose_concept(cpt3, actor_id="sleep_worker")
    store.propose_concept_relation(
        ConceptRelation(
            from_concept_id=cpt3.concept_id,
            to_concept_id=cpt1.concept_id,
            relation_type="related_to",
        ),
        actor_id="sleep_worker",
    )
    store.validate_concept_relation(
        cpt3.concept_id, cpt1.concept_id, "related_to", actor_id="user:cli"
    )
    store.revoke_actor_key("mcp:claude_code", actor_id="user:cli")

    before = store.snapshot_state()
    assert len(before["actors"]) == 3
    assert len(before["source_dependencies"]) == 1
    assert before["claim_usage"][0]["cited_count"] == 1
    assert len(before["digest_items"]) == 1
    assert any(
        c["claim_id"] == c_user.claim_id and c["scope"] == ClaimScope.GLOBAL_TRANSVERSAL.value
        for c in before["claims"]
    )

    # Export JSONL incluant `seq` et `schema_version` -> Rejeu intégral sur base VIERGE
    jsonl_path = tmp_path / "events_v121.jsonl"
    exported = store.export_events_jsonl(jsonl_path)
    first_line = json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[0])
    assert first_line["seq"] == 1
    assert first_line["schema_version"] == 1

    db_blank = DatabaseManager(tmp_path / "blank_replayed.db")
    db_blank.init_schema()
    store_blank = EventStore(db_blank, clock=clock)
    imported = store_blank.import_events_jsonl(jsonl_path, rebuild=True)
    assert imported == exported
    assert store_blank.snapshot_state() == before

    db.dispose()
    db_blank.dispose()


def test_mcp_and_agent_actors_blocked_from_validation_and_revoked_blocked(tmp_path: Path):
    db = DatabaseManager(tmp_path / "guards.db")
    db.init_schema()
    store = EventStore(db)

    store.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )
    store.register_actor(
        Actor(actor_id="mcp:claude_code", actor_kind=ActorKind.MCP_CLIENT),
        by_actor_id="user:cli",
    )

    with pytest.raises(OntologyViolationError):
        store.validate_claim("c1", actor_id="mcp:claude_code")

    with pytest.raises(OntologyViolationError):
        store.reject_claim("c1", RejectionKind.GARBAGE, actor_id="mcp:claude_code")

    with pytest.raises(OntologyViolationError):
        store.resolve_tension("r1", TensionStatus.RESOLVED_KEEP_USER, actor_id="mcp:claude_code")

    with pytest.raises(OntologyViolationError):
        store.promote_claim_global("c1", actor_id="mcp:claude_code")

    store.revoke_actor_key("mcp:claude_code", actor_id="user:cli")
    with pytest.raises(OntologyViolationError, match="révoquée"):
        store.cite_claim("c1", actor_id="mcp:claude_code")

    db.dispose()
