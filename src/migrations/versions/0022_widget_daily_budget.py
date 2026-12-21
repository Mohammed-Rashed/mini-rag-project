"""EXT-09.A: per-widget UTC-day message/cost limits with durable usage counters."""
import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    # NULL means no widget-level cap (org limits still apply). Existing widgets keep their behavior.
    op.add_column("widget_configs", sa.Column("daily_message_limit", sa.Integer(), nullable=True))
    op.add_column("widget_configs", sa.Column("daily_cost_limit_micro", sa.BigInteger(), nullable=True))
    op.create_check_constraint("ck_widget_configs_daily_messages", "widget_configs",
                               "daily_message_limit IS NULL OR daily_message_limit BETWEEN 1 AND 1000000")
    op.create_check_constraint("ck_widget_configs_daily_cost", "widget_configs",
                               "daily_cost_limit_micro IS NULL OR daily_cost_limit_micro BETWEEN 1 AND 1000000000000")
    # Counters live in PostgreSQL, keyed by the stable widget row id: Redis loss, public-id rotation,
    # config edits and disable/enable never reset usage already incurred that day.
    op.create_table("widget_usage_days",
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("widget_id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("messages", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_micro", sa.BigInteger(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("widget_id", "day"),
        sa.ForeignKeyConstraint(["org_id", "widget_id"], ["widget_configs.org_id", "widget_configs.id"]),
        sa.CheckConstraint("messages >= 0", name="ck_widget_usage_days_messages"))
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.widget_usage_days TO mini_rag_tenant")
    op.execute("ALTER TABLE public.widget_usage_days ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON public.widget_usage_days TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.drop_table("widget_usage_days")
    op.drop_constraint("ck_widget_configs_daily_cost", "widget_configs", type_="check")
    op.drop_constraint("ck_widget_configs_daily_messages", "widget_configs", type_="check")
    op.drop_column("widget_configs", "daily_cost_limit_micro")
    op.drop_column("widget_configs", "daily_message_limit")
