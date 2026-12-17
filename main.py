import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="LLM Gateway")

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODELS = ("qwen2.5:latest", "gemma3:latest")


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/generate")
async def generate(request: GenerateRequest) -> dict[str, str]:
    async with httpx.AsyncClient(timeout=60.0) as client:
        for model in MODELS:
            try:
                response = await client.post(
                    OLLAMA_URL,
                    json={"model": model, "prompt": request.prompt, "stream": False},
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
                return {"model": model, "response": generated_text(response)}

    raise failure


def generated_text(response: httpx.Response) -> str:
    try:
        text = response.json()["response"]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Ollama returned an unexpected response") from exc
    if not isinstance(text, str):
        raise HTTPException(502, "Ollama returned an unexpected response")

    return text
