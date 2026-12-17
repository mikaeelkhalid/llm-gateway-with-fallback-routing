"""Verify the fallback response and both model spans with simulated Ollama."""

import json
import os
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from opentelemetry.trace import StatusCode
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import main


def simulate_ollama(request: httpx.Request) -> httpx.Response:
    model = json.loads(request.content)["model"]
    if model == "qwen2.5:latest":
        return httpx.Response(503)
    if model == "gemma3:latest":
        return httpx.Response(200, json={"response": "Fallback worked.", "eval_count": 3})
    raise AssertionError(f"Unexpected model: {model}")


def check_fallback() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    client = TestClient(main.app)
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(simulate_ollama))

    with (
        patch.dict(os.environ, {"GATEWAY_ENGINEERING_KEY": "fallback-test", "GATEWAY_RESEARCH_KEY": ""}),
        patch.object(main, "tracer", provider.get_tracer(__name__)),
        patch.object(main, "check_rate_limit", new_callable=AsyncMock),
        patch.object(main, "reserve_tokens", new=AsyncMock(return_value=("budget", "reservation"))),
        patch.object(main, "settle_tokens", new_callable=AsyncMock),
        patch.object(main.httpx, "AsyncClient", return_value=upstream),
    ):
        response = client.post(
            "/v1/generate",
            headers={"Authorization": "Bearer fallback-test"},
            json={"prompt": "Simulate a primary model failure."},
        )

    assert response.status_code == 200, response.text
    assert response.json() == {"model": "gemma3:latest", "response": "Fallback worked."}
    primary, fallback, gateway = exporter.get_finished_spans()
    assert gateway.name == "POST /v1/generate"
    assert primary.parent == fallback.parent == gateway.context
    assert primary.status.status_code == StatusCode.ERROR
    assert primary.attributes["gen_ai.request.model"] == "qwen2.5:latest"
    assert primary.attributes["gateway.fallback"] is False
    assert fallback.attributes["gen_ai.request.model"] == "gemma3:latest"
    assert fallback.attributes["gateway.fallback"] is True
    provider.shutdown()
    print("PASS: The primary failed, Gemma answered, and both attempts share one trace.")


if __name__ == "__main__":
    check_fallback()
