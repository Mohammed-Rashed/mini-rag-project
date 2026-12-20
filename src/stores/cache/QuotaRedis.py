"""Non-evictable control Redis. SQL baselines make loss/restart unable to reset budgets."""
import asyncio
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

RESERVE = """
local used = {tonumber(ARGV[1]),tonumber(ARGV[2]),tonumber(ARGV[3]),tonumber(ARGV[4]),tonumber(ARGV[5]),tonumber(ARGV[6])}
local delta = {1,tonumber(ARGV[13]),tonumber(ARGV[14]),1,1,1}
for i=1,6 do if used[i]+delta[i] > tonumber(ARGV[i+6]) then return i end end
redis.call('HSET',KEYS[1],'requests',used[1]+1,'tokens',used[2]+delta[2],'cost',used[3]+delta[3],'active',used[4]+1)
redis.call('EXPIRE',KEYS[1],tonumber(ARGV[15])+3600)
return 0
"""

HIT = """
local n = redis.call('INCR',KEYS[1])
if n == 1 then redis.call('EXPIRE',KEYS[1],tonumber(ARGV[1])) end
return n
"""


class QuotaRedis:
    def __init__(self, settings):
        self.client = Redis.from_url(settings.REDIS_CONTROL_URL.get_secret_value(), max_connections=1,
            socket_connect_timeout=.5, socket_timeout=.5, retry=Retry(NoBackoff(),0), decode_responses=False)

    async def verify(self):
        policy=await asyncio.wait_for(self.client.config_get("maxmemory-policy"),1)
        if policy.get("maxmemory-policy",policy.get(b"maxmemory-policy")) not in ("noeviction",b"noeviction"):
            raise ValueError("Quota Redis must use noeviction")

    async def reserve(self, org_id, used, limits):
        await self.verify()
        args = [*used, limits.request_limit, limits.token_limit, limits.cost_limit_micro,
            limits.concurrency_limit, limits.rate_limit, limits.actor_rate_limit,
            limits.max_request_tokens, limits.max_request_cost_micro, limits.period_seconds]
        return await asyncio.wait_for(self.client.eval(RESERVE,1,f"mr:v1:quota:{org_id}",*args),1)

    async def hit(self, key, window):
        """Fixed-window counter for cheap guest admission limits; returns the new count."""
        await self.verify()
        return await asyncio.wait_for(self.client.eval(HIT,1,key,int(window)),1)

    async def touch(self):
        await self.verify()
        await asyncio.wait_for(self.client.ping(),1)

    async def close(self):
        await self.client.aclose()
