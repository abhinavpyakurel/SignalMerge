import os


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


ANALYSIS_SERVICE_URL = os.getenv(
    "ANALYSIS_SERVICE_URL",
    "http://127.0.0.1:8002",
).rstrip("/")

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge",
)

# Bounded SQLAlchemy pool (shared by local and production Compose).
# Max open connections ≈ DB_POOL_SIZE + DB_MAX_OVERFLOW.
DB_POOL_SIZE = _env_int("DB_POOL_SIZE", 5)
DB_MAX_OVERFLOW = _env_int("DB_MAX_OVERFLOW", 5)
DB_POOL_TIMEOUT = _env_int("DB_POOL_TIMEOUT", 30)
DB_POOL_RECYCLE = _env_int("DB_POOL_RECYCLE", 1800)

# Explicit HTTP timeouts for upstream Analysis Service calls.
# Read budget must cover Cloudflare embedding latency under the gateway proxy timeout.
HTTP_CONNECT_TIMEOUT_SECONDS = 2.0
HTTP_READ_TIMEOUT_SECONDS = 25.0
