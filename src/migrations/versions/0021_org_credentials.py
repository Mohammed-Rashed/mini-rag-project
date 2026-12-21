"""EXT-01.3.D: org-scoped, write-only tool credentials encrypted with an external key."""
import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    op.create_table("org_credentials",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("origin", sa.String(264), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("key_id", sa.String(64), nullable=True),
        sa.Column("nonce", sa.LargeBinary(), nullable=True),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_by", sa.UUID(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "name"),
        sa.CheckConstraint("version > 0", name="ck_org_credentials_version"),
        sa.CheckConstraint("name ~ '^[A-Za-z0-9_-]{1,64}$'", name="ck_org_credentials_name"),
        sa.CheckConstraint("origin ~ '^https://[a-z0-9.-]{1,253}$'", name="ck_org_credentials_origin"),
        # Active rows hold exactly one sealed value; revocation erases it for good.
        sa.CheckConstraint("(revoked_at IS NULL AND key_id IS NOT NULL AND octet_length(nonce) = 12 AND ciphertext IS NOT NULL)"
                           " OR (revoked_at IS NOT NULL AND key_id IS NULL AND nonce IS NULL AND ciphertext IS NULL)",
                           name="ck_org_credentials_sealed"))
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.org_credentials TO mini_rag_tenant")
    op.execute("ALTER TABLE public.org_credentials ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON public.org_credentials TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.org_credentials IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.org_credentials) THEN
        RAISE EXCEPTION 'Refusing to discard organization credentials'; END IF; END $$;""")
    op.drop_table("org_credentials")
