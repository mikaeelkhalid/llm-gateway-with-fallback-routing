import os
from secrets import compare_digest
from time import perf_counter
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field

from budget import MAX_OUTPUT_TOKENS, reserve_tokens, settle_tokens
from rate_limit import check_rate_limit, lifespan

app = FastAPI(title="LLM Gateway", lifespan=lifespan)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
MODELS = ("qwen2.5:latest", "gemma3:latest")
bearer = HTTPBearer(auto_error=False)
REQUESTS = Counter("gateway_generate_requests_total", "Generation requests", ["status"])
LATENCY = Histogram("gateway_generate_duration_seconds", "Generation request duration")
FALLBACKS = Counter("gateway_fallback_attempts_total", "Fallback model attempts")
tracer = trace.get_tracer(__name__)
trace_endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
if trace_endpoint:
    provider = TracerProvider(resource=Resource.create({"service.name": "llm-gateway"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=trace_endpoint)))
    tracer = provider.get_tracer(__name__)


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1)


@app.middleware("http")
async def measure_generation(request: Request, call_next):
    if request.method != "POST" or request.url.path != "/v1/generate":
        return await call_next(request)

    start = perf_counter()
    status = 500
    with tracer.start_as_current_span(
        "POST /v1/generate", kind=trace.SpanKind.SERVER,
        record_exception=False, set_status_on_exception=False,
    ) as span:
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            span.set_attribute("http.response.status_code", status)
            if status >= 500:
                span.set_status(trace.StatusCode.ERROR)
            REQUESTS.labels(status=str(status)).inc()
            LATENCY.observe(perf_counter() - start)


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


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
        for index, model in enumerate(MODELS):
            reservation = await reserve_tokens(request, team)
            if index > 0:
                FALLBACKS.inc()
            try:
                with tracer.start_as_current_span(
                    "ollama.generate", kind=trace.SpanKind.CLIENT,
                    attributes={"gen_ai.request.model": model, "gateway.fallback": index > 0},
                    record_exception=False, set_status_on_exception=False,
                ) as span:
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
                        span.set_attribute("http.response.status_code", response.status_code)
                        response.raise_for_status()
                        text, used = generated_text(response)
                    except (httpx.HTTPError, HTTPException):
                        span.set_status(trace.StatusCode.ERROR)
                        raise
            except httpx.TimeoutException:
                failure = HTTPException(504, "Ollama took too long to respond")
            except httpx.HTTPStatusError as exc:
                if not 500 <= exc.response.status_code < 600:
                    raise HTTPException(502, "Ollama rejected the request") from exc
                failure = HTTPException(502, "Ollama returned a server error")
            except httpx.RequestError as exc:
                raise HTTPException(502, "Ollama request failed") from exc
            else:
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
