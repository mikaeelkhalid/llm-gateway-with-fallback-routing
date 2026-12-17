import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

# Redis runs the script atomically so concurrent requests share one bucket.
TOKEN_BUCKET = """
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local bucket = redis.call('HMGET', KEYS[1], 'tokens', 'updated')
local capacity = tonumber(ARGV[1])
local interval = tonumber(ARGV[2])
local tokens = tonumber(bucket[1]) or capacity
local updated = tonumber(bucket[2]) or now
now = math.max(now, updated)
tokens = math.min(capacity, tokens + (now - updated) / interval)
local wait = 0
if tokens >= 1 then
    tokens = tokens - 1
else
    wait = math.ceil((1 - tokens) * interval / 1000)
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated', now)
redis.call('PEXPIRE', KEYS[1], capacity * interval)
return wait
"""

CAPACITY = 5
REFILL_INTERVAL_MS = 12_000


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with Redis.from_url(
        os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
        socket_connect_timeout=2,
        socket_timeout=2,
    ) as redis:
        app.state.redis = redis
        yield


async def check_rate_limit(request: Request, team: str) -> None:
    try:
        wait = await request.app.state.redis.eval(
            TOKEN_BUCKET, 1, f"llm-gateway:rate:{team}", CAPACITY, REFILL_INTERVAL_MS
        )
    except RedisError as exc:
        raise HTTPException(503, "Rate limiter is unavailable") from exc

    if wait:
        raise HTTPException(429, "Team rate limit exceeded", headers={"Retry-After": str(wait)})
