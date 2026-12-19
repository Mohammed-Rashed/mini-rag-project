"""Allow the application to insert and retrieve immutable chunk embeddings."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                GRANT SELECT, INSERT ON public.chunk_embeddings TO mini_rag;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                REVOKE SELECT, INSERT ON public.chunk_embeddings FROM mini_rag;
            END IF;
        END $$
    """)
