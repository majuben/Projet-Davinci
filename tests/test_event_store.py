"""Tests de la base SQLite WAL, Alembic et de l'Event Store + replay (Étape 1.3)."""

import hashlib
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from brain.domain import (
    AuthorVoice,
    Box,
    BoxStatus,
    Claim,
    ClaimScope,
    ClaimType,
    Concept,
    OntologyViolationError,
    Relation,
    RelationType,
    ReviewStatus,
    Source,
    SourceType,
    TensionStatus,
    TrustTier,
)
from brain.storage import DatabaseManager, EventStore


def _sha(text_val: str) -> str:
    return hashlib.sha256(text_val.encode("utf-8")).hexdigest()


def test_sqlite_wal_mode_on_file_db(tmp_path: Path):
    db_file = tmp_path / "brain.db"
    db = DatabaseManager(db_file)
    db.init_schema()

    assert db.get_journal_mode() == "wal"
    db.dispose()


def test_alembic_upgrade_head_creates_schema(tmp_path: Path):
    db_file = tmp_path / "migrated.db"
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")
    command.upgrade(alembic_cfg, "head")

    db = DatabaseManager(db_file)
    store = EventStore(db)
    box = Box(slug="study-finance", display_name="Finance", status=BoxStatus.ACTIVE)
    store.create_box(box, actor_id="user")

    snap = store.snapshot_state()
    assert len(snap["boxes"]) == 1
    assert snap["boxes"][0]["slug"] == "study-finance"
    db.dispose()


def test_full_event_lifecycle_and_replay_identical_state(tmp_path: Path):
    db = DatabaseManager(tmp_path / "event_test.db")
    db.init_schema()
    store = EventStore(db)

    # 1. Création et activation d'une Box
    box = Box(slug="work-1glink", display_name="1GLink", status=BoxStatus.PROPOSED)
    store.create_box(box, actor_id="sleep_worker")
    store.transition_box(box.box_id, BoxStatus.ACTIVE, actor_id="user")

    # 2. Ingestion d'une source utilisateur + claim user_verbatim
    user_src = Source(
        file_path="2026/11/user_note.md",
        sha256_hash=_sha("SQLite WAL suffit pour le local."),
        source_type=SourceType.USER_NOTE,
        author_voice=AuthorVoice.USER,
        box_id=box.box_id,
        trust_tier=TrustTier.USER_VERBATIM,
    )
    store.ingest_source(user_src, actor_id="user")

    c_user = Claim(
        claim_text="SQLite en mode WAL suffit pour le socle local.",
        claim_type=ClaimType.DECISION,
        voice=AuthorVoice.USER,
        author_id="user",
        source_id=user_src.source_id,
        evidence_quote="SQLite WAL suffit pour le local.",
        evidence_char_start=0,
        evidence_char_end=31,
        box_id=box.box_id,
        review_status=ReviewStatus.USER_VERBATIM,
    )
    store.propose_claim(c_user, actor_id="user")

    # 3. Ingestion d'une source augmentée + claim unvalidated + contradiction (tension auto)
    aug_src = Source(
        file_path="2026/11/article.md",
        sha256_hash=_sha("Il faut déployer Neo4j dès le début."),
        source_type=SourceType.WEB_CLIP,
        author_voice=AuthorVoice.AUGMENTED,
        box_id=box.box_id,
        trust_tier=TrustTier.UNVERIFIED_WEB,
    )
    store.ingest_source(aug_src, actor_id="sleep_worker")

    c_aug = Claim(
        claim_text="Il faut déployer Neo4j dès le début.",
        claim_type=ClaimType.POSITION,
        voice=AuthorVoice.AUGMENTED,
        author_id="agent:arch",
        source_id=aug_src.source_id,
        evidence_quote="Il faut déployer Neo4j dès le début.",
        evidence_char_start=0,
        evidence_char_end=37,
        box_id=box.box_id,
        review_status=ReviewStatus.UNVALIDATED,
    )
    store.propose_claim(c_aug, actor_id="sleep_worker")

    rel = Relation(
        from_claim_id=c_aug.claim_id,
        to_claim_id=c_user.claim_id,
        relation_type=RelationType.CONTRADICTS,
        rationale="Neo4j contredit la décision SQLite WAL.",
        is_tension=False,  # L'EventStore doit forcer is_tension=True / OPEN face à un claim user
    )
    store.create_relation(rel, actor_id="sleep_worker")

    # 4. Actions humaines : résolution tension, rejet du claim augmenté, promotion globale + concepts
    store.resolve_tension(
        rel.relation_id,
        TensionStatus.RESOLVED_KEEP_USER,
        actor_id="user",
        rationale="On reste sur SQLite + NetworkX.",
    )
    store.reject_claim(c_aug.claim_id, actor_id="user", rationale="Trop lourd en RAM.")
    store.promote_claim_global(c_user.claim_id, actor_id="user")

    c1 = Concept(canonical_name="SQLite WAL")
    c2 = Concept(canonical_name="Write-Ahead Logging", aliases=["WAL"])
    store.propose_concept(c1, actor_id="sleep_worker", claim_ids=[c_user.claim_id])
    store.propose_concept(c2, actor_id="sleep_worker", claim_ids=[c_user.claim_id])
    store.validate_concept(c1.concept_id, actor_id="user")
    store.merge_concepts(c2.concept_id, c1.concept_id, actor_id="user")

    before = store.snapshot_state()
    assert before["claims"][0]["claim_id"] or True
    assert any(
        c["claim_id"] == c_user.claim_id and c["scope"] == ClaimScope.GLOBAL_TRANSVERSAL.value
        for c in before["claims"]
    )
    assert before["relations"][0]["is_tension"] == 1
    assert before["relations"][0]["tension_status"] == TensionStatus.RESOLVED_KEEP_USER.value
    assert len(before["concepts"]) == 1
    assert "Write-Ahead Logging" in before["concepts"][0]["aliases_json"]

    # 5. Replay complet depuis zéro -> l'état SQLite doit être rigoureusement identique
    replayed_count = store.rebuild_projections()
    assert replayed_count == len(store.list_events())
    after_replay = store.snapshot_state()
    assert after_replay == before

    # 6. Export JSONL -> Import dans une nouvelle base vierge -> état identique
    backup_path = tmp_path / "events.jsonl"
    exported = store.export_events_jsonl(backup_path)
    assert exported == replayed_count

    db2 = DatabaseManager(tmp_path / "restored.db")
    db2.init_schema()
    store2 = EventStore(db2)
    imported = store2.import_events_jsonl(backup_path, rebuild=True)
    assert imported == exported
    assert store2.snapshot_state() == before

    db.dispose()
    db2.dispose()


def test_agent_cannot_perform_human_only_actions():
    db = DatabaseManager(":memory:")
    db.init_schema()
    store = EventStore(db)

    with pytest.raises(OntologyViolationError):
        store.validate_claim("c1", actor_id="agent:finance")

    with pytest.raises(OntologyViolationError):
        store.reject_claim("c1", actor_id="mcp:claude_code")

    with pytest.raises(OntologyViolationError):
        store.resolve_tension("r1", TensionStatus.RESOLVED_KEEP_USER, actor_id="sleep_worker")

    with pytest.raises(OntologyViolationError):
        store.promote_claim_global("c1", actor_id="sleep_worker")

    db.dispose()
