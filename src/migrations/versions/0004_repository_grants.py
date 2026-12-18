"""Allow the provisioned application login to use the SQL repositories."""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                GRANT SELECT ON public.organizations, public.embedding_configs TO mini_rag;
                GRANT SELECT, INSERT, UPDATE, DELETE ON
                    public.knowledge_bases, public.documents, public.document_versions, public.chunks
                    TO mini_rag;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                REVOKE SELECT ON public.organizations, public.embedding_configs FROM mini_rag;
                REVOKE SELECT, INSERT, UPDATE, DELETE ON
                    public.knowledge_bases, public.documents, public.document_versions, public.chunks
                    FROM mini_rag;
            END IF;
        END $$
    """)
