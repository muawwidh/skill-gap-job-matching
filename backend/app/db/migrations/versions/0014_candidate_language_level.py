"""Optional proficiency level for languages added by hand."""
from alembic import op
import sqlalchemy as sa

revision = "0014_candidate_language_level"
down_revision = "0013_work_entry_source_cv"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("candidate_skills", sa.Column("proficiency_level", sa.String(20), nullable=True))


def downgrade() -> None:
    op.drop_column("candidate_skills", "proficiency_level")
