# SignalMerge

AI-powered duplicate report detection (learning project). Two FastAPI microservices under `services/`, a React SPA under `web/`, PostgreSQL for Report Service persistence, and an NGINX gateway as the only public Compose entrypoint.

| Service | Port | Role |
|---|---|---|
| Gateway (NGINX + SPA) | 8080 (published to localhost only) | Serves the UI; proxies `/api/v1/` to Report Service |
| Report Service | 8001 (internal) | Accept report collections, orchestrate analysis over HTTP, persist results |
| Analysis Service | 8002 (internal) | Cloudflare Workers AI BGE-small embeddings + cosine duplicate matching (stateless) |
| PostgreSQL | 5432 (internal) | Analysis persistence for Report Service |

Matching method is `embedding` (BGE-small cosine similarity). There is no silent fallback to exact-text matching.

## Prerequisites

- Docker Desktop / Docker Engine with Compose v2
- Windows PowerShell (or any shell that can run `docker compose`)
- Cloudflare Workers AI credentials (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`)

## Docker Compose startup (recommended)

From the repository root:

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge"
Copy-Item .env.example .env
# Edit .env and set CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN
docker compose up --build -d
```

What Compose starts:

1. **postgres** — healthy before dependents start; data in volume `postgres_data`
2. **migrate** — one-shot `alembic upgrade head`, then exits
3. **analysis-service** — internal only (`http://analysis-service:8002`); calls Cloudflare Workers AI
4. **report-service** — internal only (`http://report-service:8001`)
5. **gateway** — multi-stage build of `web/` (Vite React SPA + NGINX); published at `http://127.0.0.1:8080` only; serves the UI and proxies `/api/v1/` to Report Service

Internal services use Compose DNS names on the `signalmerge` network. Report Service, Analysis Service, and PostgreSQL are not published to the host. The gateway does not expose backend `/health`, `/internal/`, or Analysis Service.

Open the UI at [http://127.0.0.1:8080](http://127.0.0.1:8080). The SPA calls relative `/api/v1/analyses` URLs (no hardcoded backend host).

Useful commands:

```powershell
docker compose ps
docker compose logs -f gateway
docker compose logs -f analysis-service
docker compose down
# wipe DB volume as well:
docker compose down -v
```

## Production Compose (external PostgreSQL)

`compose.prod.yml` is standalone: no local Postgres container. Report Service reads `DATABASE_URL` for an external database. The gateway binds **only** to `127.0.0.1:8080`; host Caddy terminates TLS and reverse-proxies to that loopback port.

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge"
Copy-Item .env.prod.example .env.prod
# Edit .env.prod: set TRUSTED_PROXY_IP, DATABASE_URL, CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN

# One-off schema migration (ops profile; does not start app services)
docker compose -f compose.prod.yml --env-file .env.prod --profile ops run --rm migrate

# Start app stack (analysis-service, report-service, gateway)
docker compose -f compose.prod.yml --env-file .env.prod up --build -d

docker compose -f compose.prod.yml --env-file .env.prod ps
docker compose -f compose.prod.yml --env-file .env.prod logs -f gateway
docker compose -f compose.prod.yml --env-file .env.prod down
```

Notes:

- `TRUSTED_PROXY_IP` is required in production (see below). Local Compose does not use it.
- `DATABASE_URL` must be reachable from containers (managed hostname, or `host.docker.internal` for a DB on the Docker host).
- Migrations are **not** applied on every `up`; run the `migrate` service under `--profile ops` explicitly.
- Report Service uses a bounded SQLAlchemy pool via `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` / `DB_POOL_TIMEOUT` / `DB_POOL_RECYCLE` (defaults in `.env.prod.example`).
- Long-running services use `restart: unless-stopped`; `migrate` uses `restart: "no"`.
- Local `docker compose` (`docker-compose.yml` + embedded Postgres) is unchanged.

## Release Compose (GHCR digest pins)

`compose.release.yml` is the production runtime contract with **no `build:` directives**. It pulls the four published GHCR images by digest from `.env.release`. Runtime secrets stay in `.env.prod`. Existing `docker-compose.yml` and `compose.prod.yml` are unchanged. Prefer the EC2 pull-deploy script (and optional systemd timer) below for digest-pinned rollouts on `/home/ubuntu/signalmerge`. CI still does not deploy to EC2.

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge"
Copy-Item .env.release.example .env.release
# Edit .env.release: set IMAGE_ANALYSIS / IMAGE_REPORT / IMAGE_MIGRATE / IMAGE_GATEWAY
# to full ghcr.io/...@sha256:... values from release.json (GitHub Release) or the job summary.
# Ensure .env.prod already has TRUSTED_PROXY_IP, DATABASE_URL, Cloudflare credentials.
```

### Manual pull

```powershell
# Log in when packages are private
# echo $env:GITHUB_TOKEN | docker login ghcr.io -u USERNAME --password-stdin

docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release pull
```

### Deploy

```powershell
# One-off schema migration (ops profile; does not start app services)
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release `
  --profile ops run --rm migrate

# Start app stack from pinned digests (never --build)
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release up -d
```

### Verify

```powershell
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release ps
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release logs -f gateway

# Confirm running containers match the digests in .env.release
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release images
Invoke-RestMethod http://127.0.0.1:8080/health
```

Also run the checks in [Manual verification](#manual-verification) against the gateway.

### Rollback

Keep the previous `.env.release` (or restore digests from an earlier Actions summary), then:

```powershell
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release pull
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release up -d
# Re-run migrate only if the rolled-back revision requires a different schema;
# prefer forward fixes when migrations are not safely reversible.
```

Notes:

- Image values must be digest references (`...@sha256:...`), not moving tags alone.
- Do not use `up --build` with `compose.release.yml`; builds belong to `compose.prod.yml` / CI.
- Networking (bridge `signalmerge`), loopback `127.0.0.1:8080`, required secrets, health checks, `ops` migrate profile, and gateway `TRUSTED_PROXY_IP` entrypoint match production Compose.

### Manual EC2 pull-deploy (`deploy_release.py`)

`infra/deploy/deploy_release.py` pulls a **trusted published** GitHub Release (`release-<full-sha>` only), validates `release.json`, and switches only after preflight succeeds. It **never** runs database migrations: if Alembic `current` ≠ candidate migrate image `heads`, deploy aborts **before** changing `.env.release`. Bootstrap state is verified against **running** container digests. Failed release SHAs are not retried. On switch failure it restores the previous `.env.release`, re-pulls/up, and verifies container health **plus** HTTP smoke tests. `.env.prod` secrets are never rewritten. State/locks live under `.deploy/` (gitignored). Production checkout path is **`/home/ubuntu/signalmerge`** (do not relocate). Optional systemd units under `infra/deploy/systemd/` can poll every two minutes; they are **not** enabled by default and must not be turned on without explicit approval.

Prerequisites on the EC2 host:

- Repo checkout at `/home/ubuntu/signalmerge` with `compose.release.yml`
- Working `.env.prod` (secrets + `TRUSTED_PROXY_IP` + `DATABASE_URL`)
- `docker` / `docker compose`, `python3`, and `gh`
- One-time root GHCR login when images are private (`/root/.docker/config.json`); the deployer and systemd unit do **not** run `docker login`
- GitHub token for private releases via `GH_TOKEN` (manual) or systemd `LoadCredential` (timer)

```bash
cd /home/ubuntu/signalmerge

export SIGNALMERGE_IMAGE_PREFIX="ghcr.io/<owner>/signalmerge"   # lowercase
export SIGNALMERGE_GITHUB_REPO="<owner>/SignalMerge"
# export GH_TOKEN=...          # if releases/packages are private
# echo "$GH_TOKEN" | docker login ghcr.io -u USERNAME --password-stdin

# Read-only plan against real GitHub/Docker/config (no .env / state / stack mutations)
python3 infra/deploy/deploy_release.py --dry-run

# Deploy the latest trusted published release
python3 infra/deploy/deploy_release.py

# Or pin an explicit published tag (still validated + allowlisted)
python3 infra/deploy/deploy_release.py --release-tag release-<full-sha>

# Inspect deploy state after a run
cat .deploy/state.json
```

Behavior summary:

| Step | Behavior |
|---|---|
| Trust | Only non-draft/non-prerelease tags matching `release-<40-hex>`; asset must be `release.json` |
| Validate | `schema_version`, tag/SHA consistency, exact `ghcr.io/<prefix>/<service>` allowlist, digest refs |
| Bootstrap | If no state yet, requires `.env.release` digests to match running analysis/report/gateway images |
| Lock | Exclusive `.deploy/deploy.lock` directory |
| Skip | No-op when current digests/SHA already match the candidate |
| Stale / retry | Refuses older `published_at`; refuses the same SHA recorded in `last_failed` |
| Alembic | Preflight only: abort if DB `current` ≠ candidate `heads` (no automatic `upgrade`) |
| Compose | Fails closed if `compose.release.yml` gains `build`/`context`/`dockerfile` or loses required prod contracts |
| Preflight fail | Leaves active `.env.release` / stack untouched |
| Rollback | Restores previous `.env.release`, re-pulls/up, verifies health + HTTP smoke; records `last_failed` |
| Dry-run | Strictly read-only: real GitHub/Docker/config inspection; prints sanitized plan + explicit unverifiable checks; never writes `.env.*`, `.deploy` state/lock, pulls, or switches the stack |
| Systemd timer | Optional oneshot every ~2 minutes; same deployer/state/lock; `LoadCredential` for `GH_TOKEN`; journal logging |

Manual migrations (when preflight reports a revision mismatch):

```bash
docker compose -f compose.release.yml --env-file .env.prod --env-file .env.release \
  --profile ops run --rm migrate
# then re-run: python3 infra/deploy/deploy_release.py
```

#### Optional systemd timer (not enabled by default)

Unit files: `infra/deploy/systemd/signalmerge-deploy.service` (oneshot) and `signalmerge-deploy.timer` (`OnBootSec=2min`, then `OnUnitInactiveSec=2min`). The service runs `run-deploy.sh`, which loads `GH_TOKEN` from systemd `LoadCredential` and execs the same `deploy_release.py` (default `.deploy/` state + lock under `/home/ubuntu/signalmerge`). `ProtectHome=read-only` with `ReadWritePaths=/home/ubuntu/signalmerge` keeps other home directories read-only while allowing deploy state writes. Overlaps fail closed on the existing deploy lock.

**Secure installation** (manual; do not enable in CI or without approval):

```bash
# 1) Non-secret settings
sudo mkdir -p /etc/signalmerge
sudo cp /home/ubuntu/signalmerge/infra/deploy/systemd/deploy.env.example /etc/signalmerge/deploy.env
sudo chown root:root /etc/signalmerge/deploy.env
sudo chmod 0640 /etc/signalmerge/deploy.env
sudoedit /etc/signalmerge/deploy.env   # set SIGNALMERGE_IMAGE_PREFIX + SIGNALMERGE_GITHUB_REPO

# 2) GitHub token for `gh release` (never commit; never put in deploy.env)
sudo install -m 0600 -o root -g root /dev/null /etc/signalmerge/gh_token
sudoedit /etc/signalmerge/gh_token     # paste token only, no trailing notes
# or: printf '%s' "$GH_TOKEN" | sudo tee /etc/signalmerge/gh_token >/dev/null && sudo chmod 0600 /etc/signalmerge/gh_token

# 3) One-time root Docker auth for private GHCR (reuses /root/.docker/config.json)
# echo "$GH_TOKEN" | sudo docker login ghcr.io -u USERNAME --password-stdin

# 4) Install units (paths assume checkout at /home/ubuntu/signalmerge)
sudo chmod +x /home/ubuntu/signalmerge/infra/deploy/systemd/run-deploy.sh
sudo cp /home/ubuntu/signalmerge/infra/deploy/systemd/signalmerge-deploy.service \
        /home/ubuntu/signalmerge/infra/deploy/systemd/signalmerge-deploy.timer \
        /etc/systemd/system/
sudo systemctl daemon-reload

# 5) Validate units without enabling automation
sudo systemctl cat signalmerge-deploy.service signalmerge-deploy.timer
sudo systemd-analyze verify signalmerge-deploy.service signalmerge-deploy.timer

# 6) One manual oneshot (still not enabling the timer)
sudo systemctl start signalmerge-deploy.service
sudo journalctl -u signalmerge-deploy.service -n 100 --no-pager

# 7) Enable the timer ONLY after explicit approval
# sudo systemctl enable --now signalmerge-deploy.timer
```

**Credential rotation:**

```bash
# Replace token file contents; LoadCredential re-reads on each service start.
sudoedit /etc/signalmerge/gh_token
sudo chmod 0600 /etc/signalmerge/gh_token
# Optional: rotate GHCR docker login the same way, then:
sudo systemctl start signalmerge-deploy.service
# No daemon-reload needed for token file content changes.
```

**Manual verification:**

```bash
sudo systemctl start signalmerge-deploy.service
echo exit:$?
sudo journalctl -u signalmerge-deploy.service -n 200 --no-pager
cat /home/ubuntu/signalmerge/.deploy/state.json
docker compose -f /home/ubuntu/signalmerge/compose.release.yml \
  --env-file /home/ubuntu/signalmerge/.env.prod \
  --env-file /home/ubuntu/signalmerge/.env.release ps
curl -fsS http://127.0.0.1:8080/health
# After enabling the timer (approved hosts only):
# systemctl list-timers signalmerge-deploy.timer
# systemctl status signalmerge-deploy.timer signalmerge-deploy.service
```

**Disable automation:**

```bash
sudo systemctl disable --now signalmerge-deploy.timer
sudo systemctl stop signalmerge-deploy.service
# Confirm idle:
systemctl is-enabled signalmerge-deploy.timer || true
systemctl list-timers signalmerge-deploy.timer
# Optional: remove units after disable
# sudo rm -f /etc/systemd/system/signalmerge-deploy.service \
#            /etc/systemd/system/signalmerge-deploy.timer
# sudo systemctl daemon-reload
```

### Trusted proxy address on EC2

Host Caddy connects to `127.0.0.1:8080`. Inside the gateway container that traffic appears from the Compose bridge **gateway** IP — not from `127.0.0.1`. NGINX must trust **only** that address for `X-Forwarded-For` / client IP (never whole private ranges, or clients can spoof IPs).

Discover it after the stack is up:

```bash
# Preferred: gateway IP of the compose network attached to the gateway container
docker inspect "$(docker compose -f compose.prod.yml --env-file .env.prod ps -q gateway)" \
  --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}'
```

Put the printed value into `.env.prod` as `TRUSTED_PROXY_IP`, then recreate the gateway:

```bash
docker compose -f compose.prod.yml --env-file .env.prod up -d --force-recreate gateway
```

Confirm NGINX rendered the same address:

```bash
docker compose -f compose.prod.yml --env-file .env.prod exec gateway \
  nginx -T 2>/dev/null | grep -E 'set_real_ip_from|real_ip_header|analysis_'
```

Re-check after Docker network recreation; the bridge gateway IP can change.

## Manual verification

```powershell
# Gateway health (local NGINX response; not a backend proxy)
Invoke-RestMethod http://127.0.0.1:8080/health

# SPA is served from the gateway
Invoke-WebRequest http://127.0.0.1:8080/ | Select-Object -ExpandProperty StatusCode

# Successful analysis via gateway; response includes analysis id and method=embedding
$result = Invoke-RestMethod -Method POST http://127.0.0.1:8080/api/v1/analyses `
  -ContentType "application/json" `
  -Body '{"reports":[{"id":"1","text":"The payment server is down"},{"id":"2","text":"Payment server outage right now"},{"id":"3","text":"I cannot reset my password"}]}'
$result
$result.id
$result.result.method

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
#   http://127.0.0.1:8080/internal/v1/analyze → 404
```

### Frontend local development

With Compose gateway already running (for `/api` proxy target):

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\web"
npm install
npm run dev
```

Vite proxies `/api` to `http://127.0.0.1:8080`.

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
$env:CLOUDFLARE_ACCOUNT_ID = "<account-id>"
$env:CLOUDFLARE_API_TOKEN = "<api-token>"
$env:EMBEDDING_MODEL = "@cf/baai/bge-small-en-v1.5"
$env:SIMILARITY_THRESHOLD = "0.85"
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
# Opt-in real Cloudflare inference smoke (never runs by default):
$env:RUN_EMBEDDING_SMOKE = "1"
# credentials already in environment / .env
pytest -m smoke

cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
$env:DATABASE_URL = "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge"
alembic upgrade head
pytest

# Production NGINX / Compose / release.json / deploy-script contracts
# (template/config always; Docker runtime when available)
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge"
pytest infra/nginx/tests infra/compose/tests infra/release/tests infra/deploy/tests
```

Unit tests mock persistence and Cloudflare. Integration tests (`pytest -m integration`) require PostgreSQL and skip automatically when it is unreachable. Smoke inference tests require explicit `RUN_EMBEDDING_SMOKE=1`. Gateway hardening runtime tests skip when Docker is unavailable.

## CI and GHCR images

GitHub Actions (`.github/workflows/ci.yml`) runs on pull requests and pushes to `main`, and can be started manually (`workflow_dispatch`).

PR / every run:

1. Analysis Service unit tests (no live Cloudflare; `pytest -m "not smoke"`)
2. Report Service tests against ephemeral Postgres 16.6
3. Frontend `oxlint` + production build
4. Gateway NGINX hardening, Compose release, release.json, and deploy-script tests
5. Docker image build checks (analysis, report, gateway)

Publish to GHCR (`publish-ghcr` job) runs only after those checks pass, and only when `github.ref` is `refs/heads/main` for:

- pushes to `main`, or
- manual `workflow_dispatch` selecting the `main` branch

It builds four `linux/amd64` images, smoke-tests the loaded artifacts (`/health` plus migrate `alembic upgrade head`), then pushes **those same images** tagged with the full commit SHA:

| Image | Reference |
|---|---|
| Analysis Service | `ghcr.io/<owner>/<repo>/analysis-service:<full-sha>` |
| Report Service | `ghcr.io/<owner>/<repo>/report-service:<full-sha>` |
| Migrate (same Dockerfile as report) | `ghcr.io/<owner>/<repo>/migrate:<full-sha>` |
| Gateway | `ghcr.io/<owner>/<repo>/gateway:<full-sha>` |

After **all four** pushes succeed and digests are recorded, the same job creates a versioned GitHub Release `release-<full-sha>` with an attached `release.json` manifest (commit SHA + exact digests for every image). Releases are created only when the workflow SHA is still the tip of `origin/main` (stale runs skip promotion). Publishes are serialized (`signalmerge-publish-ghcr`, no cancel). Workflow default permissions stay `contents: read`; the publish job elevates only `contents: write` + `packages: write`.

Auth uses `GITHUB_TOKEN`. Build contexts exclude `.env*` / credential paths via `.dockerignore`; no secret build-args. Digests are written to the job summary. EC2 deployment is not part of this workflow yet.

### Verify a published build

```powershell
# After a green main push / manual workflow, copy the SHA from the Actions run
$sha = "<full-commit-sha>"
$owner = "abhinavpyakurel"
$repo = "signalmerge"   # GHCR names are lowercase

# Optional: authenticate for private packages
# echo $env:GITHUB_TOKEN | docker login ghcr.io -u USERNAME --password-stdin

docker pull "ghcr.io/$owner/$repo/analysis-service:$sha"
docker pull "ghcr.io/$owner/$repo/report-service:$sha"
docker pull "ghcr.io/$owner/$repo/migrate:$sha"
docker pull "ghcr.io/$owner/$repo/gateway:$sha"

# Confirm digest matches the Actions job summary / release.json
docker image inspect --format '{{index .RepoDigests 0}}' "ghcr.io/$owner/$repo/gateway:$sha"

# Quick health smoke (placeholder Cloudflare values; no live inference required for /health)
docker run --rm -p 18002:8002 `
  -e CLOUDFLARE_ACCOUNT_ID=ci-placeholder `
  -e CLOUDFLARE_API_TOKEN=ci-placeholder `
  "ghcr.io/$owner/$repo/analysis-service:$sha"
# then: Invoke-RestMethod http://127.0.0.1:18002/health
```

Also confirm in the GitHub Actions run that **Publish GHCR** listed digests for all four images and that Packages shows the four tags for that commit. Copy those digests into `.env.release` for [Release Compose](#release-compose-ghcr-digest-pins) deploys.

### Verify a GitHub Release manifest

```powershell
$sha = "<full-commit-sha>"
$tag = "release-$sha"

# Inspect the release and download release.json
gh release view $tag
gh release download $tag --pattern release.json --clobber

# Confirm SHA + all four digests (exact references for compose.release.yml)
Get-Content .\release.json
python infra/release/write_release_manifest.py --output .\release.json --validate-only

# Map manifest references into .env.release (example for gateway)
# IMAGE_GATEWAY=<images.gateway.reference from release.json>
```

Expect `release.json` fields: `schema_version`, `release_tag`, `git_sha`, and `images` entries for `analysis-service`, `report-service`, `migrate`, and `gateway` each with `repository`, `tag`, `digest`, and `reference` (`repo@sha256:...`). If a publish run reports **Release promotion skipped (stale)**, images for that SHA may still exist in GHCR, but no Release was created because `main` had moved on.

## API summary

- `GET /health` — gateway (Compose public); each service also has its own internal `/health`
- `POST /api/v1/analyses` — Report Service via gateway (validate, persist pending → call Analysis Service → completed/failed)
- `GET /api/v1/analyses/{id}` — Report Service via gateway (unguessable UUID; non-sensitive fields only)
- `POST /internal/v1/analyze` — Analysis Service (internal only; not routed by the gateway)

Reports: 2–50 items; each `text` nonempty after trim, max 500 characters.

Public upstream failure mapping (via Report Service):

- `503` — Cloudflare quota / rate-limit exhaustion (or Analysis unavailable)
- `504` — embedding / analysis timeout
- `502` — invalid embeddings or unexpected Analysis Service response

## Matching notes (Analysis Service)

- Model: `@cf/baai/bge-small-en-v1.5` (384-d) via Cloudflare Workers AI REST API
- Inputs are sent in HTTPX batches (`EMBEDDING_BATCH_SIZE`, default 50)
- Duplicate groups use cosine similarity >= `SIMILARITY_THRESHOLD` (default 0.85) with union-find
- **Transitive grouping:** if A~B and B~C meet the threshold, A and C share a group even when A~C is below the threshold
- Embeddings must be finite and nonzero; batch counts must match input size
- Failures never fall back to exact-text matching

## Gateway notes

- Public entry (Compose): `http://127.0.0.1:8080` (production: host Caddy → that loopback port over HTTPS)
- Multi-stage image from `web/`: Node builds the SPA, NGINX serves `dist/` and proxies API
- Local config: `web/nginx.conf` (mirrored in `infra/nginx/nginx.conf`)
- Production config: `web/nginx.prod.conf.template` rendered with `TRUSTED_PROXY_IP` at start (`docker-entrypoint.prod.sh`)
- Serves the React UI at `/`; routes `/api/v1/` to Report Service; `/internal/` returns 404
- Forwards `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`
- Production real_ip: trust only `TRUSTED_PROXY_IP`; `X-Forwarded-Proto` honored only from that peer (anti-spoof)
- `client_max_body_size 1m`; general API limit ~10 req/s per client with burst 20
- Production `POST /api/v1/analyses`: per-IP 6 req/min and global 12 req/min → HTTP 429
- Upstream timeouts: connect 5s, send/read 30s

## Persistence notes (Report Service)

- Stack: SQLAlchemy 2 + Psycopg 3 + Alembic
- Table `analyses`: `id` (UUID), `status`, `report_count`, `result` (JSONB), `created_at`, `updated_at`
- Statuses: `pending`, `completed`, `failed`
- DB transactions are committed before/after upstream HTTP calls (never held open across them)
- Original report payloads are not stored; `result` holds analysis output only (`method` is `embedding`)
- Connection pool is bounded (`pool_size` + `max_overflow`, with `pool_pre_ping` and `pool_recycle`)
- Local Compose: `migrate` runs automatically before Report Service starts
- Production Compose: run `migrate` explicitly via `--profile ops` against external `DATABASE_URL`
