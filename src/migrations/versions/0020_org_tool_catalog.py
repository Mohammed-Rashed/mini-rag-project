"""EXT-01.3.A: org-owned, revisioned tool catalog and explicit assistant grants."""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    op.create_table("org_tools",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("definition", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "name"),
        sa.CheckConstraint("revision > 0", name="ck_org_tools_revision"),
        sa.CheckConstraint("name ~ '^[a-z][a-z0-9_]{0,63}$'", name="ck_org_tools_name"))
    op.create_table("assistant_tool_grants",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("assistant_id", sa.UUID(), nullable=False),
        sa.Column("tool_id", sa.UUID(), nullable=False),
        # Same-org scope is relational: neither side can point at another organization.
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.ForeignKeyConstraint(["org_id", "tool_id"], ["org_tools.org_id", "org_tools.id"]),
        sa.UniqueConstraint("org_id", "assistant_id", "tool_id"))
    op.create_index("ix_assistant_tool_grants_tool", "assistant_tool_grants", ["org_id", "tool_id"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.org_tools TO mini_rag_tenant")
    op.execute("GRANT SELECT, INSERT, DELETE ON public.assistant_tool_grants TO mini_rag_tenant")
    for table in ("org_tools", "assistant_tool_grants"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.assistant_tool_grants, public.org_tools IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.org_tools) THEN
        RAISE EXCEPTION 'Refusing to discard organization tool definitions'; END IF; END $$;""")
    op.drop_table("assistant_tool_grants")
    op.drop_table("org_tools")
