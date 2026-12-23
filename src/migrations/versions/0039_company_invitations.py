"""EXT-03.H: an invitation can also start a new company, for the person who will own it."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None

TABLE = "member_invitations"
ROLES = "'ADMIN', 'EDITOR', 'VIEWER', 'AGENT'"
# Joining a team never makes somebody an owner, and an owner's link never points at a company that already exists.
TEAM = "role <> 'OWNER' AND org_id IS NOT NULL AND company_name IS NULL AND company_slug IS NULL AND limits IS NULL"
COMPANY = ("role = 'OWNER' AND (org_id IS NULL) = (accepted_at IS NULL) AND company_name IS NOT NULL"
           " AND company_slug IS NOT NULL AND limits IS NOT NULL")


def upgrade():
    # The company is made when its owner joins, so a link that nobody used leaves nothing behind.
    op.add_column(TABLE, sa.Column("company_name", sa.String(100), nullable=True))
    op.add_column(TABLE, sa.Column("company_slug", sa.String(63), nullable=True))
    op.add_column(TABLE, sa.Column("limits", JSONB(), nullable=True))
    op.alter_column(TABLE, "org_id", nullable=True)
    op.drop_constraint("ck_member_invitations_role", TABLE)
    op.create_check_constraint("ck_member_invitations_role", TABLE, f"role IN ('OWNER', {ROLES})")
    op.create_check_constraint("ck_member_invitations_kind", TABLE, f"({TEAM}) OR ({COMPANY})")
    op.create_index("uq_member_invitations_company", TABLE, ["company_slug"], unique=True,
                    postgresql_where=sa.text("accepted_at IS NULL"))


def downgrade():
    # Companies that started stay. Links that would start one stop working.
    op.execute("DELETE FROM member_invitations WHERE role = 'OWNER'")
    op.drop_index("uq_member_invitations_company", TABLE)
    op.drop_constraint("ck_member_invitations_kind", TABLE)
    op.drop_constraint("ck_member_invitations_role", TABLE)
    op.create_check_constraint("ck_member_invitations_role", TABLE, f"role IN ({ROLES})")
    op.alter_column(TABLE, "org_id", nullable=False)
    for column in ("limits", "company_slug", "company_name"):
        op.drop_column(TABLE, column)
