"""Schéma SQLite v1.2.1 (23 tables, WAL, contraintes CHECK, BEGIN IMMEDIATE & silos sensibles)."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec
from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    """Base déclarative SQLAlchemy 2.0."""


# ----------------------------------------------------------------------
# 1. Acteurs & Journal canonique (§5.1)
# ----------------------------------------------------------------------


class ActorRow(Base):
    __tablename__ = "actors"

    actor_id: Mapped[str] = mapped_column(Text, primary_key=True)
    actor_kind: Mapped[str] = mapped_column(Text, nullable=False)
    may_write_user_voice: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    may_resolve: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    api_key_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    revoked_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class MemoryEventRow(Base):
    __tablename__ = "memory_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, ForeignKey("actors.actor_id"), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_memory_events_type_created", "event_type", "created_at"),
        Index("idx_memory_events_actor", "actor_id"),
        {"sqlite_autoincrement": True},
    )


# ----------------------------------------------------------------------
# 2. Boxes dynamiques & Liaisons (§5.4)
# ----------------------------------------------------------------------


class BoxRow(Base):
    __tablename__ = "boxes"

    box_id: Mapped[str] = mapped_column(Text, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    is_sensitive: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    db_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    volatility_tier: Mapped[str] = mapped_column(Text, nullable=False, default="slow_moving")
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class BoxBindingRow(Base):
    __tablename__ = "box_bindings"

    binding_id: Mapped[str] = mapped_column(Text, primary_key=True)
    box_id: Mapped[str] = mapped_column(Text, ForeignKey("boxes.box_id"), nullable=False)
    binding_type: Mapped[str] = mapped_column(Text, nullable=False)
    binding_value: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint("binding_type", "binding_value", name="uq_box_bindings_type_value"),
    )


# ----------------------------------------------------------------------
# 3. Sources, Segments, Dépendances & Embeddings (§5.2)
# ----------------------------------------------------------------------


class SourceRow(Base):
    __tablename__ = "sources"

    source_id: Mapped[str] = mapped_column(Text, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    attachment_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    sha256_hash: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_origin: Mapped[str] = mapped_column(Text, nullable=False)
    capture_channel: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, ForeignKey("actors.actor_id"), nullable=False)
    box_id: Mapped[str | None] = mapped_column(Text, ForeignKey("boxes.box_id"), nullable=True)
    sensitivity_level: Mapped[str] = mapped_column(Text, nullable=False, default="normal")
    trust_tier: Mapped[str] = mapped_column(Text, nullable=False)
    extraction_policy: Mapped[str] = mapped_column(Text, nullable=False, default="own_segments")
    captured_at: Mapped[str] = mapped_column(Text, nullable=False)


class SourceSegmentRow(Base):
    __tablename__ = "source_segments"

    segment_id: Mapped[str] = mapped_column(Text, primary_key=True)
    source_id: Mapped[str] = mapped_column(Text, ForeignKey("sources.source_id"), nullable=False)
    seg_index: Mapped[int] = mapped_column(Integer, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    speaker: Mapped[str] = mapped_column(Text, nullable=False)
    origin_kind: Mapped[str] = mapped_column(Text, nullable=False)
    voice: Mapped[str] = mapped_column(Text, nullable=False)
    parser_version: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint("source_id", "seg_index", name="uq_source_segments_source_idx"),
    )


class SourceDependencyRow(Base):
    __tablename__ = "source_dependencies"

    dep_id: Mapped[str] = mapped_column(Text, primary_key=True)
    from_source_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sources.source_id"), nullable=False
    )
    to_source_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sources.source_id"), nullable=False
    )
    dependency_type: Mapped[str] = mapped_column(Text, nullable=False)
    p_dep: Mapped[float] = mapped_column(Float, nullable=False)
    signals_json: Mapped[str] = mapped_column(Text, nullable=False)
    detector_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class EmbeddingModelRow(Base):
    __tablename__ = "embedding_models"

    embedding_model_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    dim: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class SourceChunkRow(Base):
    __tablename__ = "source_chunks"

    chunk_id: Mapped[str] = mapped_column(Text, primary_key=True)
    source_id: Mapped[str] = mapped_column(Text, ForeignKey("sources.source_id"), nullable=False)
    segment_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("source_segments.segment_id"), nullable=True
    )
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_model_id: Mapped[str] = mapped_column(
        Text, ForeignKey("embedding_models.embedding_model_id"), nullable=False
    )


# ----------------------------------------------------------------------
# 4. Claims, Embeddings, Preuves & Usage (§5.2 & §5.3)
# ----------------------------------------------------------------------


class ClaimRow(Base):
    __tablename__ = "claims"

    claim_id: Mapped[str] = mapped_column(Text, primary_key=True)
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    claim_type: Mapped[str] = mapped_column(Text, nullable=False)
    user_stance: Mapped[str | None] = mapped_column(Text, nullable=True)
    epistemic_mode: Mapped[str] = mapped_column(Text, nullable=False, default="asserted")
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    qualifier: Mapped[str | None] = mapped_column(Text, nullable=True)
    voice: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_by: Mapped[str] = mapped_column(Text, ForeignKey("actors.actor_id"), nullable=False)
    author_ref: Mapped[str] = mapped_column(Text, nullable=False)
    box_id: Mapped[str | None] = mapped_column(Text, ForeignKey("boxes.box_id"), nullable=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False, default="box_local")
    domain_sensitivity: Mapped[str] = mapped_column(Text, nullable=False, default="normal")
    volatility_override: Mapped[str | None] = mapped_column(Text, nullable=True)

    review_state: Mapped[str] = mapped_column(Text, nullable=False)
    rejection_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    refutation_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    epistemic_class: Mapped[str] = mapped_column(Text, nullable=False, default="standard")
    needs_recheck: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expired_unreviewed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    derived_by_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    derived_by_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    derived_by_version: Mapped[str | None] = mapped_column(Text, nullable=True)

    valid_from: Mapped[str | None] = mapped_column(Text, nullable=True)
    valid_to: Mapped[str | None] = mapped_column(Text, nullable=True)
    learned_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "rejection_kind IS NULL OR review_state = 'rejected'",
            name="ck_claims_rejection_requires_rejected",
        ),
        CheckConstraint(
            "rejection_kind <> 'refuted' OR refutation_rationale IS NOT NULL",
            name="ck_claims_refuted_requires_rationale",
        ),
        CheckConstraint(
            "epistemic_mode <> 'reported' OR attribution IS NOT NULL",
            name="ck_claims_reported_requires_attribution",
        ),
        Index("idx_claims_box_scope", "box_id", "scope"),
        Index("idx_claims_review_state", "review_state"),
        Index("idx_claims_voice", "voice"),
    )


class ClaimEmbeddingRow(Base):
    """23e table (§5.2) : suivi versionné des embeddings de claims."""

    __tablename__ = "claim_embeddings"

    claim_id: Mapped[str] = mapped_column(
        Text, ForeignKey("claims.claim_id"), primary_key=True
    )
    embedding_model_id: Mapped[str] = mapped_column(
        Text, ForeignKey("embedding_models.embedding_model_id"), nullable=False
    )
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimEvidenceRow(Base):
    __tablename__ = "claim_evidence"

    evidence_id: Mapped[str] = mapped_column(Text, primary_key=True)
    claim_id: Mapped[str] = mapped_column(Text, ForeignKey("claims.claim_id"), nullable=False)
    source_id: Mapped[str] = mapped_column(Text, ForeignKey("sources.source_id"), nullable=False)
    segment_id: Mapped[str] = mapped_column(
        Text, ForeignKey("source_segments.segment_id"), nullable=False
    )
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    is_primary: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_origin: Mapped[str] = mapped_column(Text, nullable=False)
    nli_verdict: Mapped[str | None] = mapped_column(Text, nullable=True)
    nli_model_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_claim_evidence_claim", "claim_id"),
        Index("idx_claim_evidence_source", "source_id"),
    )


class ClaimUsageRow(Base):
    __tablename__ = "claim_usage"

    claim_id: Mapped[str] = mapped_column(
        Text, ForeignKey("claims.claim_id"), primary_key=True
    )
    cited_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_cited_at: Mapped[str | None] = mapped_column(Text, nullable=True)


# ----------------------------------------------------------------------
# 5. Graphe épistémique, Concepts, Apprentissage & Digest (§5.4)
# ----------------------------------------------------------------------


class RelationRow(Base):
    __tablename__ = "relations"

    relation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    from_claim_id: Mapped[str] = mapped_column(Text, ForeignKey("claims.claim_id"), nullable=False)
    to_claim_id: Mapped[str] = mapped_column(Text, ForeignKey("claims.claim_id"), nullable=False)
    relation_type: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    detected_by: Mapped[str] = mapped_column(Text, ForeignKey("actors.actor_id"), nullable=False)
    is_tension: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tension_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    tension_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    snoozed_until: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_relations_from", "from_claim_id"),
        Index("idx_relations_to", "to_claim_id"),
        Index("idx_relations_tension", "is_tension", "tension_status"),
    )


class ConceptRow(Base):
    __tablename__ = "concepts"

    concept_id: Mapped[str] = mapped_column(Text, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    aliases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    external_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimConceptRow(Base):
    __tablename__ = "claim_concepts"

    claim_id: Mapped[str] = mapped_column(
        Text, ForeignKey("claims.claim_id"), primary_key=True
    )
    concept_id: Mapped[str] = mapped_column(
        Text, ForeignKey("concepts.concept_id"), primary_key=True
    )


class ConceptRelationRow(Base):
    __tablename__ = "concept_relations"

    from_concept_id: Mapped[str] = mapped_column(
        Text, ForeignKey("concepts.concept_id"), primary_key=True
    )
    to_concept_id: Mapped[str] = mapped_column(
        Text, ForeignKey("concepts.concept_id"), primary_key=True
    )
    relation_type: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)


class LearningStateRow(Base):
    __tablename__ = "learning_state"

    concept_id: Mapped[str] = mapped_column(
        Text, ForeignKey("concepts.concept_id"), primary_key=True
    )
    mastery_level: Mapped[str] = mapped_column(Text, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_review_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    fsrs_state: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class DigestItemRow(Base):
    __tablename__ = "digest_items"

    item_id: Mapped[str] = mapped_column(Text, primary_key=True)
    item_type: Mapped[str] = mapped_column(Text, nullable=False)
    ref_id: Mapped[str] = mapped_column(Text, nullable=False)
    priority_tier: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_inputs_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    decided_at: Mapped[str | None] = mapped_column(Text, nullable=True)


# ----------------------------------------------------------------------
# 6. Tables opérationnelles (Hors rejeu & Hors Git, §5.4)
# ----------------------------------------------------------------------


class ExposureTelemetryRow(Base):
    __tablename__ = "exposure_telemetry"

    claim_id: Mapped[str] = mapped_column(
        Text, ForeignKey("claims.claim_id"), primary_key=True
    )
    exposed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    exposed_since_last_decision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_exposed_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalated_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class SessionBufferRow(Base):
    __tablename__ = "session_buffer"

    buffer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, ForeignKey("actors.actor_id"), nullable=False)
    box_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    captured_at: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)


class SourcePipelineRow(Base):
    __tablename__ = "source_pipeline"

    source_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sources.source_id"), primary_key=True
    )
    stage: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class LLMUsageRow(Base):
    __tablename__ = "llm_usage"

    usage_id: Mapped[str] = mapped_column(Text, primary_key=True)
    pipeline_name: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    sensitivity_route: Mapped[str] = mapped_column(Text, nullable=False, default="normal")
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False)
    tokens_cached: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


# ----------------------------------------------------------------------
# Moteur SQLite, BEGIN IMMEDIATE & Silos de boxes sensibles (§5, §8)
# ----------------------------------------------------------------------


def _configure_sqlite_pragmas(engine: Engine, *, enable_wal: bool) -> None:
    """Active `foreign_keys=ON`, `busy_timeout=5000`, `sqlite-vec` et WAL sur chaque connexion."""

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _connection_record) -> None:
        dbapi_connection.enable_load_extension(True)
        sqlite_vec.load(dbapi_connection)
        dbapi_connection.enable_load_extension(False)

        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        if enable_wal:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.close()


def create_db_engine(db_path: Path | str) -> Engine:
    """Crée un moteur SQLAlchemy configuré pour SQLite (WAL sur fichier, RAM pour `:memory:`)."""
    raw = str(db_path)
    if raw == ":memory:":
        engine = create_engine("sqlite:///:memory:", future=True)
        _configure_sqlite_pragmas(engine, enable_wal=False)
        return engine

    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    _configure_sqlite_pragmas(engine, enable_wal=True)
    return engine


class DatabaseManager:
    """Encapsule le moteur SQLite, `BEGIN IMMEDIATE` et la fabrique de silos sensibles."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = db_path
        self.engine = create_db_engine(db_path)
        self._session_factory = sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
            class_=Session,
        )

    @classmethod
    def for_sensitive_box(cls, sensitive_db_dir: Path, slug: str) -> "DatabaseManager":
        """Ouvre/crée un silo SQLite autonome `box_<slug>.sqlite` (Option 4A, zéro ATTACH)."""
        silo_path = sensitive_db_dir / f"box_{slug}.sqlite"
        manager = cls(silo_path)
        manager.init_schema()
        return manager

    def init_schema(self) -> None:
        """Crée les 23 tables du schéma v1.2.1 si elles n'existent pas encore."""
        Base.metadata.create_all(self.engine)

    def ensure_search_indexes(self, dim: int) -> None:
        """Crée les tables virtuelles FTS5 (`claims_fts`, `chunks_fts`) et sqlite-vec (`claims_vec`, `chunks_vec`)."""
        if dim <= 0:
            raise ValueError("La dimension d'embedding doit être strictement positive.")
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS claims_fts "
                "USING fts5(claim_id UNINDEXED, claim_text, evidence_quote, "
                "tokenize='unicode61 remove_diacritics 2');"
            )
            conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts "
                "USING fts5(chunk_id UNINDEXED, source_id UNINDEXED, chunk_text, "
                "tokenize='unicode61 remove_diacritics 2');"
            )
            conn.exec_driver_sql(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS claims_vec "
                f"USING vec0(claim_id TEXT PRIMARY KEY, embedding float[{dim}] distance_metric=cosine);"
            )
            conn.exec_driver_sql(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec "
                f"USING vec0(chunk_id TEXT PRIMARY KEY, embedding float[{dim}] distance_metric=cosine);"
            )

    @contextmanager
    def session(self, *, immediate: bool = False) -> Iterator[Session]:
        """Fournit une session transactionnelle (avec `BEGIN IMMEDIATE` si écriture event store)."""
        if not immediate:
            sess = self._session_factory()
            try:
                yield sess
                sess.commit()
            except Exception:
                sess.rollback()
                raise
            finally:
                sess.close()
            return

        # Mode BEGIN IMMEDIATE (§5 & §10.1) sans conflit avec l'autobegin implicite de pysqlite
        with self.engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            sess = Session(bind=conn, expire_on_commit=False)
            try:
                yield sess
                sess.flush()
                conn.exec_driver_sql("COMMIT")
            except Exception:
                try:
                    sess.rollback()
                finally:
                    if conn.in_transaction():
                        conn.exec_driver_sql("ROLLBACK")
                raise
            finally:
                sess.close()

    def get_journal_mode(self) -> str:
        """Retourne le mode de journalisation SQLite actif (`wal` ou `memory`)."""
        with self.engine.connect() as conn:
            result = conn.execute(text("PRAGMA journal_mode;")).scalar_one()
            return str(result).lower()

    def dispose(self) -> None:
        """Ferme proprement le pool de connexions SQLAlchemy."""
        self.engine.dispose()
