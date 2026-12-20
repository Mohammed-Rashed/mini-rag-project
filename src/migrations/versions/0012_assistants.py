"""Tenant-scoped assistant configuration, publication and revisions."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("assistants",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(63), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("settings", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(), nullable=False, server_default="DRAFT"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id", "kb_id"], ["knowledge_bases.org_id", "knowledge_bases.id"]),
        sa.CheckConstraint("status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')", name="ck_assistants_status"),
        sa.CheckConstraint("revision >= 1", name="ck_assistants_revision"),
        sa.CheckConstraint("jsonb_typeof(settings) = 'object'", name="ck_assistants_settings"),
    )
    op.create_index("ix_assistants_org_status_created", "assistants", ["org_id", "status", "created_at", "id"])
    op.create_index("ix_assistants_org_kb", "assistants", ["org_id", "kb_id"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.assistants TO mini_rag_tenant")
    op.execute("ALTER TABLE public.assistants ENABLE ROW LEVEL SECURITY")
    scope = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
    op.execute(f"CREATE POLICY tenant_scope ON public.assistants TO mini_rag_tenant USING ({scope}) WITH CHECK ({scope})")


def downgrade():
    # Configuration is user data. Refuse a silent destructive rollback.
    op.execute("LOCK TABLE public.assistants IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.assistants) THEN
            RAISE EXCEPTION 'Refusing to discard assistant configuration';
        END IF;
    END $$;""")
    op.drop_table("assistants")
