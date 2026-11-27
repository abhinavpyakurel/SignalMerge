import os

ANALYSIS_SERVICE_URL = os.getenv(
    "ANALYSIS_SERVICE_URL",
    "http://127.0.0.1:8002",
).rstrip("/")

# Explicit HTTP timeouts for upstream Analysis Service calls.
HTTP_CONNECT_TIMEOUT_SECONDS = 2.0
HTTP_READ_TIMEOUT_SECONDS = 5.0
