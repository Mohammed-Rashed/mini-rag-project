"""Archive knowledge bases and enforce tenant RLS under a scoped SQL role."""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

TABLES = ("knowledge_bases", "documents", "document_versions", "chunks", "chunk_embeddings")


def upgrade():
    op.add_column("knowledge_bases", sa.Column("status", sa.String(), server_default="ACTIVE", nullable=False))
    op.create_check_constraint("ck_knowledge_bases_status", "knowledge_bases", "status IN ('ACTIVE', 'ARCHIVED')")
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag_tenant') IS NULL THEN
                CREATE ROLE mini_rag_tenant NOLOGIN NOINHERIT NOBYPASSRLS;
            END IF;
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'mini_rag_tenant'
                       AND (rolsuper OR rolbypassrls OR rolcanlogin OR rolcreaterole OR rolcreatedb))
               OR EXISTS (SELECT FROM pg_auth_members WHERE member = 'mini_rag_tenant'::regrole) THEN
                RAISE EXCEPTION 'Unsafe tenant role';
            END IF;
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                GRANT mini_rag_tenant TO mini_rag WITH INHERIT FALSE;
            END IF;
        END $$;
    """)
    op.execute("GRANT USAGE ON SCHEMA public TO mini_rag_tenant")
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.knowledge_bases TO mini_rag_tenant")
    op.execute("GRANT SELECT ON public.documents, public.document_versions, public.chunks, "
               "public.chunk_embeddings TO mini_rag_tenant")
    scope = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
    for table in TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY tenant_scope ON public.{table}
                     TO mini_rag_tenant USING ({scope}) WITH CHECK ({scope})""")
        # Legacy import/verification uses the existing role explicitly. API KB
        # operations switch to the scoped role after membership verification.
        op.execute(f"""DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                CREATE POLICY migration_access ON public.{table} TO mini_rag USING (true) WITH CHECK (true);
            END IF;
        END $$;""")


def downgrade():
    op.execute("LOCK TABLE public.knowledge_bases IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.knowledge_bases WHERE status = 'ARCHIVED') THEN
            RAISE EXCEPTION 'Refusing to drop archived knowledge base state';
        END IF;
    END $$;""")
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS migration_access ON public.{table}")
        op.execute(f"DROP POLICY tenant_scope ON public.{table}")
        op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE SELECT, INSERT, UPDATE ON public.knowledge_bases FROM mini_rag_tenant")
    op.execute("REVOKE SELECT ON public.documents, public.document_versions, public.chunks, "
               "public.chunk_embeddings FROM mini_rag_tenant")
    op.execute("REVOKE USAGE ON SCHEMA public FROM mini_rag_tenant")
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                REVOKE mini_rag_tenant FROM mini_rag;
            END IF;
        END $$;
    """)
    # Roles are cluster-wide. Leave the unprivileged NOLOGIN role for other databases.
    op.drop_constraint("ck_knowledge_bases_status", "knowledge_bases", type_="check")
    op.drop_column("knowledge_bases", "status")
