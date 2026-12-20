"""Pin version parsing/configuration and allow durable deletion jobs."""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("document_versions",sa.Column("embedding_config_id",sa.Uuid()))
    op.add_column("document_versions",sa.Column("chunk_size",sa.Integer(),server_default="800",nullable=False))
    op.add_column("document_versions",sa.Column("chunk_overlap",sa.Integer(),server_default="100",nullable=False))
    op.add_column("document_versions",sa.Column("source_name",sa.String()))
    op.create_foreign_key("fk_document_versions_embedding_config_id_embedding_configs",
                          "document_versions","embedding_configs",["embedding_config_id"],["id"])
    op.create_check_constraint("ck_document_versions_chunking","document_versions",
                              "chunk_size > 0 AND chunk_overlap >= 0 AND chunk_overlap < chunk_size")
    op.add_column("ingestion_jobs",sa.Column("job_type",sa.String(),server_default="INGEST",nullable=False))
    op.drop_constraint("uq_ingestion_jobs_version_id","ingestion_jobs",type_="unique")
    op.create_unique_constraint("uq_ingestion_jobs_version_id_job_type","ingestion_jobs",["version_id","job_type"])
    op.create_check_constraint("ck_ingestion_jobs_type","ingestion_jobs","job_type IN ('INGEST','DELETE')")
    op.execute("GRANT UPDATE ON public.documents, public.document_versions, "
               "public.ingestion_jobs, public.outbox_events TO mini_rag_tenant")
    op.execute("""DO $$ BEGIN
        IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
            GRANT DELETE ON public.chunk_embeddings TO mini_rag;
        END IF;
    END $$;""")


def downgrade():
    op.execute("LOCK TABLE public.document_versions, public.ingestion_jobs IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.ingestion_jobs WHERE job_type='DELETE')
           OR EXISTS (SELECT FROM public.document_versions WHERE embedding_config_id IS NOT NULL
                       OR source_name IS NOT NULL OR chunk_size != 800 OR chunk_overlap != 100) THEN
            RAISE EXCEPTION 'Refusing to drop versioned ingestion state';
        END IF;
        IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
            REVOKE DELETE ON public.chunk_embeddings FROM mini_rag;
        END IF;
    END $$;""")
    op.execute("REVOKE UPDATE ON public.documents, public.document_versions, "
               "public.ingestion_jobs, public.outbox_events FROM mini_rag_tenant")
    op.drop_constraint("ck_ingestion_jobs_type","ingestion_jobs",type_="check")
    op.drop_constraint("uq_ingestion_jobs_version_id_job_type","ingestion_jobs",type_="unique")
    op.create_unique_constraint("uq_ingestion_jobs_version_id","ingestion_jobs",["version_id"])
    op.drop_column("ingestion_jobs","job_type")
    op.drop_constraint("ck_document_versions_chunking","document_versions",type_="check")
    op.drop_constraint("fk_document_versions_embedding_config_id_embedding_configs","document_versions",type_="foreignkey")
    for field in ("source_name","chunk_overlap","chunk_size","embedding_config_id"):
        op.drop_column("document_versions",field)
