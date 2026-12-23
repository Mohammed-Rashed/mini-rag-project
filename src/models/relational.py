"""Relational metadata for Alembic. Legacy Pydantic documents remain in db_schemes."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional, Sequence
from uuid import UUID

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, Entity

# Provisioned by 0001 for both the legacy API and its migration command.
LEGACY_ORG_ID = UUID("00000000-0000-4000-8000-000000000001")


class WhatsAppNumber(Entity):
    __tablename__ = "whatsapp_numbers"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("status IN ('pending_qr','connected','disconnected','paused')", name="ck_whatsapp_numbers_status"),
        sa.CheckConstraint("revision > 0", name="ck_whatsapp_numbers_revision"),
        sa.CheckConstraint("key_id <> 'plain' AND octet_length(nonce) = 12", name="ck_whatsapp_numbers_sealed"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    assistant_id: Mapped[UUID]
    display_name: Mapped[str] = mapped_column(sa.String(80))
    instance_name: Mapped[str] = mapped_column(sa.String(40), unique=True)
    status: Mapped[str] = mapped_column(sa.String(20), server_default="disconnected")
    customer_identity: Mapped[bool] = mapped_column(server_default=sa.false())
    revision: Mapped[int] = mapped_column(server_default="1")
    key_id: Mapped[str] = mapped_column(sa.String(64))
    nonce: Mapped[bytes] = mapped_column(sa.LargeBinary)
    ciphertext: Mapped[bytes] = mapped_column(sa.LargeBinary)
    issuer_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))  # EXT-04.B acting owner/admin


class WhatsAppContact(Entity):
    """EXT-04.B: one WhatsApp sender of one number, with its stable conversation and staff pause."""
    __tablename__ = "whatsapp_contacts"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "number_id"], ["whatsapp_numbers.org_id", "whatsapp_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("number_id", "remote_jid"),
    )
    org_id: Mapped[UUID]
    number_id: Mapped[UUID]
    remote_jid: Mapped[str] = mapped_column(sa.String(128))
    conversation_id: Mapped[Optional[UUID]]
    bot_paused_until: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


class WhatsAppTurn(Entity):
    """One debounced customer turn: collected messages -> one answer -> one send (fenced leases)."""
    __tablename__ = "whatsapp_turns"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "number_id"], ["whatsapp_numbers.org_id", "whatsapp_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "contact_id"], ["whatsapp_contacts.org_id", "whatsapp_contacts.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("state IN ('PENDING','PROCESSING','REPLY_READY','SENT','FAILED','SUPPRESSED')",
                           name="ck_whatsapp_turns_state"),
        sa.CheckConstraint("attempts >= 0 AND send_attempts >= 0", name="ck_whatsapp_turns_attempts"),
        sa.CheckConstraint("reply_text IS NULL OR length(reply_text) <= 4096", name="ck_whatsapp_turns_reply"),
        sa.Index("ux_whatsapp_turns_collecting", "contact_id", unique=True, postgresql_where=sa.text("state = 'PENDING'")),
        sa.Index("ix_whatsapp_turns_due", "state", "due_at"),
        sa.CheckConstraint("kind IN ('BOT', 'STAFF')", name="ck_whatsapp_turns_kind"),
    )
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    org_id: Mapped[UUID]
    number_id: Mapped[UUID]
    contact_id: Mapped[UUID]
    state: Mapped[str] = mapped_column(sa.String(16), server_default="PENDING")
    due_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    dispatch_until: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    lease_token: Mapped[Optional[UUID]]
    lease_until: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default="0")
    send_attempts: Mapped[int] = mapped_column(server_default="0")
    reply_text: Mapped[Optional[str]] = mapped_column(sa.Text())
    provider_reply_id: Mapped[Optional[str]] = mapped_column(sa.String(128))
    error_code: Mapped[Optional[str]] = mapped_column(sa.String(64))
    kind: Mapped[str] = mapped_column(sa.String(8), server_default="BOT")  # EXT-03.B: STAFF = staff reply send


class WhatsAppMessage(Entity):
    __tablename__ = "whatsapp_messages"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "number_id"], ["whatsapp_numbers.org_id", "whatsapp_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "contact_id"], ["whatsapp_contacts.org_id", "whatsapp_contacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "turn_id"], ["whatsapp_turns.org_id", "whatsapp_turns.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("number_id", "provider_message_id"),
        sa.CheckConstraint("kind IN ('text','media','limited')", name="ck_whatsapp_messages_kind"),
        sa.Index("ix_whatsapp_messages_contact_time", "contact_id", "created_at"),
    )
    org_id: Mapped[UUID]
    number_id: Mapped[UUID]
    contact_id: Mapped[UUID]
    turn_id: Mapped[Optional[UUID]]
    provider_message_id: Mapped[str] = mapped_column(sa.String(128))
    kind: Mapped[str] = mapped_column(sa.String(8))
    text: Mapped[Optional[str]] = mapped_column(sa.String(4096))


class AssistantReadTool(Entity):
    __tablename__ = "assistant_read_tools"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.UniqueConstraint("org_id", "assistant_id"),
        sa.CheckConstraint("revision > 0", name="ck_assistant_read_tools_revision"),
    )
    org_id: Mapped[UUID]
    assistant_id: Mapped[UUID]
    revision: Mapped[int] = mapped_column(server_default="1")
    config: Mapped[dict] = mapped_column(JSONB)


class OrgTool(Entity):
    __tablename__ = "org_tools"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "name"),
        sa.CheckConstraint("revision > 0", name="ck_org_tools_revision"),
        sa.CheckConstraint("name ~ '^[a-z][a-z0-9_]{0,63}$'", name="ck_org_tools_name"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    name: Mapped[str] = mapped_column(sa.String(64))
    description: Mapped[str] = mapped_column(sa.String(500))
    enabled: Mapped[bool] = mapped_column(server_default=sa.false())
    revision: Mapped[int] = mapped_column(server_default="1")
    definition: Mapped[dict] = mapped_column(JSONB)


class OrgCredential(Entity):
    """EXT-01.3.D: write-only secret sealed with AES-GCM; the key lives outside the database."""
    __tablename__ = "org_credentials"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "name"),
        sa.CheckConstraint("version > 0", name="ck_org_credentials_version"),
        sa.CheckConstraint("name ~ '^[A-Za-z0-9_-]{1,64}$'", name="ck_org_credentials_name"),
        sa.CheckConstraint("origin ~ '^https://[a-z0-9.-]{1,253}$'", name="ck_org_credentials_origin"),
        # key_id 'plain' (MVP, no key file): stored unencrypted, no nonce. See migration 0023.
        sa.CheckConstraint("(revoked_at IS NULL AND key_id = 'plain' AND nonce IS NULL AND ciphertext IS NOT NULL)"
                           " OR (revoked_at IS NULL AND key_id <> 'plain' AND octet_length(nonce) = 12 AND ciphertext IS NOT NULL)"
                           " OR (revoked_at IS NOT NULL AND key_id IS NULL AND nonce IS NULL AND ciphertext IS NULL)",
                           name="ck_org_credentials_sealed"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    name: Mapped[str] = mapped_column(sa.String(64))
    origin: Mapped[str] = mapped_column(sa.String(264))
    version: Mapped[int] = mapped_column(server_default="1")
    key_id: Mapped[Optional[str]] = mapped_column(sa.String(64))
    nonce: Mapped[Optional[bytes]] = mapped_column(sa.LargeBinary)
    ciphertext: Mapped[Optional[bytes]] = mapped_column(sa.LargeBinary)
    created_by: Mapped[UUID]
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.text("now()"))
    updated_by: Mapped[UUID]
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


CREDENTIAL_STORED = ("(revoked_at IS NULL AND key_id = 'plain' AND nonce IS NULL AND ciphertext IS NOT NULL)"
    " OR (revoked_at IS NULL AND key_id <> 'plain' AND octet_length(nonce) = 12 AND ciphertext IS NOT NULL)"
    " OR (revoked_at IS NOT NULL AND key_id IS NULL AND nonce IS NULL AND ciphertext IS NULL)")


class VerificationIssuer(Entity):
    """EXT-02.A: an org's customer-identity issuer; its HS256 secret is stored like org credentials."""
    __tablename__ = "verification_issuers"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "name"),
        sa.UniqueConstraint("public_id"),
        sa.CheckConstraint("version > 0", name="ck_verification_issuers_version"),
        sa.CheckConstraint("name ~ '^[A-Za-z0-9_-]{1,64}$'", name="ck_verification_issuers_name"),
        sa.CheckConstraint("public_id ~ '^vi_[A-Za-z0-9_-]{16,36}$'", name="ck_verification_issuers_public_id"),
        sa.CheckConstraint(CREDENTIAL_STORED, name="ck_verification_issuers_sealed"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    public_id: Mapped[str] = mapped_column(sa.String(40))
    name: Mapped[str] = mapped_column(sa.String(64))
    version: Mapped[int] = mapped_column(server_default="1")
    key_id: Mapped[Optional[str]] = mapped_column(sa.String(64))
    nonce: Mapped[Optional[bytes]] = mapped_column(sa.LargeBinary)
    ciphertext: Mapped[Optional[bytes]] = mapped_column(sa.LargeBinary)
    created_by: Mapped[UUID]
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.text("now()"))
    updated_by: Mapped[UUID]
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


class CustomerVerification(Entity):
    """EXT-02.A: server-side proof that a conversation's customer was verified by the org's issuer."""
    __tablename__ = "customer_verifications"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "issuer_id"], ["verification_issuers.org_id", "verification_issuers.id"]),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.UniqueConstraint("org_id", "issuer_id", "jti_digest"),
        sa.CheckConstraint("jsonb_typeof(operations) = 'array'", name="ck_customer_verifications_operations"),
        sa.CheckConstraint("length(subject) BETWEEN 1 AND 255", name="ck_customer_verifications_subject"),
        sa.Index("ix_customer_verifications_conversation", "org_id", "conversation_id"),
    )
    org_id: Mapped[UUID]
    issuer_id: Mapped[UUID]
    issuer_version: Mapped[int]
    subject: Mapped[str] = mapped_column(sa.String(255))
    conversation_id: Mapped[UUID]
    integration_id: Mapped[str] = mapped_column(sa.String(255))
    channel: Mapped[str] = mapped_column(sa.String(32))
    operations: Mapped[list] = mapped_column(JSONB)
    jti_digest: Mapped[str] = mapped_column(sa.String(64))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


class AssistantToolGrant(Entity):
    __tablename__ = "assistant_tool_grants"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.ForeignKeyConstraint(["org_id", "tool_id"], ["org_tools.org_id", "org_tools.id"]),
        sa.UniqueConstraint("org_id", "assistant_id", "tool_id"),
        sa.Index("ix_assistant_tool_grants_tool", "org_id", "tool_id"),
    )
    org_id: Mapped[UUID]
    assistant_id: Mapped[UUID]
    tool_id: Mapped[UUID]


class UsagePolicy(Base):
    __tablename__ = "usage_policies"
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(server_default="1")
    limits: Mapped[dict] = mapped_column(JSONB)
    hmac_binding: Mapped[Optional[str]] = mapped_column(sa.String(64))


class UsageBucket(Base):
    __tablename__ = "usage_buckets"
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"), primary_key=True)
    period_start: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), primary_key=True)
    requests: Mapped[int] = mapped_column(sa.BigInteger(), server_default="0")
    tokens: Mapped[int] = mapped_column(sa.BigInteger(), server_default="0")
    cost_micro: Mapped[int] = mapped_column(sa.BigInteger(), server_default="0")


class IdempotencyRecord(Entity):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "actor_scope", "route", "key_digest"),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("state IN ('PENDING','COMPLETED','FAILED')", name="ck_idempotency_state"),
        sa.Index("ix_idempotency_org_state_lease", "org_id", "state", "lease_until"),
        sa.Index("ix_idempotency_org_actor_created", "org_id", "actor_scope", "created_at"),
        sa.Index("ix_idempotency_org_created", "org_id", "created_at"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    actor_scope: Mapped[str] = mapped_column(sa.String(64))
    route: Mapped[str] = mapped_column(sa.String(50))
    key_digest: Mapped[str] = mapped_column(sa.String(64))
    payload_hash: Mapped[str] = mapped_column(sa.String(64))
    state: Mapped[str] = mapped_column(server_default="PENDING")
    period_start: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    lease_until: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    reserved_tokens: Mapped[int] = mapped_column(sa.BigInteger())
    reserved_cost_micro: Mapped[int] = mapped_column(sa.BigInteger())
    context: Mapped[dict] = mapped_column(JSONB)
    response: Mapped[Optional[dict]] = mapped_column(JSONB)


class UsageEvent(Entity):
    __tablename__ = "usage_events"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "request_id"], ["idempotency_records.org_id", "idempotency_records.id"]),
        sa.UniqueConstraint("request_id", "provider_call_id"),
        sa.Index("ix_usage_events_org_created", "org_id", "created_at"),
        sa.CheckConstraint("status IN ('STARTED','SUCCEEDED','FAILED','UNKNOWN','LATE')", name="ck_usage_event_status"),
    )
    org_id: Mapped[UUID]
    request_id: Mapped[UUID]
    provider_call_id: Mapped[UUID]
    provider: Mapped[str]
    model: Mapped[str]
    kind: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="STARTED")
    input_tokens: Mapped[Optional[int]] = mapped_column(sa.BigInteger())
    output_tokens: Mapped[Optional[int]] = mapped_column(sa.BigInteger())
    total_tokens: Mapped[Optional[int]] = mapped_column(sa.BigInteger())
    accounted_tokens: Mapped[int] = mapped_column(sa.BigInteger())
    estimated_cost_micro: Mapped[int] = mapped_column(sa.BigInteger())
    latency_ms: Mapped[Optional[float]]


class ApiKey(Entity):
    __tablename__ = "api_keys"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("jsonb_typeof(scopes) = 'array'", name="ck_api_keys_scopes"),
        sa.Index("ix_api_keys_org_created", "org_id", "created_at", "id"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    issuer_id: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(sa.String(100))
    prefix: Mapped[str] = mapped_column(sa.String(12), unique=True)
    key_digest: Mapped[str] = mapped_column(sa.String(64), unique=True)
    scopes: Mapped[list] = mapped_column(JSONB)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    last_used_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


class ApiKeyAssistant(Base):
    __tablename__ = "api_key_assistants"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "key_id"], ["api_keys.org_id", "api_keys.id"]),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.Index("ix_api_key_assistants_assistant", "org_id", "assistant_id"),
    )
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    key_id: Mapped[UUID] = mapped_column(primary_key=True)
    assistant_id: Mapped[UUID] = mapped_column(primary_key=True)


class Conversation(Entity):
    __tablename__ = "conversations"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.CheckConstraint("actor_kind IN ('USER', 'EXTERNAL', 'VISITOR')", name="ck_conversations_actor_kind"),
        sa.CheckConstraint("length(actor_id) BETWEEN 1 AND 255 AND length(integration_id) BETWEEN 1 AND 255 AND length(channel) BETWEEN 1 AND 32", name="ck_conversations_owner"),
        sa.CheckConstraint("next_sequence >= 1", name="ck_conversations_sequence"),
        sa.Index("ix_conversations_owner", "org_id", "actor_kind", "actor_id", "integration_id", "channel", "created_at", "id"),
        sa.Index("ix_conversations_handoff", "org_id", "handoff_state", "handoff_at",
                 postgresql_where=sa.text("handoff_state IN ('waiting_for_staff', 'staff')")),
        sa.Index("ix_conversations_assigned", "org_id", "assigned_user_id",
                 postgresql_where=sa.text("assigned_user_id IS NOT NULL")),
        sa.Index("ix_conversations_assistant", "org_id", "assistant_id"),
        sa.Index("ix_conversations_activity", "org_id", "updated_at", "id"),
    )
    org_id: Mapped[UUID]
    assistant_id: Mapped[UUID]
    actor_kind: Mapped[str] = mapped_column(sa.String(16))
    actor_id: Mapped[str] = mapped_column(sa.String(255))
    integration_id: Mapped[str] = mapped_column(sa.String(255))
    channel: Mapped[str] = mapped_column(sa.String(32))
    next_sequence: Mapped[int] = mapped_column(sa.BigInteger(), server_default="1")
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    # EXT-03.A: who answers this conversation now; every change bumps the revision and writes an event.
    handoff_state: Mapped[str] = mapped_column(sa.String(24), server_default="bot")
    handoff_revision: Mapped[int] = mapped_column(sa.Integer(), server_default="1")
    handoff_reason: Mapped[Optional[str]] = mapped_column(sa.String(32))
    handoff_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    unanswered_streak: Mapped[int] = mapped_column(sa.Integer(), server_default="0")
    away_notified_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))  # EXT-03.D
    assigned_user_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))  # EXT-03.B


class ConversationHandoffEvent(Entity):
    __tablename__ = "conversation_handoff_events"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("conversation_id", "revision"),
        sa.Index("ix_handoff_events_conversation", "org_id", "conversation_id", "created_at"),
    )
    org_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    from_state: Mapped[str] = mapped_column(sa.String(24))
    to_state: Mapped[str] = mapped_column(sa.String(24))
    reason: Mapped[str] = mapped_column(sa.String(32))
    revision: Mapped[int] = mapped_column(sa.Integer())
    actor_user_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))
    assigned_user_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))


class WidgetConfig(Entity):
    """Public embed configuration; public_id is intentionally not a secret."""
    __tablename__ = "widget_configs"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "assistant_id"),
        sa.ForeignKeyConstraint(["org_id", "assistant_id"], ["assistants.org_id", "assistants.id"]),
        sa.ForeignKeyConstraint(["org_id", "verification_issuer_id"], ["verification_issuers.org_id", "verification_issuers.id"],
                                name="fk_widget_configs_verification_issuer"),
        sa.CheckConstraint("jsonb_typeof(allowed_origins) = 'array'", name="ck_widget_configs_origins"),
        sa.CheckConstraint("jsonb_typeof(theme) = 'object'", name="ck_widget_configs_theme"),
        sa.CheckConstraint("citations IN ('none', 'title', 'page')", name="ck_widget_configs_citations"),
        sa.CheckConstraint("revision >= 1", name="ck_widget_configs_revision"),
        sa.CheckConstraint("daily_message_limit IS NULL OR daily_message_limit BETWEEN 1 AND 1000000",
                           name="ck_widget_configs_daily_messages"),
        sa.CheckConstraint("daily_cost_limit_micro IS NULL OR daily_cost_limit_micro BETWEEN 1 AND 1000000000000",
                           name="ck_widget_configs_daily_cost"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    assistant_id: Mapped[UUID]
    issuer_id: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"))
    public_id: Mapped[str] = mapped_column(sa.String(32), unique=True)
    enabled: Mapped[bool] = mapped_column(server_default=sa.false())
    allowed_origins: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    theme: Mapped[dict] = mapped_column(JSONB)
    citations: Mapped[str] = mapped_column(sa.String(8), server_default="none")
    revision: Mapped[int] = mapped_column(server_default="1")
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    daily_message_limit: Mapped[Optional[int]] = mapped_column(sa.Integer())
    daily_cost_limit_micro: Mapped[Optional[int]] = mapped_column(sa.BigInteger())
    # EXT-09.C: when set, a page may hand the widget a signed assertion from this issuer.
    verification_issuer_id: Mapped[Optional[UUID]]
    bot_check: Mapped[bool] = mapped_column(server_default=sa.false())  # EXT-09.B


class WidgetUsageDay(Base):
    """EXT-09.A: admitted messages and reserved/settled cost per widget per UTC day."""
    __tablename__ = "widget_usage_days"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "widget_id"], ["widget_configs.org_id", "widget_configs.id"]),
        sa.CheckConstraint("messages >= 0", name="ck_widget_usage_days_messages"),
    )
    widget_id: Mapped[UUID] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(sa.Date(), primary_key=True)
    org_id: Mapped[UUID]
    messages: Mapped[int] = mapped_column(sa.BigInteger(), server_default="0")
    cost_micro: Mapped[int] = mapped_column(sa.BigInteger(), server_default="0")


class WidgetSession(Entity):
    """Short-lived guest credential bound to one widget, origin, visitor and conversation."""
    __tablename__ = "widget_sessions"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "widget_id"], ["widget_configs.org_id", "widget_configs.id"]),
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.CheckConstraint("expires_at <= renew_until", name="ck_widget_sessions_expiry"),
        sa.Index("ix_widget_sessions_widget", "org_id", "widget_id", "expires_at"),
        sa.UniqueConstraint("proof_digest", name="uq_widget_sessions_proof"),
        sa.UniqueConstraint("resume_digest", name="uq_widget_sessions_resume"),
    )
    org_id: Mapped[UUID]
    widget_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    visitor_id: Mapped[str] = mapped_column(sa.String(64))
    parent_origin: Mapped[str] = mapped_column(sa.String(300))
    token_digest: Mapped[str] = mapped_column(sa.String(64), unique=True)
    proof_digest: Mapped[Optional[str]] = mapped_column(sa.String(64))  # EXT-09.B single-use bot proof
    resume_digest: Mapped[Optional[str]] = mapped_column(sa.String(64))  # EXT-09.D: reopens this chat on the next page
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    renew_until: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


class Message(Entity):
    __tablename__ = "messages"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
        sa.UniqueConstraint("org_id", "conversation_id", "sequence"),
        sa.CheckConstraint("role IN ('user', 'assistant', 'staff') AND (role = 'staff') = (author_user_id IS NOT NULL)",
                           name="ck_messages_role"),
        sa.CheckConstraint("status IN ('COMPLETED', 'FAILED')", name="ck_messages_status"),
        sa.CheckConstraint("sequence >= 1", name="ck_messages_sequence"),
        sa.CheckConstraint("length(text) BETWEEN 1 AND 200000", name="ck_messages_text"),
        sa.CheckConstraint("jsonb_typeof(sources) = 'array'", name="ck_messages_sources"),
        sa.CheckConstraint("jsonb_typeof(tool_results) = 'array'", name="ck_messages_tool_results"),
        sa.CheckConstraint("outcome IS NULL OR (role = 'assistant' AND outcome IN ('answered', 'not_found', 'handoff', 'tool', 'greeting'))",
                           name="ck_messages_outcome"),
        sa.Index("ix_messages_answers", "org_id", "created_at", postgresql_where=sa.text("role = 'assistant'")),
    )
    org_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    sequence: Mapped[int] = mapped_column(sa.BigInteger())
    role: Mapped[str] = mapped_column(sa.String(16))
    text: Mapped[str]
    author_user_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))  # EXT-03.B staff replies
    sources: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    tool_results: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(sa.String(16), server_default="COMPLETED")
    # EXT-07.B: what happened to the question this answer replies to; NULL = not recorded (older answers).
    outcome: Mapped[Optional[str]] = mapped_column(sa.String(16))


class Assistant(Entity):
    __tablename__ = "assistants"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id", "kb_id"], ["knowledge_bases.org_id", "knowledge_bases.id"]),
        sa.CheckConstraint("status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')", name="ck_assistants_status"),
        sa.CheckConstraint("revision >= 1", name="ck_assistants_revision"),
        sa.CheckConstraint("jsonb_typeof(settings) = 'object'", name="ck_assistants_settings"),
        sa.Index("ix_assistants_org_status_created", "org_id", "status", "created_at", "id"),
        sa.Index("ix_assistants_org_kb", "org_id", "kb_id"),
    )
    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    public_id: Mapped[str] = mapped_column(sa.String(63), unique=True)
    name: Mapped[str] = mapped_column(sa.String(100))
    settings: Mapped[dict] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(server_default="1")
    status: Mapped[str] = mapped_column(server_default="DRAFT")


class Organization(Entity):
    __tablename__ = "organizations"

    name: Mapped[str]
    slug: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(server_default="ACTIVE")


class SupportSettings(Base):
    """EXT-03.D: one row per organization; a missing row means always open with built-in messages."""
    __tablename__ = "support_settings"
    __table_args__ = (
        sa.CheckConstraint("overdue_minutes BETWEEN 1 AND 1440", name="ck_support_settings_overdue"),
        sa.CheckConstraint("revision > 0", name="ck_support_settings_revision"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"), primary_key=True)
    hours_enabled: Mapped[bool] = mapped_column(server_default=sa.false())
    timezone: Mapped[str] = mapped_column(sa.String(64), server_default="UTC")
    weekly: Mapped[dict] = mapped_column(JSONB, server_default=sa.text("'{}'::jsonb"))
    away_message_ar: Mapped[Optional[str]] = mapped_column(sa.String(500))
    away_message_en: Mapped[Optional[str]] = mapped_column(sa.String(500))
    overdue_minutes: Mapped[int] = mapped_column(server_default="15")
    revision: Mapped[int] = mapped_column(server_default="1")
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    updated_by: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))


class StaffPresence(Base):
    __tablename__ = "staff_presence"
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class MessageFeedback(Base):
    """EXT-07.A: a visitor's changeable rating of one assistant answer; details only with a down rating."""
    __tablename__ = "message_feedback"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"], ondelete="CASCADE"),
        sa.CheckConstraint("rating IN ('up', 'down')", name="ck_message_feedback_rating"),
        sa.CheckConstraint("reason IN ('wrong', 'not_answered', 'unclear', 'other')", name="ck_message_feedback_reason"),
        sa.CheckConstraint("rating = 'down' OR (reason IS NULL AND comment IS NULL)", name="ck_message_feedback_details"),
        sa.CheckConstraint("length(comment) BETWEEN 1 AND 300", name="ck_message_feedback_comment"),
        sa.Index("ix_message_feedback_conversation", "org_id", "conversation_id"),
    )
    message_id: Mapped[UUID] = mapped_column(sa.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    org_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    channel: Mapped[str] = mapped_column(sa.String(32))
    rating: Mapped[str] = mapped_column(sa.String(8))
    reason: Mapped[Optional[str]] = mapped_column(sa.String(16))
    comment: Mapped[Optional[str]] = mapped_column(sa.String(300))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class StaffPreference(Base):
    """EXT-03.F: which alerts one staff member wants in one organization; no row means none."""
    __tablename__ = "staff_preferences"
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"), primary_key=True)
    notify_browser: Mapped[bool] = mapped_column(server_default=sa.false())
    notify_sound: Mapped[bool] = mapped_column(server_default=sa.false())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class User(Entity):
    __tablename__ = "users"
    __table_args__ = (
        sa.CheckConstraint("email = lower(email) AND email = btrim(email)", name="ck_users_normalized_email"),
        sa.CheckConstraint("status IN ('ACTIVE', 'DISABLED')", name="ck_users_status"),
    )
    email: Mapped[str] = mapped_column(sa.String(254), unique=True)
    password_hash: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="ACTIVE")


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        sa.CheckConstraint("role IN ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT')", name="ck_memberships_role"),
        sa.Index("ix_memberships_user_id", "user_id"),
    )
    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"), primary_key=True)
    role: Mapped[str]


class MemberInvitation(Entity):
    """EXT-03.G: a one-time link to join a team. EXT-03.H: or to start a company and own it, which is made on joining.
    Like memberships, it is read before a tenant is known."""
    __tablename__ = "member_invitations"
    __table_args__ = (
        sa.CheckConstraint("role IN ('OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT')", name="ck_member_invitations_role"),
        sa.CheckConstraint("(role <> 'OWNER' AND org_id IS NOT NULL AND company_name IS NULL AND company_slug IS NULL AND limits IS NULL)"
            " OR (role = 'OWNER' AND (org_id IS NULL) = (accepted_at IS NULL) AND company_name IS NOT NULL"
            " AND company_slug IS NOT NULL AND limits IS NOT NULL)", name="ck_member_invitations_kind"),
        sa.CheckConstraint("email = lower(email) AND email = btrim(email)", name="ck_member_invitations_normalized_email"),
        sa.CheckConstraint("(accepted_at IS NULL) = (accepted_by IS NULL)", name="ck_member_invitations_accepted"),
        sa.Index("uq_member_invitations_open", "org_id", "email", unique=True, postgresql_where=sa.text("accepted_at IS NULL")),
        sa.Index("uq_member_invitations_company", "company_slug", unique=True, postgresql_where=sa.text("accepted_at IS NULL")),
    )
    org_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("organizations.id"))
    company_name: Mapped[Optional[str]] = mapped_column(sa.String(100))
    company_slug: Mapped[Optional[str]] = mapped_column(sa.String(63))
    limits: Mapped[Optional[dict]] = mapped_column(JSONB)
    email: Mapped[str] = mapped_column(sa.String(254))
    role: Mapped[str] = mapped_column(sa.String(16))
    token_digest: Mapped[str] = mapped_column(sa.String(64), unique=True)
    created_by: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    accepted_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    accepted_by: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("users.id"))


class AuthSession(Entity):
    __tablename__ = "auth_sessions"
    __table_args__ = (sa.Index("ix_auth_sessions_user_id", "user_id"),)
    user_id: Mapped[UUID] = mapped_column(sa.ForeignKey("users.id"))
    access_digest: Mapped[str] = mapped_column(sa.String(64), unique=True)
    refresh_digest: Mapped[str] = mapped_column(sa.String(64), unique=True)
    access_expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    refresh_expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))


class EmbeddingConfig(Entity):
    """Shared model configuration. This schema generation stores 1024-dimensional vectors."""

    __tablename__ = "embedding_configs"
    __table_args__ = (
        sa.CheckConstraint("dimension = 1024", name="ck_embedding_configs_dimension"),
        sa.CheckConstraint(
            "distance IN ('cosine', 'dot', 'euclidean')", name="ck_embedding_configs_distance"
        ),
    )

    provider: Mapped[str]
    model: Mapped[str]
    dimension: Mapped[int]
    distance: Mapped[str]
    preprocessing_version: Mapped[str]
    config_hash: Mapped[str] = mapped_column(unique=True)


class KnowledgeBase(Entity):
    __tablename__ = "knowledge_bases"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "public_id"),
        sa.CheckConstraint("content_epoch >= 0", name="ck_knowledge_bases_epoch"),
        sa.CheckConstraint("status IN ('ACTIVE', 'ARCHIVED')", name="ck_knowledge_bases_status"),
        sa.Index("ix_knowledge_bases_active_config", "active_embedding_config_id"),
    )

    org_id: Mapped[UUID] = mapped_column(sa.ForeignKey("organizations.id"))
    public_id: Mapped[str]
    name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="ACTIVE")
    content_epoch: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    active_embedding_config_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("embedding_configs.id"))


class Document(Entity):
    __tablename__ = "documents"
    __table_args__ = (
        sa.UniqueConstraint("org_id", "kb_id", "id"),
        sa.ForeignKeyConstraint(["org_id", "kb_id"], ["knowledge_bases.org_id", "knowledge_bases.id"]),
        # Insert the document with a null pointer, then activate one of its own versions.
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "id", "active_version_id"],
            [
                "document_versions.org_id",
                "document_versions.kb_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_documents_active_version",
            use_alter=True,
        ),
    )

    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    name: Mapped[str]
    mime: Mapped[str]
    checksum: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="UPLOADED")
    active_version_id: Mapped[Optional[UUID]]


class DocumentVersion(Entity):
    __tablename__ = "document_versions"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "document_id"],
            ["documents.org_id", "documents.kb_id", "documents.id"],
        ),
        sa.UniqueConstraint("document_id", "version_no"),
        sa.UniqueConstraint("org_id", "kb_id", "document_id", "id"),
        sa.CheckConstraint("version_no > 0", name="ck_document_versions_number"),
        sa.CheckConstraint("chunk_size > 0 AND chunk_overlap >= 0 AND chunk_overlap < chunk_size",
                           name="ck_document_versions_chunking"),
    )

    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    document_id: Mapped[UUID]
    version_no: Mapped[int]
    storage_key: Mapped[str]
    checksum: Mapped[str]
    state: Mapped[str] = mapped_column(server_default="UPLOADED")
    embedding_config_id: Mapped[Optional[UUID]] = mapped_column(sa.ForeignKey("embedding_configs.id"))
    chunk_size: Mapped[int] = mapped_column(server_default="800")
    chunk_overlap: Mapped[int] = mapped_column(server_default="100")
    source_name: Mapped[Optional[str]]



class WrittenAnswer(Base):
    """EXT-07.D: text that staff wrote for a question without an answer; the document holds it as knowledge."""
    __tablename__ = "written_answers"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "kb_id", "document_id"],
                                ["documents.org_id", "documents.kb_id", "documents.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("org_id", "kb_id", "question_digest", name="uq_written_answers_question"),
    )
    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    question_digest: Mapped[str] = mapped_column(sa.String(64))  # of the customer's own words
    question: Mapped[str] = mapped_column(sa.String(500))
    answer: Mapped[str] = mapped_column(sa.String(2000))


class Chunk(Entity):
    __tablename__ = "chunks"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "document_id", "version_id"],
            [
                "document_versions.org_id",
                "document_versions.kb_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
        ),
        sa.UniqueConstraint("version_id", "chunk_order"),
        sa.UniqueConstraint("org_id", "kb_id", "id"),
        sa.CheckConstraint("chunk_order > 0", name="ck_chunks_order"),
        sa.CheckConstraint("jsonb_typeof(metadata) = 'object'", name="ck_chunks_metadata"),
        sa.Index("ix_chunks_scope_version", "org_id", "kb_id", "document_id", "version_id"),
    )

    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    document_id: Mapped[UUID]
    version_id: Mapped[UUID]
    chunk_order: Mapped[int]
    text: Mapped[str] = mapped_column(sa.Text)
    chunk_metadata: Mapped[dict] = mapped_column("metadata", JSONB, server_default=sa.text("'{}'::jsonb"))


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "chunk_id"], ["chunks.org_id", "chunks.kb_id", "chunks.id"]
        ),
        sa.Index("ix_embeddings_scope", "org_id", "kb_id", "embedding_config_id"),
        sa.Index("ix_embeddings_config", "embedding_config_id"),
    )

    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    chunk_id: Mapped[UUID] = mapped_column(primary_key=True)
    embedding_config_id: Mapped[UUID] = mapped_column(sa.ForeignKey("embedding_configs.id"), primary_key=True)
    embedding: Mapped[Sequence[float]] = mapped_column(Vector(1024))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class LegacyIdMap(Base):
    """Immutable source identity and checksum for resumable imports."""

    __tablename__ = "legacy_id_map"
    __table_args__ = (
        sa.UniqueConstraint("source_entity", "target_uuid"),
        sa.CheckConstraint("checksum ~ '^[0-9a-fA-F]{64}$'", name="ck_legacy_id_map_checksum"),
    )

    source_system: Mapped[str] = mapped_column(primary_key=True)
    source_entity: Mapped[str] = mapped_column(primary_key=True)
    legacy_id: Mapped[str] = mapped_column(primary_key=True)
    target_uuid: Mapped[UUID]
    checksum: Mapped[str]


class IngestionJob(Entity):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["org_id", "kb_id", "document_id", "version_id"],
            ["document_versions.org_id", "document_versions.kb_id",
             "document_versions.document_id", "document_versions.id"],
        ),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "idempotency_key"),
        sa.UniqueConstraint("version_id", "job_type"),
        sa.CheckConstraint("state IN ('QUEUED','PROCESSING','RETRY_WAIT','COMPLETED','FAILED','CANCELLED')",
                           name="ck_ingestion_jobs_state"),
        sa.CheckConstraint("attempts >= 0", name="ck_ingestion_jobs_attempts"),
        sa.CheckConstraint("job_type IN ('INGEST','DELETE')", name="ck_ingestion_jobs_type"),
        sa.Index("ix_ingestion_jobs_due", "state", "next_attempt_at", "lease_until"),
    )
    org_id: Mapped[UUID]
    kb_id: Mapped[UUID]
    document_id: Mapped[UUID]
    version_id: Mapped[UUID]
    idempotency_key: Mapped[str]
    job_type: Mapped[str] = mapped_column(server_default="INGEST")
    state: Mapped[str] = mapped_column(server_default="QUEUED")
    attempts: Mapped[int] = mapped_column(server_default="0")
    error_code: Mapped[Optional[str]]
    next_attempt_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    lease_until: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    lease_token: Mapped[Optional[UUID]]


class OutboxEvent(Entity):
    __tablename__ = "outbox_events"
    __table_args__ = (
        sa.ForeignKeyConstraint(["org_id", "job_id"], ["ingestion_jobs.org_id", "ingestion_jobs.id"]),
        sa.UniqueConstraint("job_id"),
        sa.CheckConstraint("attempts >= 0", name="ck_outbox_events_attempts"),
        sa.CheckConstraint("event_type = 'ingest_document'", name="ck_outbox_events_type"),
        sa.Index("ix_outbox_events_due", "available_at", "lease_until"),
    )
    org_id: Mapped[UUID]
    job_id: Mapped[UUID]
    event_type: Mapped[str] = mapped_column(server_default="ingest_document")
    attempts: Mapped[int] = mapped_column(server_default="0")
    available_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    lease_until: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True))
    lease_token: Mapped[Optional[UUID]]
    error_code: Mapped[Optional[str]]
