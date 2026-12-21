"""EXT-04.A: tenant-scoped WhatsApp number connections (no message processing)."""
import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None
SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    op.create_table("whatsapp_numbers",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("assistant_id", sa.UUID(), nullable=False),
        sa.Column("display_name", sa.String(80), nullable=False),
        sa.Column("instance_name", sa.String(40), nullable=False, unique=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="disconnected"),
        sa.Column("customer_identity", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("key_id", sa.String(64), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("status IN ('pending_qr','connected','disconnected','paused')", name="ck_whatsapp_numbers_status"),
        sa.CheckConstraint("revision > 0", name="ck_whatsapp_numbers_revision"),
        sa.CheckConstraint("key_id <> 'plain' AND octet_length(nonce) = 12", name="ck_whatsapp_numbers_sealed"))
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.whatsapp_numbers TO mini_rag_tenant")
    op.execute("ALTER TABLE public.whatsapp_numbers ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON public.whatsapp_numbers TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.whatsapp_numbers IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.whatsapp_numbers) THEN
        RAISE EXCEPTION 'Refusing to discard WhatsApp connections'; END IF; END $$;""")
    op.drop_table("whatsapp_numbers")
