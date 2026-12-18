"""Keep documents, versions and ordered chunks in the same organization and KB."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("mime", sa.String(), nullable=False),
        sa.Column("checksum", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="UPLOADED", nullable=False),
        sa.Column("active_version_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id"],
            ["knowledge_bases.org_id", "knowledge_bases.id"],
            name=op.f("fk_documents_org_id_knowledge_bases"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("org_id", "kb_id", "id", name=op.f("uq_documents_org_id_kb_id_id")),
    )
    op.create_table(
        "document_versions",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(), nullable=False),
        sa.Column("checksum", sa.String(), nullable=False),
        sa.Column("state", sa.String(), server_default="UPLOADED", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version_no > 0", name="ck_document_versions_number"),
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "document_id"],
            ["documents.org_id", "documents.kb_id", "documents.id"],
            name=op.f("fk_document_versions_org_id_documents"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_versions")),
        sa.UniqueConstraint(
            "document_id", "version_no", name=op.f("uq_document_versions_document_id_version_no")
        ),
        sa.UniqueConstraint(
            "org_id",
            "kb_id",
            "document_id",
            "id",
            name=op.f("uq_document_versions_org_id_kb_id_document_id_id"),
        ),
    )
    # Both ends of the document/version cycle must exist before adding this FK.
    op.create_foreign_key(
        "fk_documents_active_version",
        "documents",
        "document_versions",
        ["org_id", "kb_id", "id", "active_version_id"],
        ["org_id", "kb_id", "document_id", "id"],
    )
    op.create_table(
        "chunks",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_order", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("jsonb_typeof(metadata) = 'object'", name="ck_chunks_metadata"),
        sa.CheckConstraint("chunk_order > 0", name="ck_chunks_order"),
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "document_id", "version_id"],
            [
                "document_versions.org_id",
                "document_versions.kb_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name=op.f("fk_chunks_org_id_document_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chunks")),
        sa.UniqueConstraint("org_id", "kb_id", "id", name=op.f("uq_chunks_org_id_kb_id_id")),
        sa.UniqueConstraint("version_id", "chunk_order", name=op.f("uq_chunks_version_id_chunk_order")),
    )
    op.create_index(
        "ix_chunks_scope_version",
        "chunks",
        ["org_id", "kb_id", "document_id", "version_id"],
        unique=False,
    )


def downgrade() -> None:
    op.execute("LOCK TABLE documents, document_versions, chunks IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM documents) OR EXISTS (SELECT FROM document_versions)
               OR EXISTS (SELECT FROM chunks) THEN
                RAISE EXCEPTION 'Refusing to drop populated document tables';
            END IF;
        END $$
    """)
    op.drop_table("chunks")
    op.drop_constraint("fk_documents_active_version", "documents", type_="foreignkey")
    op.drop_table("document_versions")
    op.drop_table("documents")
