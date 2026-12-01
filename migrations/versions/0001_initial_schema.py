"""Initial Second Brain Core v1.2.1 schema (23 tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-01 19:08:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "actors",
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("may_write_user_voice", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("may_resolve", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("api_key_hash", sa.Text(), nullable=True),
        sa.Column("revoked_at", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("actor_id"),
    )

    op.create_table(
        "memory_events",
        sa.Column("seq", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["actors.actor_id"]),
        sa.PrimaryKeyConstraint("seq"),
        sa.UniqueConstraint("event_id"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "idx_memory_events_type_created",
        "memory_events",
        ["event_type", "created_at"],
    )
    op.create_index("idx_memory_events_actor", "memory_events", ["actor_id"])

    op.create_table(
        "boxes",
        sa.Column("box_id", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("is_sensitive", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("db_path", sa.Text(), nullable=True),
        sa.Column("volatility_tier", sa.Text(), nullable=False, server_default="slow_moving"),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("box_id"),
        sa.UniqueConstraint("slug"),
    )

    op.create_table(
        "box_bindings",
        sa.Column("binding_id", sa.Text(), nullable=False),
        sa.Column("box_id", sa.Text(), nullable=False),
        sa.Column("binding_type", sa.Text(), nullable=False),
        sa.Column("binding_value", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["box_id"], ["boxes.box_id"]),
        sa.PrimaryKeyConstraint("binding_id"),
        sa.UniqueConstraint("binding_type", "binding_value", name="uq_box_bindings_type_value"),
    )

    op.create_table(
        "sources",
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("attachment_path", sa.Text(), nullable=True),
        sa.Column("sha256_hash", sa.Text(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("source_origin", sa.Text(), nullable=False),
        sa.Column("capture_channel", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("box_id", sa.Text(), nullable=True),
        sa.Column("sensitivity_level", sa.Text(), nullable=False, server_default="normal"),
        sa.Column("trust_tier", sa.Text(), nullable=False),
        sa.Column("extraction_policy", sa.Text(), nullable=False, server_default="own_segments"),
        sa.Column("captured_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["actors.actor_id"]),
        sa.ForeignKeyConstraint(["box_id"], ["boxes.box_id"]),
        sa.PrimaryKeyConstraint("source_id"),
        sa.UniqueConstraint("file_path"),
    )

    op.create_table(
        "source_segments",
        sa.Column("segment_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("seg_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("speaker", sa.Text(), nullable=False),
        sa.Column("origin_kind", sa.Text(), nullable=False),
        sa.Column("voice", sa.Text(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["sources.source_id"]),
        sa.PrimaryKeyConstraint("segment_id"),
        sa.UniqueConstraint("source_id", "seg_index", name="uq_source_segments_source_idx"),
    )

    op.create_table(
        "source_dependencies",
        sa.Column("dep_id", sa.Text(), nullable=False),
        sa.Column("from_source_id", sa.Text(), nullable=False),
        sa.Column("to_source_id", sa.Text(), nullable=False),
        sa.Column("dependency_type", sa.Text(), nullable=False),
        sa.Column("p_dep", sa.Float(), nullable=False),
        sa.Column("signals_json", sa.Text(), nullable=False),
        sa.Column("detector_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["from_source_id"], ["sources.source_id"]),
        sa.ForeignKeyConstraint(["to_source_id"], ["sources.source_id"]),
        sa.PrimaryKeyConstraint("dep_id"),
    )

    op.create_table(
        "embedding_models",
        sa.Column("embedding_model_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("dim", sa.Integer(), nullable=False),
        sa.Column("active", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("embedding_model_id"),
    )

    op.create_table(
        "source_chunks",
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("segment_id", sa.Text(), nullable=True),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("embedding_model_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["embedding_model_id"], ["embedding_models.embedding_model_id"]),
        sa.ForeignKeyConstraint(["segment_id"], ["source_segments.segment_id"]),
        sa.ForeignKeyConstraint(["source_id"], ["sources.source_id"]),
        sa.PrimaryKeyConstraint("chunk_id"),
    )

    op.create_table(
        "claims",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("claim_type", sa.Text(), nullable=False),
        sa.Column("user_stance", sa.Text(), nullable=True),
        sa.Column("epistemic_mode", sa.Text(), nullable=False, server_default="asserted"),
        sa.Column("attribution", sa.Text(), nullable=True),
        sa.Column("qualifier", sa.Text(), nullable=True),
        sa.Column("voice", sa.Text(), nullable=False),
        sa.Column("proposed_by", sa.Text(), nullable=False),
        sa.Column("author_ref", sa.Text(), nullable=False),
        sa.Column("box_id", sa.Text(), nullable=True),
        sa.Column("scope", sa.Text(), nullable=False, server_default="box_local"),
        sa.Column("domain_sensitivity", sa.Text(), nullable=False, server_default="normal"),
        sa.Column("volatility_override", sa.Text(), nullable=True),
        sa.Column("review_state", sa.Text(), nullable=False),
        sa.Column("rejection_kind", sa.Text(), nullable=True),
        sa.Column("refutation_rationale", sa.Text(), nullable=True),
        sa.Column("epistemic_class", sa.Text(), nullable=False, server_default="standard"),
        sa.Column("needs_recheck", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expired_unreviewed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("derived_by_model", sa.Text(), nullable=True),
        sa.Column("derived_by_prompt", sa.Text(), nullable=True),
        sa.Column("derived_by_version", sa.Text(), nullable=True),
        sa.Column("valid_from", sa.Text(), nullable=True),
        sa.Column("valid_to", sa.Text(), nullable=True),
        sa.Column("learned_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "rejection_kind IS NULL OR review_state = 'rejected'",
            name="ck_claims_rejection_requires_rejected",
        ),
        sa.CheckConstraint(
            "rejection_kind <> 'refuted' OR refutation_rationale IS NOT NULL",
            name="ck_claims_refuted_requires_rationale",
        ),
        sa.CheckConstraint(
            "epistemic_mode <> 'reported' OR attribution IS NOT NULL",
            name="ck_claims_reported_requires_attribution",
        ),
        sa.ForeignKeyConstraint(["box_id"], ["boxes.box_id"]),
        sa.ForeignKeyConstraint(["proposed_by"], ["actors.actor_id"]),
        sa.PrimaryKeyConstraint("claim_id"),
    )
    op.create_index("idx_claims_box_scope", "claims", ["box_id", "scope"])
    op.create_index("idx_claims_review_state", "claims", ["review_state"])
    op.create_index("idx_claims_voice", "claims", ["voice"])

    op.create_table(
        "claim_embeddings",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("embedding_model_id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.claim_id"]),
        sa.ForeignKeyConstraint(["embedding_model_id"], ["embedding_models.embedding_model_id"]),
        sa.PrimaryKeyConstraint("claim_id"),
    )

    op.create_table(
        "claim_evidence",
        sa.Column("evidence_id", sa.Text(), nullable=False),
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("segment_id", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("is_primary", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_origin", sa.Text(), nullable=False),
        sa.Column("nli_verdict", sa.Text(), nullable=True),
        sa.Column("nli_model_id", sa.Text(), nullable=True),
        sa.Column("verified_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.claim_id"]),
        sa.ForeignKeyConstraint(["segment_id"], ["source_segments.segment_id"]),
        sa.ForeignKeyConstraint(["source_id"], ["sources.source_id"]),
        sa.PrimaryKeyConstraint("evidence_id"),
    )
    op.create_index("idx_claim_evidence_claim", "claim_evidence", ["claim_id"])
    op.create_index("idx_claim_evidence_source", "claim_evidence", ["source_id"])

    op.create_table(
        "claim_usage",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("cited_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_cited_at", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.claim_id"]),
        sa.PrimaryKeyConstraint("claim_id"),
    )

    op.create_table(
        "relations",
        sa.Column("relation_id", sa.Text(), nullable=False),
        sa.Column("from_claim_id", sa.Text(), nullable=False),
        sa.Column("to_claim_id", sa.Text(), nullable=False),
        sa.Column("relation_type", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("detected_by", sa.Text(), nullable=False),
        sa.Column("is_tension", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tension_kind", sa.Text(), nullable=True),
        sa.Column("tension_status", sa.Text(), nullable=True),
        sa.Column("snoozed_until", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["detected_by"], ["actors.actor_id"]),
        sa.ForeignKeyConstraint(["from_claim_id"], ["claims.claim_id"]),
        sa.ForeignKeyConstraint(["to_claim_id"], ["claims.claim_id"]),
        sa.PrimaryKeyConstraint("relation_id"),
    )
    op.create_index("idx_relations_from", "relations", ["from_claim_id"])
    op.create_index("idx_relations_to", "relations", ["to_claim_id"])
    op.create_index("idx_relations_tension", "relations", ["is_tension", "tension_status"])

    op.create_table(
        "concepts",
        sa.Column("concept_id", sa.Text(), nullable=False),
        sa.Column("canonical_name", sa.Text(), nullable=False),
        sa.Column("aliases_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("external_uri", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("concept_id"),
        sa.UniqueConstraint("canonical_name"),
    )

    op.create_table(
        "claim_concepts",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("concept_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.claim_id"]),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.concept_id"]),
        sa.PrimaryKeyConstraint("claim_id", "concept_id"),
    )

    op.create_table(
        "concept_relations",
        sa.Column("from_concept_id", sa.Text(), nullable=False),
        sa.Column("to_concept_id", sa.Text(), nullable=False),
        sa.Column("relation_type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["from_concept_id"], ["concepts.concept_id"]),
        sa.ForeignKeyConstraint(["to_concept_id"], ["concepts.concept_id"]),
        sa.PrimaryKeyConstraint("from_concept_id", "to_concept_id", "relation_type"),
    )

    op.create_table(
        "learning_state",
        sa.Column("concept_id", sa.Text(), nullable=False),
        sa.Column("mastery_level", sa.Text(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_review_at", sa.Text(), nullable=True),
        sa.Column("fsrs_state", sa.Text(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.concept_id"]),
        sa.PrimaryKeyConstraint("concept_id"),
    )

    op.create_table(
        "digest_items",
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("item_type", sa.Text(), nullable=False),
        sa.Column("ref_id", sa.Text(), nullable=False),
        sa.Column("priority_tier", sa.Integer(), nullable=False),
        sa.Column("priority_inputs_json", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("item_id"),
    )

    op.create_table(
        "exposure_telemetry",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("exposed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "exposed_since_last_decision", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("last_exposed_at", sa.Text(), nullable=True),
        sa.Column("escalated_at", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.claim_id"]),
        sa.PrimaryKeyConstraint("claim_id"),
    )

    op.create_table(
        "session_buffer",
        sa.Column("buffer_id", sa.Text(), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("box_id", sa.Text(), nullable=True),
        sa.Column("captured_at", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["actors.actor_id"]),
        sa.PrimaryKeyConstraint("buffer_id"),
    )

    op.create_table(
        "source_pipeline",
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["sources.source_id"]),
        sa.PrimaryKeyConstraint("source_id", "stage"),
    )

    op.create_table(
        "llm_usage",
        sa.Column("usage_id", sa.Text(), nullable=False),
        sa.Column("pipeline_name", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=True),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("sensitivity_route", sa.Text(), nullable=False, server_default="normal"),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_cached", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("usage_id"),
    )


def downgrade() -> None:
    op.drop_table("llm_usage")
    op.drop_table("source_pipeline")
    op.drop_table("session_buffer")
    op.drop_table("exposure_telemetry")
    op.drop_table("digest_items")
    op.drop_table("learning_state")
    op.drop_table("concept_relations")
    op.drop_table("claim_concepts")
    op.drop_table("concepts")
    op.drop_table("relations")
    op.drop_table("claim_usage")
    op.drop_table("claim_evidence")
    op.drop_table("claim_embeddings")
    op.drop_table("claims")
    op.drop_table("source_chunks")
    op.drop_table("embedding_models")
    op.drop_table("source_dependencies")
    op.drop_table("source_segments")
    op.drop_table("sources")
    op.drop_table("box_bindings")
    op.drop_table("boxes")
    op.drop_table("memory_events")
    op.drop_table("actors")
