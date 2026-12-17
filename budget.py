from uuid import uuid4

from fastapi import HTTPException, Request
from redis.exceptions import RedisError

DAILY_TOKEN_BUDGET = 5_000
MAX_OUTPUT_TOKENS = 256

# Redis time defines the UTC day for all gateway processes.
RESERVE = """
local day = math.floor(tonumber(redis.call('TIME')[1]) / 86400)
local field = tostring(day)
local used = tonumber(redis.call('HGET', KEYS[1], field)) or 0
local amount = tonumber(ARGV[1])
if used + amount > tonumber(ARGV[2]) then return -1 end
for _, old in ipairs(redis.call('HKEYS', KEYS[1])) do
    if tonumber(old) < day - 1 then redis.call('HDEL', KEYS[1], old) end
end
redis.call('HINCRBY', KEYS[1], field, amount)
redis.call('HSET', KEYS[2], 'day', field)
redis.call('EXPIRE', KEYS[2], 86400)
redis.call('EXPIRE', KEYS[1], 172800)
return day
"""

SETTLE = """
local day = redis.call('HGET', KEYS[2], 'day')
if day then
    redis.call('DEL', KEYS[2])
    if redis.call('HEXISTS', KEYS[1], day) == 1 then
        redis.call('HINCRBY', KEYS[1], day, ARGV[1])
    end
end
"""


async def reserve_tokens(request: Request, team: str) -> tuple[str, str]:
    budget = f"llm-gateway:budget:{{{team}}}"
    reservation = f"{budget}:{uuid4().hex}"
    try:
        day = await request.app.state.redis.eval(
            RESERVE, 2, budget, reservation, MAX_OUTPUT_TOKENS, DAILY_TOKEN_BUDGET
        )
    except RedisError as exc:
        raise HTTPException(503, "Team budget is unavailable") from exc
    if day == -1:
        raise HTTPException(429, "Team daily output token budget exceeded")
    return budget, reservation


async def settle_tokens(request: Request, keys: tuple[str, str], used: object) -> None:
    if type(used) is not int or used < 0:
        return
    try:
        await request.app.state.redis.eval(SETTLE, 2, *keys, used - MAX_OUTPUT_TOKENS)
    except RedisError:
        # The reserved amount remains charged if reconciliation is unavailable.
        return
