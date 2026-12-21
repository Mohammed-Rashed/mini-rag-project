"""EXT-02.A: org verification issuers (HS256 shared secret) and server-side customer proofs."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
STORED = ("(revoked_at IS NULL AND key_id = 'plain' AND nonce IS NULL AND ciphertext IS NOT NULL)"
          " OR (revoked_at IS NULL AND key_id <> 'plain' AND octet_length(nonce) = 12 AND ciphertext IS NOT NULL)"
          " OR (revoked_at IS NOT NULL AND key_id IS NULL AND nonce IS NULL AND ciphertext IS NULL)")
TABLES = ("verification_issuers", "customer_verifications")


def upgrade():
    op.create_table("verification_issuers",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("public_id", sa.String(40), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("key_id", sa.String(64), nullable=True),
        sa.Column("nonce", sa.LargeBinary(), nullable=True),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_by", sa.UUID(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "name"),
        sa.UniqueConstraint("public_id"),
        sa.CheckConstraint("version > 0", name="ck_verification_issuers_version"),
        sa.CheckConstraint("name ~ '^[A-Za-z0-9_-]{1,64}$'", name="ck_verification_issuers_name"),
        sa.CheckConstraint("public_id ~ '^vi_[A-Za-z0-9_-]{16,36}$'", name="ck_verification_issuers_public_id"),
        sa.CheckConstraint(STORED, name="ck_verification_issuers_sealed"))
    op.create_table("customer_verifications",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("issuer_id", sa.UUID(), nullable=False),
        sa.Column("issuer_version", sa.Integer(), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("integration_id", sa.String(255), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("operations", JSONB(), nullable=False),
        sa.Column("jti_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id", "issuer_id"], ["verification_issuers.org_id", "verification_issuers.id"]),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        # One exchange per assertion nonce: a replayed assertion cannot mint a second proof.
        sa.UniqueConstraint("org_id", "issuer_id", "jti_digest"),
        sa.CheckConstraint("jsonb_typeof(operations) = 'array'", name="ck_customer_verifications_operations"),
        sa.CheckConstraint("length(subject) BETWEEN 1 AND 255", name="ck_customer_verifications_subject"),
        sa.Index("ix_customer_verifications_conversation", "org_id", "conversation_id"))
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO mini_rag_tenant")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.verification_issuers IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.verification_issuers) THEN
        RAISE EXCEPTION 'Refusing to discard verification issuers'; END IF; END $$;""")
    op.drop_table("customer_verifications")
    op.drop_table("verification_issuers")
