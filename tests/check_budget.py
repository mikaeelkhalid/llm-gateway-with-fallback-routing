"""Verify team token reservations and refunds against live Redis."""

import asyncio
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request

from budget import DAILY_TOKEN_BUDGET, MAX_OUTPUT_TOKENS, reserve_tokens, settle_tokens
from rate_limit import lifespan


async def check_budget() -> None:
    team = f"smoke-budget-{uuid4().hex}"
    budget_key = f"llm-gateway:budget:{{{team}}}"
    cleanup_keys = [budget_key]
    app = FastAPI()
    request = Request({"type": "http", "app": app})
    capacity = DAILY_TOKEN_BUDGET // MAX_OUTPUT_TOKENS

    async def attempt():
        try:
            reservation = await reserve_tokens(request, team)
        except HTTPException as exc:
            if exc.status_code != 429:
                raise
            return None
        cleanup_keys.append(reservation[1])
        return reservation

    async with lifespan(app):
        try:
            results = await asyncio.gather(
                *(attempt() for _ in range(capacity + 1)), return_exceptions=True
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            reservations = [result for result in results if result is not None]
            assert len(reservations) == capacity, results
            assert results.count(None) == 1, results

            first = reservations[0]
            redis = app.state.redis
            day = await redis.hget(first[1], "day")
            assert day is not None
            before = int(await redis.hget(budget_key, day))
            await settle_tokens(request, first, 1)
            await settle_tokens(request, first, 1)
            assert int(await redis.hget(budget_key, day)) == before - (MAX_OUTPUT_TOKENS - 1)
            assert await attempt() is not None
        finally:
            await app.state.redis.delete(*cleanup_keys)

    print("PASS: Budget blocked an extra reservation and refunded unused tokens exactly once.")


if __name__ == "__main__":
    asyncio.run(check_budget())
