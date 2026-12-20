"""Durable usage, reservations and replay records; evictable cache is not authority."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None
TABLES = ("usage_policies", "usage_buckets", "idempotency_records", "usage_events")


def upgrade():
    op.create_table("usage_policies",
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("limits", JSONB(), nullable=False),sa.Column("hmac_binding",sa.String(64)))
    op.create_table("usage_buckets",
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("period_start", sa.DateTime(timezone=True), primary_key=True),
        *[sa.Column(key, sa.BigInteger(), nullable=False, server_default="0") for key in ("requests","tokens","cost_micro")])
    identity = lambda: [sa.Column("id",sa.Uuid(),primary_key=True,server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now())]
    op.create_table("idempotency_records", *identity(),
        sa.Column("org_id",sa.Uuid(),sa.ForeignKey("organizations.id"),nullable=False),
        *[sa.Column(key,sa.String(length),nullable=False) for key,length in
          (("actor_scope",64),("route",50),("key_digest",64),("payload_hash",64))],
        sa.Column("state",sa.String(),nullable=False,server_default="PENDING"),
        *[sa.Column(key,sa.DateTime(timezone=True),nullable=False) for key in ("period_start","lease_until","expires_at")],
        sa.Column("reserved_tokens",sa.BigInteger(),nullable=False),
        sa.Column("reserved_cost_micro",sa.BigInteger(),nullable=False),
        sa.Column("context",JSONB(),nullable=False), sa.Column("response",JSONB()),
        sa.UniqueConstraint("org_id","actor_scope","route","key_digest"), sa.UniqueConstraint("org_id","id"),
        sa.CheckConstraint("state IN ('PENDING','COMPLETED','FAILED')",name="ck_idempotency_state"))
    op.create_index("ix_idempotency_org_state_lease","idempotency_records",["org_id","state","lease_until"])
    op.create_index("ix_idempotency_org_actor_created","idempotency_records",["org_id","actor_scope","created_at"])
    op.create_index("ix_idempotency_org_created","idempotency_records",["org_id","created_at"])
    op.create_table("usage_events", *identity(),
        sa.Column("org_id",sa.Uuid(),nullable=False), sa.Column("request_id",sa.Uuid(),nullable=False),
        sa.Column("provider_call_id",sa.Uuid(),nullable=False),
        *[sa.Column(key,sa.String(),nullable=False) for key in ("provider","model","kind")],
        sa.Column("status",sa.String(),nullable=False,server_default="STARTED"),
        *[sa.Column(key,sa.BigInteger()) for key in ("input_tokens","output_tokens","total_tokens")],
        sa.Column("accounted_tokens",sa.BigInteger(),nullable=False),
        sa.Column("estimated_cost_micro",sa.BigInteger(),nullable=False), sa.Column("latency_ms",sa.Float()),
        sa.ForeignKeyConstraint(["org_id","request_id"],["idempotency_records.org_id","idempotency_records.id"]),
        sa.UniqueConstraint("request_id","provider_call_id"),
        sa.CheckConstraint("status IN ('STARTED','SUCCEEDED','FAILED','UNKNOWN','LATE')",name="ck_usage_event_status"))
    op.create_index("ix_usage_events_org_created","usage_events",["org_id","created_at"])
    scope = "org_id = NULLIF(current_setting('mini_rag.org_id', true), '')::uuid"
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO mini_rag_tenant")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON public.{table} TO mini_rag_tenant USING ({scope}) WITH CHECK ({scope})")


def downgrade():
    op.execute("LOCK TABLE " + ", ".join("public." + t for t in TABLES) + " IN ACCESS EXCLUSIVE MODE")
    op.execute("DO $$ BEGIN IF " + " OR ".join(f"EXISTS (SELECT FROM public.{t})" for t in TABLES) +
               " THEN RAISE EXCEPTION 'Refusing to discard usage or idempotency records'; END IF; END $$;")
    for table in reversed(TABLES):
        op.drop_table(table)
