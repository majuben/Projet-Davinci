"""Initial Second Brain Core schema (9 tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-30 18:11:00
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
        "memory_events",
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "idx_memory_events_type_created",
        "memory_events",
        ["event_type", "created_at"],
    )

    op.create_table(
        "boxes",
        sa.Column("box_id", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("box_id"),
        sa.UniqueConstraint("slug"),
    )

    op.create_table(
        "sources",
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("sha256_hash", sa.Text(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("author_voice", sa.Text(), nullable=False),
        sa.Column("box_id", sa.Text(), nullable=True),
        sa.Column("trust_tier", sa.Text(), nullable=False),
        sa.Column("captured_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["box_id"], ["boxes.box_id"]),
        sa.PrimaryKeyConstraint("source_id"),
        sa.UniqueConstraint("file_path"),
    )

    op.create_table(
        "claims",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("claim_type", sa.Text(), nullable=False),
        sa.Column("voice", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("evidence_quote", sa.Text(), nullable=False),
        sa.Column("evidence_char_start", sa.Integer(), nullable=False),
        sa.Column("evidence_char_end", sa.Integer(), nullable=False),
        sa.Column("box_id", sa.Text(), nullable=True),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("domain_sensitivity", sa.Text(), nullable=False),
        sa.Column("review_status", sa.Text(), nullable=False),
        sa.Column("valid_from", sa.Text(), nullable=False),
        sa.Column("valid_to", sa.Text(), nullable=True),
        sa.Column("learned_at", sa.Text(), nullable=False),
        sa.Column("access_count", sa.Integer(), nullable=False),
        sa.Column("last_accessed_at", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["box_id"], ["boxes.box_id"]),
        sa.ForeignKeyConstraint(["source_id"], ["sources.source_id"]),
        sa.PrimaryKeyConstraint("claim_id"),
    )
    op.create_index("idx_claims_box_scope", "claims", ["box_id", "scope"])
    op.create_index("idx_claims_review_status", "claims", ["review_status"])
    op.create_index("idx_claims_source_id", "claims", ["source_id"])

    op.create_table(
        "relations",
        sa.Column("relation_id", sa.Text(), nullable=False),
        sa.Column("from_claim_id", sa.Text(), nullable=False),
        sa.Column("to_claim_id", sa.Text(), nullable=False),
        sa.Column("relation_type", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("is_tension", sa.Integer(), nullable=False),
        sa.Column("tension_status", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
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
        sa.Column("aliases_json", sa.Text(), nullable=False),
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
        "learning_state",
        sa.Column("concept_id", sa.Text(), nullable=False),
        sa.Column("mastery_level", sa.Text(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("next_review_at", sa.Text(), nullable=True),
        sa.Column("ease_factor", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.concept_id"]),
        sa.PrimaryKeyConstraint("concept_id"),
    )

    op.create_table(
        "llm_usage",
        sa.Column("usage_id", sa.Text(), nullable=False),
        sa.Column("pipeline_name", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_cached", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("usage_id"),
    )


def downgrade() -> None:
    op.drop_table("llm_usage")
    op.drop_table("learning_state")
    op.drop_table("claim_concepts")
    op.drop_table("concepts")
    op.drop_table("relations")
    op.drop_table("claims")
    op.drop_table("sources")
    op.drop_table("boxes")
    op.drop_table("memory_events")
