"""EXT-04.B: durable WhatsApp inbound messages, debounced turns and replies (Evolution adapter)."""
import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None
SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
TABLES = ("whatsapp_contacts", "whatsapp_turns", "whatsapp_messages")


def upgrade():
    # The owner/admin who last configured or connected the number; losing that role stops replies (as widgets).
    op.add_column("whatsapp_numbers", sa.Column("issuer_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=True))
    op.create_table("whatsapp_contacts",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("number_id", sa.UUID(), nullable=False),
        sa.Column("remote_jid", sa.String(128), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("bot_paused_until", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id", "number_id"], ["whatsapp_numbers.org_id", "whatsapp_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("number_id", "remote_jid"))
    op.create_table("whatsapp_turns",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("number_id", sa.UUID(), nullable=False),
        sa.Column("contact_id", sa.UUID(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatch_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.UUID(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("send_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reply_text", sa.Text(), nullable=True),
        sa.Column("provider_reply_id", sa.String(128), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["org_id", "number_id"], ["whatsapp_numbers.org_id", "whatsapp_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "contact_id"], ["whatsapp_contacts.org_id", "whatsapp_contacts.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("state IN ('PENDING','PROCESSING','REPLY_READY','SENT','FAILED','SUPPRESSED')",
                           name="ck_whatsapp_turns_state"),
        sa.CheckConstraint("attempts >= 0 AND send_attempts >= 0", name="ck_whatsapp_turns_attempts"),
        sa.CheckConstraint("reply_text IS NULL OR length(reply_text) <= 4096", name="ck_whatsapp_turns_reply"))
    # At most one collecting turn per contact: a burst of messages joins it (debounce).
    op.create_index("ux_whatsapp_turns_collecting", "whatsapp_turns", ["contact_id"], unique=True,
                    postgresql_where=sa.text("state = 'PENDING'"))
    op.create_index("ix_whatsapp_turns_due", "whatsapp_turns", ["state", "due_at"])
    op.create_table("whatsapp_messages",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("number_id", sa.UUID(), nullable=False),
        sa.Column("contact_id", sa.UUID(), nullable=False),
        sa.Column("turn_id", sa.UUID(), nullable=True),
        sa.Column("provider_message_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("text", sa.String(4096), nullable=True),
        sa.ForeignKeyConstraint(["org_id", "number_id"], ["whatsapp_numbers.org_id", "whatsapp_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "contact_id"], ["whatsapp_contacts.org_id", "whatsapp_contacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "turn_id"], ["whatsapp_turns.org_id", "whatsapp_turns.id"], ondelete="CASCADE"),
        # Provider retries deliver the same message ID: it is stored and answered once.
        sa.UniqueConstraint("number_id", "provider_message_id"),
        sa.CheckConstraint("kind IN ('text','media','limited')", name="ck_whatsapp_messages_kind"))
    op.create_index("ix_whatsapp_messages_contact_time", "whatsapp_messages", ["contact_id", "created_at"])
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO mini_rag_tenant")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")
    # Webhook verification and the worker/dispatcher resolve a number or turn before any tenant is known,
    # like widget credential lookup and the ingestion outbox (runtime role only; tenant writes stay RLS-bound).
    op.execute("""DO $$ BEGIN IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
        GRANT SELECT ON public.whatsapp_numbers TO mini_rag;
        CREATE POLICY credential_lookup ON public.whatsapp_numbers FOR SELECT TO mini_rag USING (true);
        GRANT SELECT, UPDATE ON public.whatsapp_turns, public.whatsapp_contacts TO mini_rag;
        CREATE POLICY maintenance_access ON public.whatsapp_turns TO mini_rag USING (true) WITH CHECK (true);
        CREATE POLICY maintenance_access ON public.whatsapp_contacts TO mini_rag USING (true) WITH CHECK (true);
        GRANT SELECT ON public.whatsapp_messages TO mini_rag;
        CREATE POLICY maintenance_access ON public.whatsapp_messages FOR SELECT TO mini_rag USING (true);
    END IF; END $$;""")


def downgrade():
    op.execute("LOCK TABLE public.whatsapp_turns IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.whatsapp_turns) THEN
        RAISE EXCEPTION 'Refusing to discard WhatsApp message history'; END IF; END $$;""")
    for table in reversed(TABLES):
        op.drop_table(table)
    op.execute("""DO $$ BEGIN IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
        DROP POLICY IF EXISTS credential_lookup ON public.whatsapp_numbers;
        REVOKE SELECT ON public.whatsapp_numbers FROM mini_rag;
    END IF; END $$;""")
    op.drop_column("whatsapp_numbers", "issuer_id")
