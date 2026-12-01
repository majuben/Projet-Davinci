"""Tests du schéma SQLite v1.2, Alembic 0001 et contraintes CHECK (Étape 1.B)."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from brain.storage.database import (
    ActorRow,
    ClaimRow,
    DatabaseManager,
    MemoryEventRow,
)

EXPECTED_TABLES = {
    "actors",
    "memory_events",
    "boxes",
    "box_bindings",
    "sources",
    "source_segments",
    "source_dependencies",
    "embedding_models",
    "source_chunks",
    "claims",
    "claim_embeddings",
    "claim_evidence",
    "claim_usage",
    "relations",
    "concepts",
    "claim_concepts",
    "concept_relations",
    "learning_state",
    "digest_items",
    "exposure_telemetry",
    "session_buffer",
    "source_pipeline",
    "llm_usage",
}


def test_alembic_upgrade_head_creates_all_23_tables_and_wal(tmp_path: Path):
    db_file = tmp_path / "brain_v12.db"
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")
    command.upgrade(alembic_cfg, "head")

    db = DatabaseManager(db_file)
    assert db.get_journal_mode() == "wal"

    tables = set(inspect(db.engine).get_table_names()) - {"alembic_version"}
    assert tables == EXPECTED_TABLES

    with db.engine.connect() as conn:
        fk_enabled = conn.execute(text("PRAGMA foreign_keys;")).scalar_one()
        assert fk_enabled == 1

    db.dispose()


def test_memory_events_seq_autoincrement_and_fk_actor(tmp_path: Path):
    db = DatabaseManager(tmp_path / "seq.db")
    db.init_schema()

    # FK actor_id obligatoire
    with pytest.raises(IntegrityError), db.session() as session:
        session.add(
            MemoryEventRow(
                event_id="ev-1",
                event_type="SOURCE_INGESTED",
                actor_id="unknown:actor",
                payload_json="{}",
                created_at="2026-12-01T18:45:00.000000Z",
            )
        )

    with db.session(immediate=True) as session:
        session.add(
            ActorRow(
                actor_id="user:cli",
                actor_kind="human_channel",
                may_write_user_voice=1,
                may_resolve=1,
                created_at="2026-12-01T18:45:00.000000Z",
            )
        )
        session.flush()
        session.add(
            MemoryEventRow(
                event_id="ev-1",
                event_type="BOX_CREATED",
                actor_id="user:cli",
                payload_json="{}",
                created_at="2026-12-01T18:45:00.000000Z",
            )
        )
        session.add(
            MemoryEventRow(
                event_id="ev-2",
                event_type="BOX_ARCHIVED",
                actor_id="user:cli",
                payload_json="{}",
                created_at="2026-12-01T18:45:01.000000Z",
            )
        )

    with db.session() as session:
        seqs = [
            row.seq
            for row in session.query(MemoryEventRow).order_by(MemoryEventRow.seq.asc()).all()
        ]
        assert seqs == [1, 2]

    db.dispose()


def test_sqlite_claims_check_constraints_enforced(tmp_path: Path):
    db = DatabaseManager(tmp_path / "checks.db")
    db.init_schema()

    with db.session() as session:
        session.add(
            ActorRow(
                actor_id="sleep_worker",
                actor_kind="system",
                may_write_user_voice=0,
                may_resolve=0,
                created_at="2026-12-01T18:45:00.000000Z",
            )
        )

    # 1. rejection_kind sans review_state='rejected' -> bloqué par CHECK
    with pytest.raises(IntegrityError), db.session() as session:
        session.add(
            ClaimRow(
                claim_id="c1",
                claim_text="Test",
                claim_type="fact",
                voice="augmented",
                proposed_by="sleep_worker",
                author_ref="book:1",
                review_state="unreviewed",
                rejection_kind="garbage",
                learned_at="2026-12-01T18:45:00.000000Z",
            )
        )

    # 2. refuted sans refutation_rationale -> bloqué par CHECK
    with pytest.raises(IntegrityError), db.session() as session:
        session.add(
            ClaimRow(
                claim_id="c2",
                claim_text="Test",
                claim_type="fact",
                voice="augmented",
                proposed_by="sleep_worker",
                author_ref="book:1",
                review_state="rejected",
                rejection_kind="refuted",
                refutation_rationale=None,
                learned_at="2026-12-01T18:45:00.000000Z",
            )
        )

    # 3. epistemic_mode='reported' sans attribution -> bloqué par CHECK
    with pytest.raises(IntegrityError), db.session() as session:
        session.add(
            ClaimRow(
                claim_id="c3",
                claim_text="Test",
                claim_type="position",
                epistemic_mode="reported",
                attribution=None,
                voice="augmented",
                proposed_by="sleep_worker",
                author_ref="press:1",
                review_state="unreviewed",
                learned_at="2026-12-01T18:45:00.000000Z",
            )
        )

    db.dispose()
