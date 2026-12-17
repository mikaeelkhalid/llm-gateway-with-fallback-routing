import os
from secrets import compare_digest
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from budget import MAX_OUTPUT_TOKENS, reserve_tokens, settle_tokens
from rate_limit import check_rate_limit, lifespan

app = FastAPI(title="LLM Gateway", lifespan=lifespan)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
MODELS = ("qwen2.5:latest", "gemma3:latest")
bearer = HTTPBearer(auto_error=False)


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def authenticate_team(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    teams = {
        "engineering": os.getenv("GATEWAY_ENGINEERING_KEY"),
        "research": os.getenv("GATEWAY_RESEARCH_KEY"),
    }
    configured = {team: key for team, key in teams.items() if key}
    if not configured or len(set(configured.values())) != len(configured):
        raise HTTPException(503, "Gateway team authentication is not configured correctly")

    if credentials:
        for team, key in configured.items():
            if compare_digest(credentials.credentials.encode(), key.encode()):
                return team

    raise HTTPException(401, "A valid team API key is required", headers={"WWW-Authenticate": "Bearer"})


@app.post("/v1/generate")
async def generate(
    payload: GenerateRequest,
    request: Request,
    team: Annotated[str, Depends(authenticate_team)],
) -> dict[str, str]:
    await check_rate_limit(request, team)
    async with httpx.AsyncClient(timeout=60.0) as client:
        for model in MODELS:
            reservation = await reserve_tokens(request, team)
            try:
                response = await client.post(
                    OLLAMA_URL,
                    json={
                        "model": model,
                        "prompt": payload.prompt,
                        "stream": False,
                        "options": {"num_predict": MAX_OUTPUT_TOKENS},
                    },
                )
                response.raise_for_status()
            except httpx.TimeoutException:
                failure = HTTPException(504, "Ollama took too long to respond")
            except httpx.HTTPStatusError as exc:
                if not 500 <= exc.response.status_code < 600:
                    raise HTTPException(502, "Ollama rejected the request") from exc
                failure = HTTPException(502, "Ollama returned a server error")
            except httpx.RequestError as exc:
                raise HTTPException(502, "Ollama request failed") from exc
            else:
                text, used = generated_text(response)
                await settle_tokens(request, reservation, used)
                return {"model": model, "response": text}

    raise failure


def generated_text(response: httpx.Response) -> tuple[str, object]:
    try:
        body = response.json()
        text = body["response"]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Ollama returned an unexpected response") from exc
    if not isinstance(text, str):
        raise HTTPException(502, "Ollama returned an unexpected response")

    return text, body.get("eval_count")
