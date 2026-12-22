"""EXT-07.A: one visitor rating per assistant answer."""
import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None
# `messages` has its own row policy, so a rating is reachable only where its conversation is: the visitor's
# own conversation, or an authorized history reader. Only assistant messages can be rated.
SCOPE = """org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid AND EXISTS (
    SELECT 1 FROM public.messages m WHERE m.id = message_feedback.message_id AND m.org_id = message_feedback.org_id
    AND m.conversation_id = message_feedback.conversation_id AND m.role = 'assistant')"""


def upgrade():
    op.create_table("message_feedback",
        sa.Column("message_id", sa.UUID(), sa.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("rating", sa.String(8), nullable=False),
        sa.Column("reason", sa.String(16), nullable=True),
        sa.Column("comment", sa.String(300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"], ondelete="CASCADE"),
        sa.CheckConstraint("rating IN ('up', 'down')", name="ck_message_feedback_rating"),
        sa.CheckConstraint("reason IN ('wrong', 'not_answered', 'unclear', 'other')", name="ck_message_feedback_reason"),
        sa.CheckConstraint("rating = 'down' OR (reason IS NULL AND comment IS NULL)", name="ck_message_feedback_details"),
        sa.CheckConstraint("length(comment) BETWEEN 1 AND 300", name="ck_message_feedback_comment"))
    op.create_index("ix_message_feedback_conversation", "message_feedback", ["org_id", "conversation_id"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.message_feedback TO mini_rag_tenant")
    op.execute("ALTER TABLE public.message_feedback ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY conversation_scope ON public.message_feedback TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.message_feedback IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.message_feedback) THEN
            RAISE EXCEPTION 'Refusing to discard visitor feedback';
        END IF; END $$;""")
    op.drop_table("message_feedback")
