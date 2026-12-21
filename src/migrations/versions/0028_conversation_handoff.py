"""EXT-03.A: durable bot/staff ownership of a conversation, with an audit trail of every transition."""
import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None
SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
STATES = "('bot', 'waiting_for_staff', 'staff', 'closed')"


def upgrade():
    op.add_column("conversations", sa.Column("handoff_state", sa.String(24), nullable=False, server_default="bot"))
    op.add_column("conversations", sa.Column("handoff_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("conversations", sa.Column("handoff_reason", sa.String(32), nullable=True))
    op.add_column("conversations", sa.Column("handoff_at", sa.DateTime(timezone=True), nullable=True))
    # Consecutive bot turns without an answer; two in a row hand the conversation to staff when enabled.
    op.add_column("conversations", sa.Column("unanswered_streak", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint("ck_conversations_handoff", "conversations",
        f"handoff_state IN {STATES} AND handoff_revision >= 1 AND unanswered_streak >= 0")
    op.create_index("ix_conversations_handoff", "conversations", ["org_id", "handoff_state", "handoff_at"],
                    postgresql_where=sa.text("handoff_state IN ('waiting_for_staff', 'staff')"))
    op.create_table("conversation_handoff_events",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("from_state", sa.String(24), nullable=False),
        sa.Column("to_state", sa.String(24), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=True),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"], ondelete="CASCADE"),
        sa.CheckConstraint(f"from_state IN {STATES} AND to_state IN {STATES} AND from_state <> to_state",
                           name="ck_handoff_events_states"),
        sa.UniqueConstraint("conversation_id", "revision"))
    op.create_index("ix_handoff_events_conversation", "conversation_handoff_events", ["org_id", "conversation_id", "created_at"])
    # Append-only audit: the tenant role may insert and read, never rewrite history.
    op.execute("GRANT SELECT, INSERT ON public.conversation_handoff_events TO mini_rag_tenant")
    op.execute("ALTER TABLE public.conversation_handoff_events ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON public.conversation_handoff_events TO mini_rag_tenant "
               f"USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.conversations, public.conversation_handoff_events IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.conversation_handoff_events)
           OR EXISTS (SELECT FROM public.conversations WHERE handoff_state <> 'bot') THEN
            RAISE EXCEPTION 'Refusing to discard conversation handoff state';
        END IF; END $$;""")
    op.drop_table("conversation_handoff_events")
    op.drop_index("ix_conversations_handoff", table_name="conversations")
    op.drop_constraint("ck_conversations_handoff", "conversations", type_="check")
    for column in ("unanswered_streak", "handoff_at", "handoff_reason", "handoff_revision", "handoff_state"):
        op.drop_column("conversations", column)
