"""Public widget configuration and short-lived, revocable guest sessions."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None
TABLES = ("widget_configs", "widget_sessions")


def upgrade():
    identity = lambda: [
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]
    op.create_table("widget_configs", *identity(),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("assistant_id", sa.Uuid(), nullable=False),
        sa.Column("issuer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("public_id", sa.String(32), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("allowed_origins", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("theme", JSONB(), nullable=False),
        sa.Column("citations", sa.String(8), nullable=False, server_default="none"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "assistant_id"),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.CheckConstraint("jsonb_typeof(allowed_origins) = 'array'", name="ck_widget_configs_origins"),
        sa.CheckConstraint("jsonb_typeof(theme) = 'object'", name="ck_widget_configs_theme"),
        sa.CheckConstraint("citations IN ('none', 'title', 'page')", name="ck_widget_configs_citations"),
        sa.CheckConstraint("revision >= 1", name="ck_widget_configs_revision"))
    op.create_table("widget_sessions", *identity(),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("widget_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("visitor_id", sa.String(64), nullable=False),
        sa.Column("parent_origin", sa.String(300), nullable=False),
        sa.Column("token_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("renew_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["org_id", "widget_id"], ["widget_configs.org_id", "widget_configs.id"]),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.CheckConstraint("expires_at <= renew_until", name="ck_widget_sessions_expiry"))
    op.create_index("ix_widget_sessions_widget", "widget_sessions", ["org_id", "widget_id", "expires_at"])
    scope = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO mini_rag_tenant")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({scope}) WITH CHECK ({scope})")
        # Unauthenticated guests are resolved by public widget ID or token digest before
        # the tenant is known, exactly like API-key credential lookup.
        op.execute(f"""DO $$ BEGIN IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
            GRANT SELECT ON public.{table} TO mini_rag;
            CREATE POLICY credential_lookup ON public.{table} FOR SELECT TO mini_rag USING (true);
        END IF; END $$;""")


def downgrade():
    op.execute("LOCK TABLE public.widget_configs, public.widget_sessions IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.widget_configs) OR EXISTS (SELECT FROM public.widget_sessions) THEN
            RAISE EXCEPTION 'Refusing to discard widget configuration or sessions';
        END IF;
    END $$;""")
    op.drop_table("widget_sessions")
    op.drop_table("widget_configs")
