import os

ANALYSIS_SERVICE_URL = os.getenv(
    "ANALYSIS_SERVICE_URL",
    "http://127.0.0.1:8002",
).rstrip("/")

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://signalmerge:signalmerge@127.0.0.1:5432/signalmerge",
)

# Explicit HTTP timeouts for upstream Analysis Service calls.
# Read budget must cover Cloudflare embedding latency under the gateway proxy timeout.
HTTP_CONNECT_TIMEOUT_SECONDS = 2.0
HTTP_READ_TIMEOUT_SECONDS = 25.0
