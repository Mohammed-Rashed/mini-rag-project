"""Store the verified 1024-dimensional generation without an ANN index."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chunk_embeddings",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.Uuid(), nullable=False),
        sa.Column("embedding_config_id", sa.Uuid(), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["embedding_config_id"],
            ["embedding_configs.id"],
            name=op.f("fk_chunk_embeddings_embedding_config_id_embedding_configs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "chunk_id"],
            ["chunks.org_id", "chunks.kb_id", "chunks.id"],
            name=op.f("fk_chunk_embeddings_org_id_chunks"),
        ),
        sa.PrimaryKeyConstraint("chunk_id", "embedding_config_id", name=op.f("pk_chunk_embeddings")),
    )
    op.create_index("ix_embeddings_config", "chunk_embeddings", ["embedding_config_id"], unique=False)
    op.create_index(
        "ix_embeddings_scope",
        "chunk_embeddings",
        ["org_id", "kb_id", "embedding_config_id"],
        unique=False,
    )


def downgrade() -> None:
    op.execute("LOCK TABLE chunk_embeddings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM chunk_embeddings) THEN
                RAISE EXCEPTION 'Refusing to drop populated chunk embeddings';
            END IF;
        END $$
    """)
    op.drop_table("chunk_embeddings")
