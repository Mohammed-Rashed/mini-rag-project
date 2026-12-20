"""Owned conversations and append-only user/assistant messages."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    identity = lambda: [
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("org_id", sa.Uuid(), nullable=False),
    ]
    op.create_table("conversations", *identity(),
        sa.Column("assistant_id", sa.Uuid(), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.String(255), nullable=False),
        sa.Column("integration_id", sa.String(255), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("next_sequence", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.CheckConstraint("actor_kind IN ('USER', 'EXTERNAL', 'VISITOR')", name="ck_conversations_actor_kind"),
        sa.CheckConstraint("length(actor_id) BETWEEN 1 AND 255 AND length(integration_id) BETWEEN 1 AND 255 AND length(channel) BETWEEN 1 AND 32", name="ck_conversations_owner"),
        sa.CheckConstraint("next_sequence >= 1", name="ck_conversations_sequence"))
    op.create_index("ix_conversations_owner", "conversations", ["org_id", "actor_kind", "actor_id", "integration_id", "channel", "created_at", "id"])
    op.create_index("ix_conversations_assistant", "conversations", ["org_id", "assistant_id"])
    op.create_table("messages", *identity(),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("sources", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="COMPLETED"),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.UniqueConstraint("org_id", "conversation_id", "sequence"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        sa.CheckConstraint("status IN ('COMPLETED', 'FAILED')", name="ck_messages_status"),
        sa.CheckConstraint("sequence >= 1", name="ck_messages_sequence"),
        sa.CheckConstraint("length(text) BETWEEN 1 AND 200000", name="ck_messages_text"),
        sa.CheckConstraint("jsonb_typeof(sources) = 'array'", name="ck_messages_sources"))
    scope = " AND ".join([
        "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid",
        *[f"{name} = current_setting('mini_rag.{name}', true)" for name in
          ("actor_kind", "actor_id", "integration_id", "channel")]])
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.conversations TO mini_rag_tenant")
    op.execute("GRANT SELECT, INSERT ON public.messages TO mini_rag_tenant")
    for table, predicate in (("conversations", scope), ("messages",
        "EXISTS (SELECT 1 FROM public.conversations c WHERE c.org_id = messages.org_id AND c.id = messages.conversation_id)")):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY conversation_scope ON public.{table} TO mini_rag_tenant USING ({predicate}) WITH CHECK ({predicate})")


def downgrade():
    op.execute("LOCK TABLE public.conversations, public.messages IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.conversations) OR EXISTS (SELECT FROM public.messages) THEN
            RAISE EXCEPTION 'Refusing to discard conversation history';
        END IF;
    END $$;""")
    op.drop_table("messages")
    op.drop_table("conversations")
