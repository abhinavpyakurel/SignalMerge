import os


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


APP_ENV = os.getenv("APP_ENV", "production")

# Cloudflare Workers AI credentials (required at runtime for embedding calls).
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
EMBEDDING_MODEL = os.getenv(
    "EMBEDDING_MODEL",
    "@cf/baai/bge-small-en-v1.5",
).strip()

SIMILARITY_THRESHOLD = _float_env("SIMILARITY_THRESHOLD", 0.85)
EMBEDDING_BATCH_SIZE = _int_env("EMBEDDING_BATCH_SIZE", 50)
EMBEDDING_DIMENSIONS = 384

HTTP_CONNECT_TIMEOUT_SECONDS = _float_env("HTTP_CONNECT_TIMEOUT_SECONDS", 5.0)
HTTP_READ_TIMEOUT_SECONDS = _float_env("HTTP_READ_TIMEOUT_SECONDS", 30.0)

MATCHING_METHOD = "embedding"


def cloudflare_run_url() -> str:
    account_id = _require_env("CLOUDFLARE_ACCOUNT_ID")
    model = EMBEDDING_MODEL.lstrip("/")
    return (
        f"https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/ai/run/{model}"
    )


def require_cloudflare_credentials() -> tuple[str, str]:
    return _require_env("CLOUDFLARE_ACCOUNT_ID"), _require_env("CLOUDFLARE_API_TOKEN")
