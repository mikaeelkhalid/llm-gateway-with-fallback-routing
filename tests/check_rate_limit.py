"""Verify concurrent rate limiting and team isolation against live Redis."""

import asyncio
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request

from rate_limit import CAPACITY, check_rate_limit, lifespan


async def check_rate_limit_isolation() -> None:
    suffix = uuid4().hex
    first_team = f"smoke-first-{suffix}"
    second_team = f"smoke-second-{suffix}"
    app = FastAPI()
    request = Request({"type": "http", "app": app})

    async def attempt(team: str) -> int:
        try:
            await check_rate_limit(request, team)
        except HTTPException as exc:
            if exc.status_code != 429:
                raise
            assert exc.headers and int(exc.headers["Retry-After"]) > 0
            return 429
        return 200

    async with lifespan(app):
        try:
            results = await asyncio.gather(
                *(attempt(first_team) for _ in range(CAPACITY + 1))
            )
            assert results.count(200) == CAPACITY, results
            assert results.count(429) == 1, results
            assert await attempt(second_team) == 200
        finally:
            await app.state.redis.delete(
                f"llm-gateway:rate:{first_team}", f"llm-gateway:rate:{second_team}"
            )

    print(f"PASS: First team used {CAPACITY} slots and hit 429. Second team still has capacity.")


if __name__ == "__main__":
    asyncio.run(check_rate_limit_isolation())
