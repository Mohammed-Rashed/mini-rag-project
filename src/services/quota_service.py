"""SQL-authoritative budgets/replay; control Redis is mandatory before expensive work."""
import hashlib
import hmac
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4
from fastapi import HTTPException
from sqlalchemy import func, select, update, null
from sqlalchemy.dialects.postgresql import insert
from db.tenant import bind_tenant
from models.relational import UsagePolicy, UsageBucket, IdempotencyRecord, UsageEvent, WidgetConfig, WidgetUsageDay
from services.usage_policy import UsageLimits
from stores.cache.QuotaRedis import QuotaRedis


class QuotaError(HTTPException):
    def __init__(self, status, code):
        super().__init__(status, code, headers={"Retry-After":"60"} if status == 429 else None)
        self.code = code


def now():
    return datetime.now(timezone.utc)


async def scoped(session, org_id):
    await bind_tenant(session, SimpleNamespace(org_id=org_id))


async def database_now(session):
    return await session.scalar(select(func.clock_timestamp()))


class UsageTicket:
    def __init__(self, service, record, replay=None):
        self.service, self.id, self.org_id = service, record.id, record.org_id
        self.context, self.replay = dict(record.context), replay
        self.completed = replay is not None

    async def finish(self, reply, *, session=None):
        if self.completed:
            return
        if session is not None:
            await self.service.finish(session, self.org_id, self.id, reply)
        else:
            async with self.service.sessions.begin() as owned:
                await scoped(owned, self.org_id)
                await self.service.finish(owned, self.org_id, self.id, reply)
            self.completed = True

    async def fail(self, status=503, code="unavailable"):
        await self.finish({"status":status,"headers":{"Cache-Control":"no-store"},"body":{
            "error":{"code":code,"message":code.replace("_"," "),"request_id":str(self.id)}}})


class QuotaService:
    def __init__(self, sessions, settings, *, control=None):
        if (not getattr(settings,"USAGE_ENFORCEMENT_ENABLED",False)
                or not getattr(settings,"USAGE_HMAC_KEY",None)
                or not getattr(settings,"REDIS_CONTROL_URL",None)):
            raise QuotaError(503,"usage_not_configured")
        self.sessions, self.settings = sessions, settings
        lease=getattr(settings,"USAGE_LEASE_SECONDS",600)
        if max(getattr(settings,"LLM_TIMEOUT_SECONDS",60),getattr(settings,"RAG_TIMEOUT_SECONDS",90))>=lease-60:
            raise QuotaError(503,"invalid_usage_deadline")
        self.control = control or QuotaRedis(settings)
        self.owns_control = control is None

    async def close(self):
        if self.owns_control:
            await self.control.close()

    def fingerprint(self, value):
        body = json.dumps(value,sort_keys=True,separators=(",",":"),default=str).encode()
        return hmac.new(self.settings.USAGE_HMAC_KEY.get_secret_value().encode(),body,"sha256").hexdigest()

    async def policy(self, session, org_id):
        value = await session.scalar(select(UsagePolicy).where(UsagePolicy.org_id==org_id).with_for_update())
        if value is None:
            raise QuotaError(503,"usage_not_configured")
        binding=hashlib.sha256(self.settings.USAGE_HMAC_KEY.get_secret_value().encode()).hexdigest()
        if value.hmac_binding is None:
            value.hmac_binding=binding
        elif value.hmac_binding!=binding:
            raise QuotaError(503,"usage_key_changed")
        return value

    async def recover(self, session, org_id):
        expired = list(await session.scalars(select(IdempotencyRecord).where(
            IdempotencyRecord.org_id==org_id,IdempotencyRecord.state=="PENDING",IdempotencyRecord.lease_until<=func.clock_timestamp())))
        for record in expired:
            await self.finish(session,org_id,record.id,{"status":503,"headers":{"Cache-Control":"no-store"},
                "body":{"error":{"code":"request_interrupted","message":"request interrupted","request_id":str(record.id)}}}, policy_locked=True)
        await session.execute(update(IdempotencyRecord).where(IdempotencyRecord.org_id==org_id,
            IdempotencyRecord.state!="PENDING",IdempotencyRecord.expires_at<=func.clock_timestamp()).values(response=null()))
        return len(expired)

    async def widget_day(self, session, org_id, widget_id, timestamp, limits):
        """EXT-09.A: lock today's (UTC) counter for this widget and check its caps before any work.

        Runs inside the reservation transaction, after the org policy row lock, so concurrent
        reservations for one org (and therefore one widget) are serialized. Pending reservations
        count at their reserved maximum cost, exactly like the org bucket."""
        caps = (await session.execute(select(WidgetConfig.daily_message_limit, WidgetConfig.daily_cost_limit_micro)
            .where(WidgetConfig.org_id==org_id,WidgetConfig.id==widget_id))).one_or_none()
        if caps is None:
            raise QuotaError(401,"widget_session_invalid")
        day = timestamp.astimezone(timezone.utc).date()
        await session.execute(insert(WidgetUsageDay).values(org_id=org_id,widget_id=widget_id,day=day)
            .on_conflict_do_nothing(index_elements=["widget_id","day"]))
        row = await session.scalar(select(WidgetUsageDay).where(WidgetUsageDay.widget_id==widget_id,
            WidgetUsageDay.day==day).with_for_update())
        messages, cost = caps
        if (messages is not None and row.messages+1>messages) or (
                cost is not None and row.cost_micro+limits.max_request_cost_micro>cost):
            raise QuotaError(429,"widget_daily_limit")
        return row

    async def reserve(self, org_id, actor, route, key, payload, stamp, *, rate_scope=None, widget_id=None):
        actor_hash, key_hash, payload_hash = map(self.fingerprint,(actor,key,payload))
        rate_hash=self.fingerprint(actor if rate_scope is None else rate_scope)
        # Commit recovery independently: a subsequent rejected admission must not undo it.
        async with self.sessions.begin() as recovery:
            await scoped(recovery,org_id)
            await self.policy(recovery,org_id)
            await self.recover(recovery,org_id)
        async with self.sessions.begin() as session:
            await scoped(session,org_id)
            policy = await self.policy(session,org_id)
            existing = await session.scalar(select(IdempotencyRecord).where(IdempotencyRecord.org_id==org_id,
                IdempotencyRecord.actor_scope==actor_hash,IdempotencyRecord.route==route,IdempotencyRecord.key_digest==key_hash))
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise QuotaError(409,"idempotency_conflict")
                if existing.context["stamp"] != stamp:
                    raise QuotaError(409,"replay_context_changed")
                if existing.state == "PENDING":
                    raise QuotaError(409,"request_pending")
                if existing.expires_at <= await database_now(session) or existing.response is None:
                    raise QuotaError(409,"replay_expired")
                ticket = UsageTicket(self,existing,existing.response)
            else:
                limits = UsageLimits.model_validate(policy.limits)
                if not limits.enabled:
                    raise QuotaError(429,"quota_disabled")
                timestamp = await database_now(session)
                start = datetime.fromtimestamp(int(timestamp.timestamp())//limits.period_seconds*limits.period_seconds,timezone.utc)
                await session.execute(insert(UsageBucket).values(org_id=org_id,period_start=start)
                    .on_conflict_do_nothing(index_elements=["org_id","period_start"]))
                bucket = await session.get(UsageBucket,(org_id,start))
                pending = await session.scalar(select(func.count()).select_from(IdempotencyRecord).where(
                    IdempotencyRecord.org_id==org_id,IdempotencyRecord.state=="PENDING"))
                recent = select(IdempotencyRecord).where(IdempotencyRecord.org_id==org_id,
                    IdempotencyRecord.created_at>=timestamp-timedelta(seconds=60))
                rate = await session.scalar(select(func.count()).select_from(recent.subquery()))
                actor_rate = await session.scalar(select(func.count()).select_from(recent.where(
                    IdempotencyRecord.context["rate_scope"].astext==rate_hash).subquery()))
                # Widget caps are checked before the org counters so a refused widget message spends nothing.
                widget_day = await self.widget_day(session,org_id,widget_id,timestamp,limits) if widget_id is not None else None
                try:
                    result = await self.control.reserve(org_id,[bucket.requests,bucket.tokens,bucket.cost_micro,pending,rate,actor_rate],limits)
                except Exception:
                    raise QuotaError(503,"quota_unavailable") from None
                if type(result) is not int or result not in range(7):
                    raise QuotaError(503,"quota_unavailable")
                if result:
                    raise QuotaError(429,"rate_limited" if result in (5,6) else "concurrency_limited" if result==4 else "quota_exceeded")
                bucket.requests += 1
                bucket.tokens += limits.max_request_tokens
                bucket.cost_micro += limits.max_request_cost_micro
                context={"stamp":stamp,"pricing":limits.pricing.model_dump(),"rate_scope":rate_hash}
                if widget_day is not None:
                    widget_day.messages += 1
                    widget_day.cost_micro += limits.max_request_cost_micro
                    context["widget_budget"]={"widget_id":str(widget_id),"day":widget_day.day.isoformat()}
                record = IdempotencyRecord(id=uuid4(),created_at=timestamp,org_id=org_id,actor_scope=actor_hash,route=route,
                    key_digest=key_hash,payload_hash=payload_hash,period_start=start,
                    lease_until=timestamp+timedelta(seconds=getattr(self.settings,"USAGE_LEASE_SECONDS",600)),
                    expires_at=timestamp+timedelta(seconds=getattr(self.settings,"USAGE_REPLAY_SECONDS",86400)),
                    reserved_tokens=limits.max_request_tokens,reserved_cost_micro=limits.max_request_cost_micro,
                    context=context)
                session.add(record)
                await session.flush()
                ticket = UsageTicket(self,record)
        return ticket

    async def finish(self, session, org_id, request_id, reply, *, policy_locked=False):
        if not policy_locked:
            await self.policy(session,org_id)
        record = await session.scalar(select(IdempotencyRecord).where(IdempotencyRecord.org_id==org_id,
            IdempotencyRecord.id==request_id).with_for_update())
        if record is None or record.state != "PENDING":
            raise QuotaError(409,"request_not_pending")
        if reply["status"]<400 and record.lease_until<=await database_now(session):
            raise QuotaError(409,"request_expired")
        events = list(await session.scalars(select(UsageEvent).where(UsageEvent.org_id==org_id,UsageEvent.request_id==request_id)))
        for event in events:
            if event.status=="STARTED":
                event.status="UNKNOWN"
        tokens, cost = sum(e.accounted_tokens for e in events), sum(e.estimated_cost_micro for e in events)
        bucket = await session.get(UsageBucket,(org_id,record.period_start))
        bucket.tokens += tokens-record.reserved_tokens
        bucket.cost_micro += cost-record.reserved_cost_micro
        budget = record.context.get("widget_budget")
        if budget:
            # Settle the widget day the request was admitted on (like period_start for the org bucket).
            day = await session.scalar(select(WidgetUsageDay).where(WidgetUsageDay.widget_id==UUID(budget["widget_id"]),
                WidgetUsageDay.day==date.fromisoformat(budget["day"])).with_for_update())
            if day is not None:
                day.cost_micro += cost-record.reserved_cost_micro
        record.response = reply
        record.state = "COMPLETED" if reply["status"]<400 else "FAILED"
        if tokens>record.reserved_tokens or cost>record.reserved_cost_micro:
            policy = await session.get(UsagePolicy,org_id)
            policy.limits={**policy.limits,"enabled":False}
