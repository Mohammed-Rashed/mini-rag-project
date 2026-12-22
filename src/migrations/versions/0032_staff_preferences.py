"""EXT-03.F: per-user staff notification preferences."""
import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None
SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    op.create_table("staff_preferences",
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("notify_browser", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notify_sound", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")))
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.staff_preferences TO mini_rag_tenant")
    op.execute("ALTER TABLE public.staff_preferences ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON public.staff_preferences TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.drop_table("staff_preferences")
