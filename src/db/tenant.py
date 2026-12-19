"""Transaction-local PostgreSQL role and scope for authenticated tenant queries."""
from sqlalchemy import text


async def bind_tenant(session, tenant):
    # The role is fixed. The selected UUID has already been checked against membership.
    # Both the role and GUC disappear on commit/rollback, including pooled connections.
    await session.execute(text("SET LOCAL ROLE mini_rag_tenant"))
    await session.execute(text("SELECT set_config('mini_rag.org_id', :org_id, true)"),
                          {"org_id": str(tenant.org_id)})
