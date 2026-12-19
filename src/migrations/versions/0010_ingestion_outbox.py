"""Durable ingestion jobs and outbox events. Redis is a delivery mechanism."""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def identity():
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade():
    op.create_table(
        "ingestion_jobs", *identity(),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("state", sa.String(), server_default="QUEUED", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.Uuid()),
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "document_id", "version_id"],
            ["document_versions.org_id", "document_versions.kb_id",
             "document_versions.document_id", "document_versions.id"],
        ),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "idempotency_key"),
        sa.UniqueConstraint("version_id"),
        sa.CheckConstraint("state IN ('QUEUED','PROCESSING','RETRY_WAIT','COMPLETED','FAILED','CANCELLED')",
                           name="ck_ingestion_jobs_state"),
        sa.CheckConstraint("attempts >= 0", name="ck_ingestion_jobs_attempts"),
    )
    op.create_index("ix_ingestion_jobs_due", "ingestion_jobs", ["state", "next_attempt_at", "lease_until"])
    op.create_table(
        "outbox_events", *identity(),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(), server_default="ingest_document", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("error_code", sa.String()),
        sa.ForeignKeyConstraint(["org_id", "job_id"], ["ingestion_jobs.org_id", "ingestion_jobs.id"]),
        sa.UniqueConstraint("job_id"),
        sa.CheckConstraint("attempts >= 0", name="ck_outbox_events_attempts"),
        sa.CheckConstraint("event_type = 'ingest_document'", name="ck_outbox_events_type"),
    )
    op.create_index("ix_outbox_events_due", "outbox_events", ["available_at", "lease_until"])
    for table in ("ingestion_jobs", "outbox_events"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant
            USING (org_id = NULLIF(current_setting('mini_rag.org_id',true),'')::uuid)
            WITH CHECK (org_id = NULLIF(current_setting('mini_rag.org_id',true),'')::uuid)""")
        op.execute(f"GRANT SELECT, INSERT ON public.{table} TO mini_rag_tenant")
        op.execute(f"""DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                GRANT SELECT, INSERT, UPDATE ON public.{table} TO mini_rag;
                CREATE POLICY maintenance_access ON public.{table} TO mini_rag
                    USING (true) WITH CHECK (true);
            END IF;
        END $$;""")


def downgrade():
    op.execute("LOCK TABLE public.outbox_events, public.ingestion_jobs IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM public.ingestion_jobs) OR EXISTS (SELECT FROM public.outbox_events) THEN
            RAISE EXCEPTION 'Refusing to drop populated ingestion jobs';
        END IF;
    END $$;""")
    op.drop_table("outbox_events")
    op.drop_table("ingestion_jobs")
