"""Org-wide, read-only conversation history for owners/admins (MR-31).

The existing conversation_scope policy keeps every writer to its own actor namespace.
This adds a SELECT-only policy that also needs the transaction-local GUC
mini_rag.history_reader = 'on'. Only the history routes set it, after an OWNER/ADMIN
check, inside a READ ONLY transaction. Messages need no new policy: their existing
policy checks the parent conversation, which is now visible to the reader.
"""
import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_conversations_activity", "conversations", ["org_id", "updated_at", "id"])
    op.execute("""CREATE POLICY history_reader ON public.conversations AS PERMISSIVE FOR SELECT TO mini_rag_tenant
        USING (org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid
               AND current_setting('mini_rag.history_reader', true) = 'on')""")


def downgrade():
    op.execute("DROP POLICY IF EXISTS history_reader ON public.conversations")
    op.drop_index("ix_conversations_activity", table_name="conversations")
