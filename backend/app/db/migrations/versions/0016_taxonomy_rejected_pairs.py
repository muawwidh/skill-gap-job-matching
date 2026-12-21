"""Rejected term -> concept pairs, keyed by normalized term and external concept ID."""
from alembic import op
import sqlalchemy as sa

revision = "0016_taxonomy_rejected_pairs"
down_revision = "0015_active_cv"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "taxonomy_rejected_pairs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("normalized_text", sa.String(500), nullable=False),
        sa.Column("concept_external_id", sa.String(500), nullable=False),
        sa.Column("concept_label", sa.String(500), nullable=False),
        sa.Column("origin", sa.String(40), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("normalized_text", "concept_external_id", name="uq_taxonomy_rejected_pair"),
    )
    op.create_index("ix_taxonomy_rejected_pairs_normalized_text", "taxonomy_rejected_pairs", ["normalized_text"])


def downgrade() -> None:
    op.drop_index("ix_taxonomy_rejected_pairs_normalized_text", table_name="taxonomy_rejected_pairs")
    op.drop_table("taxonomy_rejected_pairs")
