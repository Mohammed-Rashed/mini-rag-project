"""EXT-07.B: what happened to each customer question, for the questions report."""
import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade():
    # NULL means "not recorded": customer and staff rows, and every answer written before this revision.
    op.add_column("messages", sa.Column("outcome", sa.String(16), nullable=True))
    op.create_check_constraint("ck_messages_outcome", "messages",
        "outcome IS NULL OR (role = 'assistant' AND outcome IN ('answered', 'not_found', 'handoff', 'tool'))")
    op.create_index("ix_messages_answers", "messages", ["org_id", "created_at"],
                    postgresql_where=sa.text("role = 'assistant'"))


def downgrade():
    # A report label, not customer content, so there is no data guard: those answers become "not recorded" again.
    op.drop_index("ix_messages_answers", table_name="messages")
    op.drop_constraint("ck_messages_outcome", "messages", type_="check")
    op.drop_column("messages", "outcome")
