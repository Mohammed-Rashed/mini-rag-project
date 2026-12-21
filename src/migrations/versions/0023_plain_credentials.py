"""MVP: allow org credentials stored without encryption when no key file is configured.

Rows written without TOOL_CREDENTIAL_KEYS_FILE use key_id 'plain' and no nonce. Configuring the
key file later makes new writes and "Replace secret" encrypted; existing plain rows keep working.
"""
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

SEALED = ("(revoked_at IS NULL AND key_id IS NOT NULL AND octet_length(nonce) = 12 AND ciphertext IS NOT NULL)"
          " OR (revoked_at IS NOT NULL AND key_id IS NULL AND nonce IS NULL AND ciphertext IS NULL)")
STORED = ("(revoked_at IS NULL AND key_id = 'plain' AND nonce IS NULL AND ciphertext IS NOT NULL)"
          " OR (revoked_at IS NULL AND key_id <> 'plain' AND octet_length(nonce) = 12 AND ciphertext IS NOT NULL)"
          " OR (revoked_at IS NOT NULL AND key_id IS NULL AND nonce IS NULL AND ciphertext IS NULL)")


def upgrade():
    op.drop_constraint("ck_org_credentials_sealed", "org_credentials", type_="check")
    op.create_check_constraint("ck_org_credentials_sealed", "org_credentials", STORED)


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM public.org_credentials WHERE key_id = 'plain') THEN
            RAISE EXCEPTION 'Replace or revoke unencrypted credentials before downgrading';
        END IF; END $$""")
    op.drop_constraint("ck_org_credentials_sealed", "org_credentials", type_="check")
    op.create_check_constraint("ck_org_credentials_sealed", "org_credentials", SEALED)
