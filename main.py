import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="LLM Gateway")

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL = "qwen2.5:latest"


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/generate")
async def generate(request: GenerateRequest) -> dict[str, str]:
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                OLLAMA_URL,
                json={"model": MODEL, "prompt": request.prompt, "stream": False},
            )
            response.raise_for_status()
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Ollama took too long to respond") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Ollama request failed") from exc

    try:
        text = response.json()["response"]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Ollama returned an unexpected response") from exc
    if not isinstance(text, str):
        raise HTTPException(502, "Ollama returned an unexpected response")

    return {"model": MODEL, "response": text}
