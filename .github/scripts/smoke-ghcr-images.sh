#!/usr/bin/env bash
# Smoke-test locally loaded GHCR candidate images before push.
# Expects IMAGE_ANALYSIS, IMAGE_REPORT, IMAGE_MIGRATE, IMAGE_GATEWAY.
set -euo pipefail

: "${IMAGE_ANALYSIS:?}"
: "${IMAGE_REPORT:?}"
: "${IMAGE_MIGRATE:?}"
: "${IMAGE_GATEWAY:?}"

NETWORK="sm-smoke-${GITHUB_SHA:-local}"
POSTGRES="sm-smoke-pg-${GITHUB_SHA:-local}"
ANALYSIS="sm-smoke-analysis-${GITHUB_SHA:-local}"
REPORT="sm-smoke-report-${GITHUB_SHA:-local}"
GATEWAY="sm-smoke-gateway-${GITHUB_SHA:-local}"
PG_URL="postgresql+psycopg://signalmerge:signalmerge@${POSTGRES}:5432/signalmerge"

cleanup() {
  docker rm -f "${GATEWAY}" "${REPORT}" "${ANALYSIS}" "${POSTGRES}" >/dev/null 2>&1 || true
  docker network rm "${NETWORK}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

wait_http() {
  local url="$1"
  local name="$2"
  local i
  for i in $(seq 1 30); do
    if curl -fsS "${url}" >/dev/null; then
      echo "${name} healthy: ${url}"
      return 0
    fi
    sleep 1
  done
  echo "${name} failed health check: ${url}" >&2
  return 1
}

docker network create "${NETWORK}"

docker run -d --name "${POSTGRES}" --network "${NETWORK}" \
  -e POSTGRES_USER=signalmerge \
  -e POSTGRES_PASSWORD=signalmerge \
  -e POSTGRES_DB=signalmerge \
  postgres:16.6

for i in $(seq 1 30); do
  if docker exec "${POSTGRES}" pg_isready -U signalmerge -d signalmerge >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
docker exec "${POSTGRES}" pg_isready -U signalmerge -d signalmerge

echo "Smoke: migrate"
docker run --rm --network "${NETWORK}" \
  -e DATABASE_URL="${PG_URL}" \
  "${IMAGE_MIGRATE}" \
  alembic upgrade head

echo "Smoke: analysis-service /health"
docker run -d --name "${ANALYSIS}" --network "${NETWORK}" -p 18002:8002 \
  -e APP_ENV=production \
  -e CLOUDFLARE_ACCOUNT_ID=ci-placeholder \
  -e CLOUDFLARE_API_TOKEN=ci-placeholder \
  -e EMBEDDING_MODEL="@cf/baai/bge-small-en-v1.5" \
  -e SIMILARITY_THRESHOLD=0.85 \
  -e EMBEDDING_BATCH_SIZE=50 \
  "${IMAGE_ANALYSIS}"
wait_http "http://127.0.0.1:18002/health" "analysis-service"

echo "Smoke: report-service /health"
# Alias must match gateway nginx upstream host (report-service:8001).
docker run -d --name "${REPORT}" --network "${NETWORK}" --network-alias report-service \
  -p 18001:8001 \
  -e APP_ENV=production \
  -e ANALYSIS_SERVICE_URL="http://${ANALYSIS}:8002" \
  -e DATABASE_URL="${PG_URL}" \
  "${IMAGE_REPORT}"
wait_http "http://127.0.0.1:18001/health" "report-service"

echo "Smoke: gateway /health"
docker run -d --name "${GATEWAY}" --network "${NETWORK}" -p 18080:80 \
  "${IMAGE_GATEWAY}"
wait_http "http://127.0.0.1:18080/health" "gateway"

echo "All image smoke checks passed."
