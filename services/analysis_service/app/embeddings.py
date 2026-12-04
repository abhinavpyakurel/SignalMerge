from __future__ import annotations

from typing import Any

import httpx
import numpy as np

from app.config import (
    CLOUDFLARE_API_TOKEN,
    EMBEDDING_BATCH_SIZE,
    EMBEDDING_DIMENSIONS,
    HTTP_CONNECT_TIMEOUT_SECONDS,
    HTTP_READ_TIMEOUT_SECONDS,
    cloudflare_run_url,
    require_cloudflare_credentials,
)
from app.exceptions import (
    EmbeddingQuotaError,
    EmbeddingRequestError,
    EmbeddingTimeoutError,
    InvalidEmbeddingError,
)


class CloudflareEmbeddingClient:
    """HTTPX client for Cloudflare Workers AI BGE embeddings with batched inputs."""

    def __init__(
        self,
        *,
        api_token: str | None = None,
        batch_size: int = EMBEDDING_BATCH_SIZE,
        expected_dimensions: int = EMBEDDING_DIMENSIONS,
    ) -> None:
        if api_token is None:
            _, api_token = require_cloudflare_credentials()
        self._api_token = api_token
        self._batch_size = batch_size
        self._expected_dimensions = expected_dimensions
        self._timeout = httpx.Timeout(
            connect=HTTP_CONNECT_TIMEOUT_SECONDS,
            read=HTTP_READ_TIMEOUT_SECONDS,
            write=HTTP_READ_TIMEOUT_SECONDS,
            pool=HTTP_CONNECT_TIMEOUT_SECONDS,
        )

    async def embed_texts(self, texts: list[str]) -> np.ndarray:
        if not texts:
            raise InvalidEmbeddingError("Cannot embed an empty text list")
        if self._batch_size < 1:
            raise InvalidEmbeddingError("EMBEDDING_BATCH_SIZE must be at least 1")

        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for start in range(0, len(texts), self._batch_size):
                batch = texts[start : start + self._batch_size]
                batch_vectors = await self._embed_batch(client, batch)
                vectors.extend(batch_vectors)

        if len(vectors) != len(texts):
            raise InvalidEmbeddingError(
                f"Embedding count mismatch: expected {len(texts)}, got {len(vectors)}"
            )

        array = np.asarray(vectors, dtype=np.float64)
        self._validate_embedding_matrix(array, expected_count=len(texts))
        return array

    async def _embed_batch(
        self,
        client: httpx.AsyncClient,
        texts: list[str],
    ) -> list[list[float]]:
        url = cloudflare_run_url()
        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }
        try:
            response = await client.post(url, headers=headers, json={"text": texts})
        except httpx.TimeoutException as exc:
            raise EmbeddingTimeoutError(
                "Cloudflare Workers AI embedding request timed out"
            ) from exc
        except httpx.RequestError as exc:
            raise EmbeddingRequestError(
                "Cloudflare Workers AI embedding request failed"
            ) from exc

        if response.status_code == 429:
            raise EmbeddingQuotaError(
                "Cloudflare Workers AI quota or rate limit exhausted"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise InvalidEmbeddingError(
                "Cloudflare Workers AI returned non-JSON body"
            ) from exc

        if self._is_quota_payload(response.status_code, payload):
            raise EmbeddingQuotaError(
                "Cloudflare Workers AI quota or rate limit exhausted"
            )

        if response.status_code != 200:
            raise EmbeddingRequestError(
                f"Cloudflare Workers AI returned HTTP {response.status_code}"
            )

        data = self._extract_embedding_data(payload)
        if len(data) != len(texts):
            raise InvalidEmbeddingError(
                f"Batch embedding count mismatch: expected {len(texts)}, got {len(data)}"
            )
        return data

    def _extract_embedding_data(self, payload: Any) -> list[list[float]]:
        if not isinstance(payload, dict):
            raise InvalidEmbeddingError("Embedding response must be a JSON object")

        if payload.get("success") is False:
            raise EmbeddingRequestError("Cloudflare Workers AI reported success=false")

        result = payload.get("result", payload)
        if not isinstance(result, dict):
            raise InvalidEmbeddingError("Embedding result must be an object")

        data = result.get("data")
        if not isinstance(data, list) or not data:
            raise InvalidEmbeddingError("Embedding result.data must be a nonempty list")

        vectors: list[list[float]] = []
        for index, item in enumerate(data):
            if not isinstance(item, list) or not item:
                raise InvalidEmbeddingError(
                    f"Embedding at index {index} must be a nonempty list"
                )
            try:
                vector = [float(value) for value in item]
            except (TypeError, ValueError) as exc:
                raise InvalidEmbeddingError(
                    f"Embedding at index {index} contains non-numeric values"
                ) from exc
            vectors.append(vector)
        return vectors

    def _validate_embedding_matrix(
        self,
        matrix: np.ndarray,
        *,
        expected_count: int,
    ) -> None:
        if matrix.ndim != 2:
            raise InvalidEmbeddingError("Embeddings must form a 2-D matrix")
        if matrix.shape[0] != expected_count:
            raise InvalidEmbeddingError(
                f"Embedding count mismatch: expected {expected_count}, got {matrix.shape[0]}"
            )
        if matrix.shape[1] != self._expected_dimensions:
            raise InvalidEmbeddingError(
                f"Embedding dimension mismatch: expected {self._expected_dimensions}, "
                f"got {matrix.shape[1]}"
            )
        if not np.isfinite(matrix).all():
            raise InvalidEmbeddingError("Embeddings must be finite (no NaN/Inf)")
        norms = np.linalg.norm(matrix, axis=1)
        if np.any(norms <= 0.0):
            raise InvalidEmbeddingError("Embeddings must be nonzero vectors")

    @staticmethod
    def _is_quota_payload(status_code: int, payload: Any) -> bool:
        if status_code == 429:
            return True
        if not isinstance(payload, dict):
            return False

        tokens = []
        errors = payload.get("errors")
        if isinstance(errors, list):
            for item in errors:
                if isinstance(item, dict):
                    tokens.append(str(item.get("message", "")))
                    tokens.append(str(item.get("code", "")))
                else:
                    tokens.append(str(item))
        messages = payload.get("messages")
        if isinstance(messages, list):
            tokens.extend(str(item) for item in messages)

        joined = " ".join(tokens).lower()
        return any(
            marker in joined
            for marker in ("quota", "rate limit", "ratelimit", "too many requests")
        )


# Lazily constructed so unit tests can run without Cloudflare credentials.
_default_client: CloudflareEmbeddingClient | None = None


def get_embedding_client() -> CloudflareEmbeddingClient:
    global _default_client
    if _default_client is None:
        # Touch token presence without logging secrets.
        if not CLOUDFLARE_API_TOKEN:
            require_cloudflare_credentials()
        _default_client = CloudflareEmbeddingClient()
    return _default_client
