"""Create the knowledge base catalog and a single, empty legacy organization."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector VERSION '1.0.0'")
    op.execute("""
        DO $$ BEGIN
            IF (SELECT extversion FROM pg_extension WHERE extname = 'vector') <> '1.0.0' THEN
                RAISE EXCEPTION 'Expected pgvector 1.0.0, review the installed version';
            END IF;
        END $$
    """)
    op.create_table(
        "embedding_configs",
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("distance", sa.String(), nullable=False),
        sa.Column("preprocessing_version", sa.String(), nullable=False),
        sa.Column("config_hash", sa.String(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "distance IN ('cosine', 'dot', 'euclidean')", name="ck_embedding_configs_distance"
        ),
        sa.CheckConstraint("dimension = 1024", name="ck_embedding_configs_dimension"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_embedding_configs")),
        sa.UniqueConstraint("config_hash", name=op.f("uq_embedding_configs_config_hash")),
    )
    op.create_table(
        "organizations",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="ACTIVE", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint("slug", name=op.f("uq_organizations_slug")),
    )
    op.create_table(
        "knowledge_bases",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("content_epoch", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("active_embedding_config_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("content_epoch >= 0", name="ck_knowledge_bases_epoch"),
        sa.ForeignKeyConstraint(
            ["active_embedding_config_id"],
            ["embedding_configs.id"],
            name=op.f("fk_knowledge_bases_active_embedding_config_id_embedding_configs"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["organizations.id"], name=op.f("fk_knowledge_bases_org_id_organizations")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_bases")),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_knowledge_bases_org_id_id")),
        sa.UniqueConstraint("org_id", "public_id", name=op.f("uq_knowledge_bases_org_id_public_id")),
    )
    op.create_index(
        "ix_knowledge_bases_active_config",
        "knowledge_bases",
        ["active_embedding_config_id"],
        unique=False,
    )
    op.execute("""
        INSERT INTO organizations (id, name, slug)
        VALUES ('00000000-0000-4000-8000-000000000001', 'Legacy', 'legacy')
    """)


def downgrade() -> None:
    # Never discard user data, or remove an extension shared with other schemas.
    op.execute("LOCK TABLE organizations, knowledge_bases, embedding_configs IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM knowledge_bases) OR EXISTS (SELECT FROM embedding_configs)
               OR EXISTS (SELECT FROM organizations
                          WHERE id <> '00000000-0000-4000-8000-000000000001'
                             OR slug <> 'legacy' OR name <> 'Legacy' OR status <> 'ACTIVE') THEN
                RAISE EXCEPTION 'Refusing to drop populated knowledge base catalog';
            END IF;
        END $$
    """)
    op.drop_table("knowledge_bases")
    op.drop_table("organizations")
    op.drop_table("embedding_configs")
