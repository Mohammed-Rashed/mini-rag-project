"""EXT-03.G: one-time links that let somebody join an organization's team."""
import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade():
    # Accounts are resolved before a tenant is known, like memberships and sessions: only the account code (the runtime
    # role) reaches this table. The tenant role that serves chats, documents and tools has no access to it at all.
    op.create_table("member_invitations",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("org_id", sa.UUID(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("token_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_by", sa.UUID(), sa.ForeignKey("users.id"), nullable=True),
        sa.CheckConstraint("role IN ('ADMIN', 'EDITOR', 'VIEWER', 'AGENT')", name="ck_member_invitations_role"),
        sa.CheckConstraint("email = lower(email) AND email = btrim(email)", name="ck_member_invitations_normalized_email"),
        sa.CheckConstraint("(accepted_at IS NULL) = (accepted_by IS NULL)", name="ck_member_invitations_accepted"))
    op.create_index("uq_member_invitations_open", "member_invitations", ["org_id", "email"], unique=True,
                    postgresql_where=sa.text("accepted_at IS NULL"))
    op.execute("""DO $$ BEGIN IF pg_catalog.to_regrole('mini_rag') IS NOT NULL THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.member_invitations TO mini_rag;
    END IF; END $$;""")


def downgrade():
    # Members who joined stay. Links that were not used yet stop working.
    op.drop_table("member_invitations")
