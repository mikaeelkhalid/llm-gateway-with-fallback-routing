#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
: "${GATEWAY_ENGINEERING_KEY:?Export GATEWAY_ENGINEERING_KEY before running the demo}"

docker compose up --build -d

printf '\nChecking gateway health\n'
curl -fsS --retry 5 --retry-connrefused --max-time 5 http://127.0.0.1:8000/health
printf '\n\nSending a prompt through the live gateway\n'
curl -fsS --max-time 150 http://127.0.0.1:8000/v1/generate \
  -H "Authorization: Bearer $GATEWAY_ENGINEERING_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain what a proxy does in one sentence."}'
printf '\n\nRunning fallback, rate-limit, and budget checks\n'

for check in check_fallback check_rate_limit check_budget; do
  docker compose exec -T gateway python - < "tests/${check}.py"
done

printf '\nGrafana:    http://127.0.0.1:3000/d/llm-gateway\n'
printf 'Prometheus: http://127.0.0.1:9090\n'
printf 'Jaeger:     http://127.0.0.1:16686\n'
