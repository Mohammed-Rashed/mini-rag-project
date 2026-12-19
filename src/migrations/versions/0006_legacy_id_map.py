"""Record legacy identifiers and SHA-256 checksums for resumable imports."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "legacy_id_map",
        sa.Column("source_system", sa.String(), nullable=False),
        sa.Column("source_entity", sa.String(), nullable=False),
        sa.Column("legacy_id", sa.String(), nullable=False),
        sa.Column("target_uuid", sa.Uuid(), nullable=False),
        sa.Column("checksum", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint(
            "source_system", "source_entity", "legacy_id", name=op.f("pk_legacy_id_map")
        ),
        sa.UniqueConstraint(
            "source_entity", "target_uuid", name=op.f("uq_legacy_id_map_source_entity_target_uuid")
        ),
        sa.CheckConstraint("checksum ~ '^[0-9a-fA-F]{64}$'", name="ck_legacy_id_map_checksum"),
        schema="public",
    )
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                GRANT SELECT, INSERT ON public.legacy_id_map TO mini_rag;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE public.legacy_id_map IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.legacy_id_map) THEN
                RAISE EXCEPTION 'Refusing to drop populated legacy ID map';
            END IF;
        END $$
    """)
    op.drop_table("legacy_id_map", schema="public")
