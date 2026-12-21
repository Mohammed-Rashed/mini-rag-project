"""One explicitly approved service-info GET connector per assistant."""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("assistant_read_tools",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("assistant_id", sa.UUID(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.UniqueConstraint("org_id", "assistant_id"),
        sa.CheckConstraint("revision > 0", name="ck_assistant_read_tools_revision"))
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.assistant_read_tools TO mini_rag_tenant")
    op.execute("ALTER TABLE public.assistant_read_tools ENABLE ROW LEVEL SECURITY")
    scope="org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
    op.execute(f"CREATE POLICY tenant_scope ON public.assistant_read_tools TO mini_rag_tenant USING ({scope}) WITH CHECK ({scope})")


def downgrade():
    op.execute("LOCK TABLE public.assistant_read_tools IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.assistant_read_tools) THEN
        RAISE EXCEPTION 'Refusing to discard assistant tool approvals'; END IF; END $$;""")
    op.drop_table("assistant_read_tools")
