"""Server-derived identity namespaces; never construct these from public request bodies."""
from dataclasses import dataclass
from uuid import UUID
from db.tenant import bind_tenant
from sqlalchemy import text


@dataclass(frozen=True)
class ConversationScope:
    org_id: UUID
    actor_kind: str
    actor_id: str
    integration_id: str
    channel: str

    def __post_init__(self):
        if not isinstance(self.org_id, UUID) or self.actor_kind not in ("USER", "EXTERNAL", "VISITOR"):
            raise ValueError("Invalid conversation scope")
        for value, limit in ((self.actor_id, 255), (self.integration_id, 255), (self.channel, 32)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
                raise ValueError("Invalid conversation scope")

    @classmethod
    def dashboard(cls, tenant):
        return cls(tenant.org_id, "USER", str(tenant.user_id), "dashboard", "dashboard")


async def bind_conversation(session, tenant, scope):
    if scope.org_id != tenant.org_id or (scope.actor_kind == "USER" and scope.actor_id != str(tenant.user_id)):
        raise ValueError("Conversation scope does not match authenticated identity")
    await bind_tenant(session, tenant)
    for name in ("actor_kind", "actor_id", "integration_id", "channel"):
        await session.execute(text("SELECT set_config(:name, :value, true)"),
                              {"name": "mini_rag." + name, "value": getattr(scope, name)})
