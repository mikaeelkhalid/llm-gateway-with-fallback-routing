# LLM Gateway with Fallback Routing

The LLM Gateway gives applications a single HTTP endpoint for text generation. It sends requests to local Ollama, falls back to a second model when eligible attempts fail, and enforces per-team rate limits and daily output token budgets. Prometheus, Grafana, and Jaeger expose request metrics and traces.

## Technology stack

| Component            | Technology                                                |
| -------------------- | --------------------------------------------------------- |
| Backend              | Python with FastAPI                                       |
| Provider HTTP client | HTTPX                                                     |
| Rate limiting        | Redis token bucket                                        |
| Observability        | OpenTelemetry + Prometheus                                |
| Dashboards           | Grafana                                                   |
| Providers            | Ollama first, with OpenAI and Anthropic as future options |

The gateway calls provider HTTP APIs directly. Applications built with ADK or LangChain can call the gateway over HTTP.

## Run locally

### Docker Compose on macOS

Start Docker Desktop and Ollama on the Mac. Stop any existing gateway process on port 8000, then run:

```bash
export GATEWAY_ENGINEERING_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker compose up --build -d
curl -sS http://127.0.0.1:8000/health
curl -sS http://127.0.0.1:8000/v1/generate \
  -H "Authorization: Bearer $GATEWAY_ENGINEERING_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain what a proxy does in one sentence."}'
```

Compose starts FastAPI and Redis. FastAPI reaches Ollama on the Mac through `host.docker.internal` and Redis through the Compose service name `redis`. Set `OLLAMA_URL` to override the full generation endpoint. `docker compose down` stops the containers and keeps Redis data in the named volume.

### Run the local demo

With Docker Desktop and Ollama running, use the same terminal where the engineering key is exported:

```bash
bash scripts/demo.sh
```

The script starts Compose, sends a live generation request, and runs the fallback, rate limit, and budget checks. The live request uses the engineering team's limits. The fallback check simulates Ollama responses, while the Redis checks use temporary team keys. The script prints the monitoring URLs and leaves Compose running.

### Run directly with Python

The gateway requires Python 3, Ollama, and Redis. If `qwen2.5:latest` is missing, install it with `ollama pull qwen2.5:latest`. If Redis is installed and stopped, run `redis-server --bind 127.0.0.1` in a separate terminal. The gateway defaults to `redis://127.0.0.1:6379/0`; set `REDIS_URL` to use a different instance.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export GATEWAY_ENGINEERING_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
printf 'Engineering key for this local session: %s\n' "$GATEWAY_ENGINEERING_KEY"
python -m uvicorn main:app --reload
```

With the server running, open a second terminal. Paste the key printed by the first terminal when prompted, then send a request.

```bash
read -rs 'TEAM_KEY?Engineering API key: '
curl -sS http://127.0.0.1:8000/v1/generate \
  -H "Authorization: Bearer $TEAM_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain what a proxy does in one sentence."}'
```

The response contains the `model` name and the generated text in `response`. The `GET /health` endpoint checks whether the gateway is running.

The gateway maps each key to a team. A second team can be enabled by setting `GATEWAY_RESEARCH_KEY` to a different key before starting the server. Missing or invalid keys receive HTTP 401. Health checks require no key.

Each team starts with five request tokens and refills one token every 12 seconds, up to five. A generation request costs one token, including any fallback attempt. If the bucket is empty, the gateway returns HTTP 429 with a `Retry-After` header in seconds. If Redis is unavailable, generation returns HTTP 503.

Each team receives 5,000 generated tokens per UTC day. Each Ollama attempt reserves up to 256 output tokens, and successful responses with usage data return the unused portion. Failed attempts and attempts without usage data keep the full reservation. A fallback attempt requires its own reservation. If the team has fewer than 256 tokens available, the gateway returns HTTP 429. This budget measures local output tokens. Dollar budgets for hosted providers remain planned.

## Observability and verification

### Prometheus metrics

Docker Compose starts Prometheus at `http://127.0.0.1:9090`. It scrapes the gateway's `/metrics` endpoint every 15 seconds. After sending a generation request, query `gateway_generate_requests_total` in Prometheus to see counts by HTTP status. The `gateway_generate_duration_seconds` histogram measures request latency, and `gateway_fallback_attempts_total` counts attempts sent to the backup model.

### Grafana dashboard

Compose also starts Grafana at `http://127.0.0.1:3000/d/llm-gateway` with a read-only dashboard. It shows generation requests by HTTP status, average generation latency, and fallback attempts. The dashboard reads from the Compose Prometheus service and refreshes every 15 seconds. Anonymous viewer access is enabled for local development.

### Request traces

Compose starts Jaeger at `http://127.0.0.1:16686`. Send an authenticated generation request, select the `llm-gateway` service in Jaeger, and open the trace. The parent span shows the gateway response status. Each `ollama.generate` span shows the model attempted and whether it was a fallback. Traces exclude prompts, generated text, and API keys. The local Jaeger instance stores traces in memory.

### Verify fallback

With the Compose gateway running, pass the smoke check into a separate Python process inside the gateway container:

```bash
docker compose exec -T gateway python - < tests/check_fallback.py
```

The check simulates an Ollama HTTP 503 for Qwen, then a successful Gemma response. It verifies that the API returns Gemma's response and that both model attempts belong to the same trace. The check uses simulated usage controls and an in-memory trace exporter, so it leaves the running Ollama service and Redis team balances alone.

### Verify team rate limits

Run the rate-limit smoke check against the Redis service in Compose:

```bash
docker compose exec -T gateway python - < tests/check_rate_limit.py
```

The check submits six concurrent attempts for one temporary team and verifies that five pass and one is rate limited with a retry hint. It then verifies that a second team can still make a request. The check calls the rate limiter directly, uses live Redis, and removes only its own temporary keys.

### Verify the daily token budget

Run the budget smoke check against the Redis service in Compose:

```bash
docker compose exec -T gateway python - < tests/check_budget.py
```

The check uses a temporary team. It fills the budget with concurrent reservations, confirms that one excess attempt gets HTTP 429, and verifies that settling an attempt refunds unused tokens exactly once. It then confirms that the refund makes room for another reservation and removes its temporary Redis keys.

### Target architecture

```text
Client application
        |
        v
LLM gateway
  - Identify the team
  - Check rate limits and budget
  - Select a provider and model
  - Send the request
  - Try an eligible fallback if the request fails
  - Record usage, cost, latency, and errors
        |
        +--> OpenAI
        +--> Anthropic
        +--> Ollama

Supporting services
  Redis          -> shared rate-limit and budget state
  OpenTelemetry  -> request tracing
  Prometheus     -> metrics
  Grafana        -> dashboards
```

## Roadmap

### 1. Understand the request flow

- Follow a request from the client through FastAPI to Ollama and back.
- Define the gateway's initial API and configuration.
- Decide how teams, models, and provider routes are represented.

### 2. Build the smallest working gateway

- Add a health endpoint and a text-generation endpoint.
- Connect one provider.
- Validate requests and return a consistent response format.
- Keep provider credentials in environment variables.

### 3. Add provider fallback

- Add a second provider through a common adapter interface.
- Configure an ordered list of provider/model routes.
- Set request timeouts and decide which failures allow fallback.
- Bound retries and fallback attempts to control latency and cost.
- Test provider failures using simulated responses.

### 4. Add team controls

- Associate gateway API keys with teams.
- Implement Redis-backed token-bucket rate limiting.
- Define budget periods and track estimated spending per team.
- Reserve budget before requests and reconcile against returned usage.
- Define how local models and missing provider usage data are accounted for.

### 5. Add observability

- Record request counts, latency, provider errors, and fallback attempts.
- Track token usage and estimated cost by team and model.
- Add OpenTelemetry traces and Prometheus metrics.
- Create Grafana dashboards without exposing prompts or credentials.

### 6. Package and demonstrate

- Add a local development setup for the gateway and supporting services.
- Document configuration and example requests.
- Demonstrate successful requests, provider failover, rate limiting, and budget enforcement.
- Test concurrent requests and failure scenarios.

## First-version scope

The initial gateway serves `GET /health` and `POST /v1/generate`. It forwards non-streaming text requests to the local Ollama model `qwen2.5:latest`. If the primary attempt times out or Ollama returns an HTTP 5xx error, the gateway tries `gemma3:latest` once. The response names the model that answered. Both models use the same Ollama instance, so this handles failures of a model attempt while Ollama is reachable. Install the fallback model with `ollama pull gemma3:latest` if needed.

## Deployment

Local development runs FastAPI alongside Ollama. The proposed hosted demo uses Docker Compose on one cloud VM. The gateway exposes the public endpoint, while Ollama and Redis stay on the private network. VM sizing depends on local model performance measurements.

## Open decisions

- Second model or provider for fallback.
- Additional generation parameters to support.
- Which errors trigger fallback and how model differences are handled.
- Team rate limits, budget periods, and cost estimates.
- Behavior when Redis or a provider is unavailable.

## Completion criteria

- A client can send a request through the gateway and receive a model response.
- An eligible primary-provider failure triggers the configured fallback.
- Invalid requests and authentication failures return clear errors.
- Team rate limits and budgets remain enforced during concurrent requests.
- Metrics and traces make request outcomes and fallback behavior visible.
- Another developer can run the project using the documentation.
