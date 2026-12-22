"""EXT-03.D: working hours, away message, overdue threshold and staff presence."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None
SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    op.create_table("support_settings",
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("hours_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("weekly", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("away_message_ar", sa.String(500), nullable=True),
        sa.Column("away_message_en", sa.String(500), nullable=True),
        sa.Column("overdue_minutes", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_by", sa.UUID(), sa.ForeignKey("users.id"), nullable=True),
        sa.CheckConstraint("overdue_minutes BETWEEN 1 AND 1440", name="ck_support_settings_overdue"),
        sa.CheckConstraint("revision > 0", name="ck_support_settings_revision"))
    # Who has the dashboard open: a staff member counts as present for a short while after each poll.
    op.create_table("staff_presence",
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")))
    for table in ("support_settings", "staff_presence"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO mini_rag_tenant")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")
    op.add_column("conversations", sa.Column("away_notified_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("conversations", "away_notified_at")
    op.drop_table("staff_presence")
    op.drop_table("support_settings")
