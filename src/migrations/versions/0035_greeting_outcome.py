"""AQ-02: replies to greetings, thanks and goodbyes are recorded apart from answers to questions."""
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

RULE = "outcome IS NULL OR (role = 'assistant' AND outcome IN ('answered', 'not_found', 'handoff', 'tool'{}))"


def upgrade():
    op.drop_constraint("ck_messages_outcome", "messages", type_="check")
    op.create_check_constraint("ck_messages_outcome", "messages", RULE.format(", 'greeting'"))


def downgrade():
    # The earlier rule has no such label. The messages stay; these replies become "not recorded", as in 0034.
    op.execute("UPDATE public.messages SET outcome = NULL WHERE outcome = 'greeting'")
    op.drop_constraint("ck_messages_outcome", "messages", type_="check")
    op.create_check_constraint("ck_messages_outcome", "messages", RULE.format(""))
