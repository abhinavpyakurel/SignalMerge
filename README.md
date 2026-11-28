# SignalMerge

AI-powered duplicate report detection (learning project). Two FastAPI microservices under `services/`, PostgreSQL for Report Service persistence, and an NGINX API gateway as the only public Compose entrypoint.

| Service | Port | Role |
|---|---|---|
| Gateway (NGINX) | 8080 (published to localhost only) | Public API entry; routes `/api/v1/` to Report Service |
| Report Service | 8001 (internal) | Accept report collections, orchestrate analysis over HTTP, persist results |
| Analysis Service | 8002 (internal) | Exact-text duplicate matching (temporary non-AI method; stateless) |
| PostgreSQL | 5432 (internal) | Analysis persistence for Report Service |

Matching method is explicitly `exact` — not AI embeddings yet.

## Prerequisites

- Docker Desktop / Docker Engine with Compose v2
- Windows PowerShell (or any shell that can run `docker compose`)

## Docker Compose startup (recommended)

From the repository root:

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge"
Copy-Item .env.example .env
docker compose up --build -d
```

What Compose starts:

1. **postgres** — healthy before dependents start; data in volume `postgres_data`
2. **migrate** — one-shot `alembic upgrade head`, then exits
3. **analysis-service** — internal only (`http://analysis-service:8002`)
4. **report-service** — internal only (`http://report-service:8001`)
5. **gateway** — published at `http://127.0.0.1:8080` only; proxies `/api/v1/` to Report Service

Internal services use Compose DNS names on the `signalmerge` network. Report Service, Analysis Service, and PostgreSQL are not published to the host. The gateway does not expose backend `/health`, `/internal/`, or Analysis Service.

Useful commands:

```powershell
docker compose ps
docker compose logs -f gateway
docker compose down
# wipe DB volume as well:
docker compose down -v
```

## Manual verification

```powershell
# Gateway health (local NGINX response; not a backend proxy)
Invoke-RestMethod http://127.0.0.1:8080/health

# Successful analysis via gateway; response includes analysis id
$result = Invoke-RestMethod -Method POST http://127.0.0.1:8080/api/v1/analyses `
  -ContentType "application/json" `
  -Body '{"reports":[{"id":"1","text":"same"},{"id":"2","text":"same"},{"id":"3","text":"other"}]}'
$result
$result.id

# Fetch persisted non-sensitive result
Invoke-RestMethod "http://127.0.0.1:8080/api/v1/analyses/$($result.id)"

# Invalid input (expect 422)
try {
  Invoke-RestMethod -Method POST http://127.0.0.1:8080/api/v1/analyses `
    -ContentType "application/json" `
    -Body '{"reports":[{"id":"1","text":"only-one"}]}'
} catch {
  $_.Exception.Response.StatusCode.value__
}

# Isolation checks (expect connection refused / unreachable)
# Report Service, Analysis Service, and Postgres are not published:
#   http://127.0.0.1:8001  http://127.0.0.1:8002  localhost:5432
# Gateway must not expose internal or backend health paths:
#   http://127.0.0.1:8080/health on backends is gateway-local only
#   http://127.0.0.1:8080/internal/v1/analyze → 404
```

## Local development (without Compose)

### PostgreSQL

```powershell
docker run --name signalmerge-postgres `
  -e POSTGRES_USER=signalmerge `
  -e POSTGRES_PASSWORD=signalmerge `
  -e POSTGRES_DB=signalmerge `
  -p 5432:5432 `
  -d postgres:16.6
```

### Analysis Service (port 8002)

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\analysis_service"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.main:app --host 127.0.0.1 --port 8002
```

### Report Service (port 8001)

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
$env:ANALYSIS_SERVICE_URL = "http://127.0.0.1:8002"
$env:DATABASE_URL = "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge"
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

## Automated tests

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\analysis_service"
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest

cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
$env:DATABASE_URL = "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge"
alembic upgrade head
pytest
```

Unit tests mock persistence. Integration tests (`pytest -m integration`) require PostgreSQL and skip automatically when it is unreachable.

## API summary

- `GET /health` — gateway (Compose public); each service also has its own internal `/health`
- `POST /api/v1/analyses` — Report Service via gateway (validate, persist pending → call Analysis Service → completed/failed)
- `GET /api/v1/analyses/{id}` — Report Service via gateway (unguessable UUID; non-sensitive fields only)
- `POST /internal/v1/analyze` — Analysis Service (internal only; not routed by the gateway)

Reports: 2–50 items; each `text` nonempty after trim, max 500 characters.

## Gateway notes

- Public entry: `http://127.0.0.1:8080`
- Routes `/api/v1/` to Report Service; all other paths return 404
- Forwards `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`
- `client_max_body_size 1m`; rate limit ~10 req/s per client with burst 20
- Upstream timeouts: connect 5s, send/read 30s

## Persistence notes (Report Service)

- Stack: SQLAlchemy 2 + Psycopg 3 + Alembic
- Table `analyses`: `id` (UUID), `status`, `report_count`, `result` (JSONB), `created_at`, `updated_at`
- Statuses: `pending`, `completed`, `failed`
- DB transactions are committed before/after upstream HTTP calls (never held open across them)
- Original report payloads are not stored; `result` holds analysis output only
- Migrations run as the Compose `migrate` one-shot service before Report Service starts
