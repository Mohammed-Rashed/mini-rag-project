"""Keep API tool evidence distinct from knowledge-base citation sources."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision="0019"
down_revision="0018"
branch_labels=None
depends_on=None


def upgrade():
    op.add_column("messages",sa.Column("tool_results",JSONB(),nullable=False,server_default=sa.text("'[]'::jsonb")))
    op.create_check_constraint("ck_messages_tool_results","messages","jsonb_typeof(tool_results) = 'array'")


def downgrade():
    op.execute("LOCK TABLE public.messages IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM public.messages WHERE tool_results <> '[]'::jsonb) THEN
        RAISE EXCEPTION 'Refusing to discard message tool evidence'; END IF; END $$;""")
    op.drop_constraint("ck_messages_tool_results","messages",type_="check")
    op.drop_column("messages","tool_results")
