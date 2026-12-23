"""EXT-07.D: answers that staff write for questions the assistant could not answer."""
import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None
SCOPE = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"


def upgrade():
    # The document is the knowledge. This row keeps its text for editing, and a digest of the customer's question so
    # that the report knows the question already has an answer in this knowledge base.
    op.create_table("written_answers",
        sa.Column("document_id", sa.UUID(), primary_key=True),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("kb_id", sa.UUID(), nullable=False),
        sa.Column("question_digest", sa.String(64), nullable=False),
        sa.Column("question", sa.String(500), nullable=False),
        sa.Column("answer", sa.String(2000), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "kb_id", "document_id"],
                                ["documents.org_id", "documents.kb_id", "documents.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("org_id", "kb_id", "question_digest", name="uq_written_answers_question"))
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.written_answers TO mini_rag_tenant")
    op.execute("ALTER TABLE public.written_answers ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON public.written_answers TO mini_rag_tenant USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade():
    op.execute("LOCK TABLE public.written_answers IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.written_answers) THEN
            RAISE EXCEPTION 'Refusing to discard written answers';
        END IF; END $$;""")
    op.drop_table("written_answers")
