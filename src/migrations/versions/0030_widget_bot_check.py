"""EXT-09.B: optional per-widget bot check and single-use proof binding on widget sessions."""
import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("widget_configs", sa.Column("bot_check", sa.Boolean(), nullable=False, server_default=sa.false()))
    # Digest of the verified provider token: one proof opens at most one session; a retry finds it again.
    op.add_column("widget_sessions", sa.Column("proof_digest", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_widget_sessions_proof", "widget_sessions", ["proof_digest"])


def downgrade():
    op.drop_constraint("uq_widget_sessions_proof", "widget_sessions", type_="unique")
    op.drop_column("widget_sessions", "proof_digest")
    op.drop_column("widget_configs", "bot_check")
