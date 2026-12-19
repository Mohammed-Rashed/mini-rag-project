"""Allow scoped creation of uploaded document records."""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("GRANT INSERT ON public.documents, public.document_versions TO mini_rag_tenant")


def downgrade():
    op.execute("REVOKE INSERT ON public.documents, public.document_versions FROM mini_rag_tenant")
