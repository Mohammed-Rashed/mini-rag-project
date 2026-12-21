"""Persist a call before invocation; unknown usage stays null and is charged conservatively."""
import asyncio
import inspect
import json
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4
from sqlalchemy import select
from langchain_core.embeddings import Embeddings
from models.relational import IdempotencyRecord, UsageEvent, UsagePolicy
from services.quota_service import QuotaError, scoped, database_now
from services.provider_budget import budgeted_call


def counts(usage, kind):
    values = [usage.get(k) for k in ("prompt_tokens","completion_tokens","total_tokens")]
    values = [v if type(v) is int and v>=0 else None for v in values]
    inp,out,total=values
    if kind!="generation":
        inp=inp if inp is not None else total
        out=0
    if total is None and inp is not None and out is not None:
        total=inp+out
    return inp,out,total


def price(tokens, rate):
    return (tokens*rate+999999)//1000000


class UsageMeter:
    def __init__(self,ticket):
        self.ticket=ticket

    async def invoke(self,kind,provider,model,input_size,output_cap,call,*,fixed_cost_micro=None):
        service=self.ticket.service
        prices=self.ticket.context["pricing"]
        prefix="generation" if kind=="generation" else "embedding"
        tool=kind=="tool"
        if tool and (type(fixed_cost_micro) is not int or not 0<=fixed_cost_micro<=1000000):
            raise QuotaError(503,"tool_pricing_unavailable")
        if not tool and (provider!=prices[prefix+"_provider"] or model!=prices[prefix+"_model"]):
            raise QuotaError(503,"pricing_model_mismatch")
        input_cap=input_size+2048
        token_cap=input_cap+output_cap
        rate_in=prices["input_per_million_micro"] if kind=="generation" else prices["embedding_per_million_micro"]
        rate_out=prices["output_per_million_micro"] if kind=="generation" else 0
        cost_cap=price(input_cap,rate_in)+price(output_cap,rate_out)
        if tool:
            token_cap,cost_cap=0,fixed_cost_micro
        async with service.sessions.begin() as session:
            await scoped(session,self.ticket.org_id)
            policy=await service.policy(session,self.ticket.org_id)
            if not policy.limits["enabled"]:
                raise QuotaError(429,"quota_disabled")
            record=await session.scalar(select(IdempotencyRecord).where(IdempotencyRecord.id==self.ticket.id,
                IdempotencyRecord.org_id==self.ticket.org_id).with_for_update())
            if record.state!="PENDING" or record.lease_until<=await database_now(session):
                raise QuotaError(409,"request_expired")
            prior=list(await session.scalars(select(UsageEvent).where(UsageEvent.org_id==self.ticket.org_id,UsageEvent.request_id==record.id)))
            if tool and any(event.kind=="tool" for event in prior):
                raise QuotaError(409,"tool_already_attempted")
            if sum(e.accounted_tokens for e in prior)+token_cap>record.reserved_tokens or sum(e.estimated_cost_micro for e in prior)+cost_cap>record.reserved_cost_micro:
                raise QuotaError(429,"request_budget_exceeded")
            try:
                await service.control.touch()
            except Exception:
                raise QuotaError(503,"quota_unavailable") from None
            event=UsageEvent(id=uuid4(),org_id=self.ticket.org_id,request_id=record.id,provider_call_id=uuid4(),
                provider=provider,model=model,kind=kind,accounted_tokens=token_cap,estimated_cost_micro=cost_cap)
            session.add(event)
            event_id=event.id
        start=perf_counter()
        usage={"prompt_tokens":0,"completion_tokens":0,"total_tokens":0} if tool else {}
        status="SUCCEEDED"
        context_token=budgeted_call.set(True)
        try:
            result=await call(usage)
            return result
        except BaseException as error:
            usage.update(getattr(error,"usage",{}) or {})
            status="UNKNOWN" if isinstance(error,asyncio.CancelledError) else "FAILED"
            raise
        finally:
            budgeted_call.reset(context_token)
            async def finish():
                async with service.sessions.begin() as session:
                    await scoped(session,self.ticket.org_id)
                    await service.policy(session,self.ticket.org_id)
                    record=await session.scalar(select(IdempotencyRecord).where(IdempotencyRecord.id==self.ticket.id,
                        IdempotencyRecord.org_id==self.ticket.org_id).with_for_update())
                    stored=await session.get(UsageEvent,event_id)
                    inp,out,total=counts(usage,kind)
                    late=record.state!="PENDING"
                    stored.input_tokens,stored.output_tokens,stored.total_tokens=inp,out,total
                    stored.latency_ms=(perf_counter()-start)*1000
                    stored.status="LATE" if late else status
                    if not late:
                        known=[value for value in (total,inp+out if inp is not None and out is not None else None) if value is not None]
                        stored.accounted_tokens=max(known) if known else token_cap
                        consistent=inp is not None and out is not None and total==inp+out
                        stored.estimated_cost_micro=(price(inp,rate_in)+price(out,rate_out)) if consistent else cost_cap
                        if tool:
                            stored.estimated_cost_micro=cost_cap
                        exceeded=(stored.accounted_tokens>token_cap or stored.estimated_cost_micro>cost_cap
                            or (inp is not None and inp>input_cap) or (out is not None and out>output_cap))
                        if exceeded:
                            policy=await session.get(UsagePolicy,self.ticket.org_id)
                            policy.limits={**policy.limits,"enabled":False}
                        return exceeded
                    return False
            if await asyncio.shield(finish()):
                raise QuotaError(503,"provider_usage_exceeded_reservation")


@dataclass(frozen=True)
class MeteredEmbeddings(Embeddings):
    delegate: object
    meter: UsageMeter
    backend: str
    model_name: str
    dimensions: int | None

    def embed_query(self,text):
        raise NotImplementedError("Metered providers require async invocation")

    def embed_documents(self,texts):
        raise NotImplementedError("Metered providers require async invocation")

    async def _call(self,texts,query):
        method=self.delegate.aembed_query if query else self.delegate.aembed_documents
        async def call(usage):
            kwargs={"usage":usage} if "usage" in inspect.signature(method).parameters else {}
            return await method(texts[0] if query else texts,**kwargs)
        return await self.meter.invoke("query_embedding" if query else "document_embedding",self.backend,self.model_name,
            sum(len(s.encode()) for s in texts),0,call)

    async def aembed_query(self,text):
        return await self._call([text],True)

    async def aembed_documents(self,texts):
        return await self._call(texts,False)


class MeteredChat:
    def __init__(self,delegate,meter,settings):
        self.delegate,self.meter,self.settings=delegate,meter,settings

    async def ainvoke(self,messages,**kwargs):
        output=self.settings.GENERATION_DEFAULT_MAX_TOKENS
        if type(output) is not int or not 1<=output<=1000000:
            raise QuotaError(503,"invalid_output_budget")
        size=sum(len(m.content.encode())+512 for m in messages)+len(json.dumps(kwargs.get("json_schema",{})).encode())
        async def call(usage):
            result=await self.delegate.ainvoke(messages,**{**kwargs,"max_tokens":output})
            usage.update(result.response_metadata.get("token_usage",{}))
            return result
        return await self.meter.invoke("generation",self.settings.GENERATION_BACKEND,
            self.settings.GENERATION_MODEL_ID,size,output,call)

    async def ainvoke_tools(self,messages,**kwargs):
        output=self.settings.GENERATION_DEFAULT_MAX_TOKENS
        if type(output) is not int or not 1<=output<=1000000:
            raise QuotaError(503,"invalid_output_budget")
        # Include native call IDs/arguments/tool-result messages and schema overhead.
        size=sum(len(json.dumps(m.dict(),ensure_ascii=False).encode())+512 for m in messages)+len(json.dumps(kwargs.get("tools",[])).encode())
        async def call(usage):
            result=await self.delegate.ainvoke_tools(messages,**{**kwargs,"max_tokens":output})
            usage.update(result.response_metadata.get("token_usage",{}))
            return result
        return await self.meter.invoke("generation",self.settings.GENERATION_BACKEND,self.settings.GENERATION_MODEL_ID,size,output,call)
