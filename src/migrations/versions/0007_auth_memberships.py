"""Add account identities, organization memberships and expiring sessions."""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("email", sa.String(254), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="ACTIVE", nullable=False),
        sa.CheckConstraint("email = lower(email) AND email = btrim(email)", name="ck_users_normalized_email"),
        sa.CheckConstraint("status IN ('ACTIVE', 'DISABLED')", name="ck_users_status"),
    )
    op.create_table(
        "memberships",
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("role", sa.String(), nullable=False),
        sa.CheckConstraint("role IN ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER')", name="ck_memberships_role"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("access_digest", sa.String(64), unique=True, nullable=False),
        sa.Column("refresh_digest", sa.String(64), unique=True, nullable=False),
        sa.Column("access_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refresh_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.execute("""
        DO $$ BEGIN
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                GRANT INSERT ON public.organizations TO mini_rag;
                GRANT SELECT, INSERT ON public.users TO mini_rag;
                GRANT SELECT, INSERT, UPDATE, DELETE ON public.memberships TO mini_rag;
                GRANT SELECT, INSERT, UPDATE ON public.auth_sessions TO mini_rag;
            END IF;
        END $$;
    """)


def downgrade():
    op.execute("LOCK TABLE public.auth_sessions, public.memberships, public.users IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.users) OR EXISTS (SELECT FROM public.memberships)
               OR EXISTS (SELECT FROM public.auth_sessions) THEN
                RAISE EXCEPTION 'Refusing to drop populated authentication tables';
            END IF;
            IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
                REVOKE INSERT ON public.organizations FROM mini_rag;
            END IF;
        END $$;
    """)
    op.drop_table("auth_sessions")
    op.drop_table("memberships")
    op.drop_table("users")
