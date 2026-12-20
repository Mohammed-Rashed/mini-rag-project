"""Revocable integration credentials and organization-scoped assistant grants."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("api_keys",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("issuer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("prefix", sa.String(12), nullable=False, unique=True),
        sa.Column("key_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("scopes", JSONB(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("jsonb_typeof(scopes) = 'array'", name="ck_api_keys_scopes"))
    op.create_index("ix_api_keys_org_created", "api_keys", ["org_id", "created_at", "id"])
    op.create_table("api_key_assistants",
        sa.Column("org_id", sa.Uuid(), primary_key=True),
        sa.Column("key_id", sa.Uuid(), primary_key=True),
        sa.Column("assistant_id", sa.Uuid(), primary_key=True),
        sa.ForeignKeyConstraint(["org_id", "key_id"], ["api_keys.org_id", "api_keys.id"]),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]))
    op.create_index("ix_api_key_assistants_assistant", "api_key_assistants", ["org_id", "assistant_id"])
    scope = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
    for table, permissions in (("api_keys", "SELECT, INSERT, UPDATE"), ("api_key_assistants", "SELECT, INSERT")):
        op.execute(f"GRANT {permissions} ON public.{table} TO mini_rag_tenant")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({scope}) WITH CHECK ({scope})")
        op.execute(f"""DO $$ BEGIN IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
            GRANT SELECT ON public.{table} TO mini_rag;
            CREATE POLICY credential_lookup ON public.{table} FOR SELECT TO mini_rag USING (true);
        END IF; END $$;""")
    op.execute("""DO $$ BEGIN IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
        GRANT UPDATE (last_used_at) ON public.api_keys TO mini_rag;
        CREATE POLICY credential_usage ON public.api_keys FOR UPDATE TO mini_rag USING (true) WITH CHECK (true);
    END IF; END $$;""")


def downgrade():
    op.execute("LOCK TABLE public.api_keys, public.api_key_assistants IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.api_keys) OR EXISTS (SELECT FROM public.api_key_assistants) THEN
            RAISE EXCEPTION 'Refusing to discard integration credentials';
        END IF;
    END $$;""")
    op.drop_table("api_key_assistants")
    op.drop_table("api_keys")
