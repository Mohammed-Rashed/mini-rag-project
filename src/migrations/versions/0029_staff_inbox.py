"""EXT-03.B: support-agent role, conversation assignment, staff replies and staff WhatsApp sends."""
import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None
STATES = "('bot', 'waiting_for_staff', 'staff', 'closed')"


def upgrade():
    # AGENT: reads and answers customer conversations only; no settings, keys, documents or members.
    op.drop_constraint("ck_memberships_role", "memberships", type_="check")
    op.create_check_constraint("ck_memberships_role", "memberships", "role IN ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT')")
    op.add_column("messages", sa.Column("author_user_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=True))
    op.drop_constraint("ck_messages_role", "messages", type_="check")
    op.create_check_constraint("ck_messages_role", "messages",
        "role IN ('user', 'assistant', 'staff') AND (role = 'staff') = (author_user_id IS NOT NULL)")
    op.add_column("conversations", sa.Column("assigned_user_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=True))
    op.create_index("ix_conversations_assigned", "conversations", ["org_id", "assigned_user_id"],
                    postgresql_where=sa.text("assigned_user_id IS NOT NULL"))
    # Assignment changes are audited in the same trail; they keep the state, so the state check allows them.
    op.add_column("conversation_handoff_events", sa.Column("assigned_user_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=True))
    op.drop_constraint("ck_handoff_events_states", "conversation_handoff_events", type_="check")
    op.create_check_constraint("ck_handoff_events_states", "conversation_handoff_events",
        f"from_state IN {STATES} AND to_state IN {STATES} AND (from_state <> to_state OR reason IN ('assigned', 'unassigned'))")
    # STAFF turns carry a staff reply to WhatsApp through the existing fenced send path.
    op.add_column("whatsapp_turns", sa.Column("kind", sa.String(8), nullable=False, server_default="BOT"))
    op.create_check_constraint("ck_whatsapp_turns_kind", "whatsapp_turns", "kind IN ('BOT', 'STAFF')")


def downgrade():
    op.execute("LOCK TABLE public.memberships, public.messages, public.conversations, "
               "public.conversation_handoff_events, public.whatsapp_turns IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.memberships WHERE role = 'AGENT')
           OR EXISTS (SELECT FROM public.messages WHERE role = 'staff')
           OR EXISTS (SELECT FROM public.conversations WHERE assigned_user_id IS NOT NULL)
           OR EXISTS (SELECT FROM public.conversation_handoff_events WHERE from_state = to_state)
           OR EXISTS (SELECT FROM public.whatsapp_turns WHERE kind = 'STAFF') THEN
            RAISE EXCEPTION 'Refusing to discard staff inbox data';
        END IF; END $$;""")
    op.drop_constraint("ck_whatsapp_turns_kind", "whatsapp_turns", type_="check")
    op.drop_column("whatsapp_turns", "kind")
    op.drop_constraint("ck_handoff_events_states", "conversation_handoff_events", type_="check")
    op.create_check_constraint("ck_handoff_events_states", "conversation_handoff_events",
        f"from_state IN {STATES} AND to_state IN {STATES} AND from_state <> to_state")
    op.drop_column("conversation_handoff_events", "assigned_user_id")
    op.drop_index("ix_conversations_assigned", table_name="conversations")
    op.drop_column("conversations", "assigned_user_id")
    op.drop_constraint("ck_messages_role", "messages", type_="check")
    op.drop_column("messages", "author_user_id")
    op.create_check_constraint("ck_messages_role", "messages", "role IN ('user', 'assistant')")
    op.drop_constraint("ck_memberships_role", "memberships", type_="check")
    op.create_check_constraint("ck_memberships_role", "memberships", "role IN ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER')")
