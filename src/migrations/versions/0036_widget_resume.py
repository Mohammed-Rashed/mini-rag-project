"""EXT-09.D: the bubble continues its conversation after a page change, using a separate resume key."""
import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade():
    # Digest only, like the session token. NULL: this session cannot be resumed (older sessions, signed-out customers).
    op.add_column("widget_sessions", sa.Column("resume_digest", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_widget_sessions_resume", "widget_sessions", ["resume_digest"])


def downgrade():
    # Sessions and conversations stay; open chats end at the next page change, as before.
    op.drop_constraint("uq_widget_sessions_resume", "widget_sessions", type_="unique")
    op.drop_column("widget_sessions", "resume_digest")
