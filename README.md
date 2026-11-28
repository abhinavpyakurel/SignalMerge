# SignalMerge

AI-powered duplicate report detection (learning project). This foundation has two independently running FastAPI microservices under `services/`.

| Service | Port | Role |
|---|---|---|
| Report Service | 8001 | Accept report collections, orchestrate analysis over HTTP, persist results |
| Analysis Service | 8002 | Exact-text duplicate matching (temporary non-AI method; stateless) |

Matching method is explicitly `exact` — not AI embeddings yet.

## Prerequisites

- Python 3.11+ recommended
- Docker (for local PostgreSQL)
- Windows PowerShell

## Local startup (PowerShell)

### 0. Start PostgreSQL

```powershell
docker run --name signalmerge-postgres `
  -e POSTGRES_USER=signalmerge `
  -e POSTGRES_PASSWORD=signalmerge `
  -e POSTGRES_DB=signalmerge `
  -p 5432:5432 `
  -d postgres:16
```

Reuse an existing container with `docker start signalmerge-postgres`.

### 1. Start Analysis Service (port 8002)

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\analysis_service"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8002
```

### 2. Start Report Service (port 8001)

In a second terminal:

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:ANALYSIS_SERVICE_URL = "http://127.0.0.1:8002"
$env:DATABASE_URL = "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge"
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

Defaults if unset:

- `ANALYSIS_SERVICE_URL` → `http://127.0.0.1:8002`
- `DATABASE_URL` → `postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge`

See `services/report_service/.env.example`.

## Manual verification

```powershell
# Health checks
Invoke-RestMethod http://127.0.0.1:8001/health
Invoke-RestMethod http://127.0.0.1:8002/health

# Successful analysis (identical texts grouped); response includes analysis id
$result = Invoke-RestMethod -Method POST http://127.0.0.1:8001/api/v1/analyses `
  -ContentType "application/json" `
  -Body '{"reports":[{"id":"1","text":"same"},{"id":"2","text":"same"},{"id":"3","text":"other"}]}'
$result
$result.id

# Fetch persisted non-sensitive result
Invoke-RestMethod "http://127.0.0.1:8001/api/v1/analyses/$($result.id)"

# Invalid input (expect 422)
try {
  Invoke-RestMethod -Method POST http://127.0.0.1:8001/api/v1/analyses `
    -ContentType "application/json" `
    -Body '{"reports":[{"id":"1","text":"only-one"}]}'
} catch {
  $_.Exception.Response.StatusCode.value__
}

# Stop Analysis Service, then retry (expect 502; failed row still persisted)
Invoke-RestMethod -Method POST http://127.0.0.1:8001/api/v1/analyses `
  -ContentType "application/json" `
  -Body '{"reports":[{"id":"1","text":"a"},{"id":"2","text":"b"}]}'
```

## Automated tests

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\analysis_service"
.\.venv\Scripts\Activate.ps1
pytest

cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
.\.venv\Scripts\Activate.ps1
$env:DATABASE_URL = "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge"
alembic upgrade head
pytest
```

Unit tests mock persistence. Integration tests (`pytest -m integration`) require PostgreSQL and skip automatically when it is unreachable.

## API summary

- `GET /health` — both services
- `POST /api/v1/analyses` — Report Service (validate, persist pending → call Analysis Service → completed/failed)
- `GET /api/v1/analyses/{id}` — Report Service (unguessable UUID; non-sensitive fields only)
- `POST /internal/v1/analyze` — Analysis Service (internal, stateless)

Reports: 2–50 items; each `text` nonempty after trim, max 500 characters.

## Persistence notes (Report Service)

- Stack: SQLAlchemy 2 + Psycopg 3 + Alembic
- Table `analyses`: `id` (UUID), `status`, `report_count`, `result` (JSONB), `created_at`, `updated_at`
- Statuses: `pending`, `completed`, `failed`
- DB transactions are committed before/after upstream HTTP calls (never held open across them)
- Original report payloads are not stored; `result` holds analysis output only
