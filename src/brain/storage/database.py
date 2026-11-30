"""Schéma SQLite (mode WAL), modèles ORM SQLAlchemy 2.0 et gestionnaire de session."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import (
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    create_engine,
    event,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    """Base déclarative SQLAlchemy 2.0."""


class MemoryEventRow(Base):
    """1. Journal d'événements append-only (source de vérité de l'état)."""

    __tablename__ = "memory_events"

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_memory_events_type_created", "event_type", "created_at"),
    )


class BoxRow(Base):
    """5a. Boxes dynamiques."""

    __tablename__ = "boxes"

    box_id: Mapped[str] = mapped_column(Text, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class SourceRow(Base):
    """2. L0 : Sources immuables (pointeurs vers vault/sources/)."""

    __tablename__ = "sources"

    source_id: Mapped[str] = mapped_column(Text, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    sha256_hash: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(Text, nullable=False)
    author_voice: Mapped[str] = mapped_column(Text, nullable=False)
    box_id: Mapped[str | None] = mapped_column(Text, ForeignKey("boxes.box_id"), nullable=True)
    trust_tier: Mapped[str] = mapped_column(Text, nullable=False)
    captured_at: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimRow(Base):
    """3. L1 : Affirmations atomiques."""

    __tablename__ = "claims"

    claim_id: Mapped[str] = mapped_column(Text, primary_key=True)
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    claim_type: Mapped[str] = mapped_column(Text, nullable=False)
    voice: Mapped[str] = mapped_column(Text, nullable=False)
    author_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[str] = mapped_column(Text, ForeignKey("sources.source_id"), nullable=False)
    evidence_quote: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    box_id: Mapped[str | None] = mapped_column(Text, ForeignKey("boxes.box_id"), nullable=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False, default="box_local")
    domain_sensitivity: Mapped[str] = mapped_column(Text, nullable=False, default="normal")
    review_status: Mapped[str] = mapped_column(Text, nullable=False)
    valid_from: Mapped[str] = mapped_column(Text, nullable=False)
    valid_to: Mapped[str | None] = mapped_column(Text, nullable=True)
    learned_at: Mapped[str] = mapped_column(Text, nullable=False)
    access_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_accessed_at: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("idx_claims_box_scope", "box_id", "scope"),
        Index("idx_claims_review_status", "review_status"),
        Index("idx_claims_source_id", "source_id"),
    )


class RelationRow(Base):
    """4. L2 : Graphe épistémique (arêtes typées + tensions)."""

    __tablename__ = "relations"

    relation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    from_claim_id: Mapped[str] = mapped_column(Text, ForeignKey("claims.claim_id"), nullable=False)
    to_claim_id: Mapped[str] = mapped_column(Text, ForeignKey("claims.claim_id"), nullable=False)
    relation_type: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    is_tension: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tension_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("idx_relations_from", "from_claim_id"),
        Index("idx_relations_to", "to_claim_id"),
        Index("idx_relations_tension", "is_tension", "tension_status"),
    )


class ConceptRow(Base):
    """5b. Concepts de l'ontologie induite par l'usage."""

    __tablename__ = "concepts"

    concept_id: Mapped[str] = mapped_column(Text, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    aliases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    external_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimConceptRow(Base):
    """5c. Table d'association N-N entre claims et concepts."""

    __tablename__ = "claim_concepts"

    claim_id: Mapped[str] = mapped_column(
        Text, ForeignKey("claims.claim_id"), primary_key=True
    )
    concept_id: Mapped[str] = mapped_column(
        Text, ForeignKey("concepts.concept_id"), primary_key=True
    )


class LearningStateRow(Base):
    """6a. État d'apprentissage et répétition espacée."""

    __tablename__ = "learning_state"

    concept_id: Mapped[str] = mapped_column(
        Text, ForeignKey("concepts.concept_id"), primary_key=True
    )
    mastery_level: Mapped[str] = mapped_column(Text, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_review_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    ease_factor: Mapped[float] = mapped_column(Float, nullable=False, default=2.5)


class LLMUsageRow(Base):
    """6b. Suivi des consommations et coûts LLM."""

    __tablename__ = "llm_usage"

    usage_id: Mapped[str] = mapped_column(Text, primary_key=True)
    pipeline_name: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False)
    tokens_cached: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


def _configure_sqlite_pragmas(engine: Engine, *, enable_wal: bool) -> None:
    """Active les pragmas SQLite (foreign_keys, WAL, busy_timeout) sur chaque connexion."""

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _connection_record) -> None:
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
    """Encapsule le moteur SQLite et la fabrique de sessions transactionnelles."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = db_path
        self.engine = create_db_engine(db_path)
        self._session_factory = sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
            class_=Session,
        )

    def init_schema(self) -> None:
        """Crée toutes les tables du schéma si elles n'existent pas encore."""
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Fournit une session avec commit/rollback automatique."""
        sess = self._session_factory()
        try:
            yield sess
            sess.commit()
        except Exception:
            sess.rollback()
            raise
        finally:
            sess.close()

    def get_journal_mode(self) -> str:
        """Retourne le mode de journalisation SQLite actif (ex: 'wal' ou 'memory')."""
        with self.engine.connect() as conn:
            result = conn.execute(text("PRAGMA journal_mode;")).scalar_one()
            return str(result).lower()

    def dispose(self) -> None:
        """Ferme proprement le pool de connexions SQLAlchemy."""
        self.engine.dispose()
