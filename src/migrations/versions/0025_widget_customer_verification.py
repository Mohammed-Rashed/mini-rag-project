"""EXT-09.C: optional identified widget visitors through an EXT-02 verification issuer."""
import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade():
    # NULL keeps today's anonymous-only widget. The issuer must belong to the widget's org.
    op.add_column("widget_configs", sa.Column("verification_issuer_id", sa.UUID(), nullable=True))
    op.create_foreign_key("fk_widget_configs_verification_issuer", "widget_configs", "verification_issuers",
                          ["org_id", "verification_issuer_id"], ["org_id", "id"])


def downgrade():
    op.drop_constraint("fk_widget_configs_verification_issuer", "widget_configs", type_="foreignkey")
    op.drop_column("widget_configs", "verification_issuer_id")
