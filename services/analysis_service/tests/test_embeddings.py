from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import numpy as np
import pytest

from app.embeddings import CloudflareEmbeddingClient
from app.exceptions import (
    EmbeddingQuotaError,
    EmbeddingRequestError,
    EmbeddingTimeoutError,
    InvalidEmbeddingError,
)


def _embedding_payload(vectors: list[list[float]]) -> dict:
    return {
        "success": True,
        "result": {
            "shape": [len(vectors), len(vectors[0])],
            "data": vectors,
        },
        "errors": [],
        "messages": [],
    }


def _vector(seed: int, dims: int = 384) -> list[float]:
    rng = np.random.default_rng(seed)
    values = rng.normal(size=dims)
    values = values / np.linalg.norm(values)
    return values.astype(float).tolist()


@pytest.mark.asyncio
async def test_embed_texts_batches_and_validates() -> None:
    batch_one = [_vector(1), _vector(2)]
    batch_two = [_vector(3)]
    responses = [
        httpx.Response(
            200,
            json=_embedding_payload(batch_one),
            request=httpx.Request("POST", "https://example.test"),
        ),
        httpx.Response(
            200,
            json=_embedding_payload(batch_two),
            request=httpx.Request("POST", "https://example.test"),
        ),
    ]

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post = AsyncMock(side_effect=responses)

    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=2)
    with (
        patch("app.embeddings.httpx.AsyncClient", return_value=mock_client),
        patch(
            "app.embeddings.cloudflare_run_url",
            return_value="https://example.test/run",
        ),
    ):
        matrix = await client.embed_texts(["a", "b", "c"])

    assert matrix.shape == (3, 384)
    assert mock_client.post.await_count == 2
    first_payload = mock_client.post.await_args_list[0].kwargs["json"]
    second_payload = mock_client.post.await_args_list[1].kwargs["json"]
    assert first_payload == {"text": ["a", "b"]}
    assert second_payload == {"text": ["c"]}


@pytest.mark.asyncio
async def test_embed_texts_timeout() -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.side_effect = httpx.ReadTimeout("timed out")

    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=10)
    with (
        patch("app.embeddings.httpx.AsyncClient", return_value=mock_client),
        patch(
            "app.embeddings.cloudflare_run_url",
            return_value="https://example.test/run",
        ),
    ):
        with pytest.raises(EmbeddingTimeoutError):
            await client.embed_texts(["a", "b"])


@pytest.mark.asyncio
async def test_embed_texts_quota_http_429() -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = httpx.Response(
        429,
        json={"success": False, "errors": [{"message": "rate limit exceeded"}]},
        request=httpx.Request("POST", "https://example.test"),
    )

    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=10)
    with (
        patch("app.embeddings.httpx.AsyncClient", return_value=mock_client),
        patch(
            "app.embeddings.cloudflare_run_url",
            return_value="https://example.test/run",
        ),
    ):
        with pytest.raises(EmbeddingQuotaError):
            await client.embed_texts(["a", "b"])


@pytest.mark.asyncio
async def test_embed_texts_rejects_batch_count_mismatch() -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = httpx.Response(
        200,
        json=_embedding_payload([_vector(1)]),
        request=httpx.Request("POST", "https://example.test"),
    )

    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=10)
    with (
        patch("app.embeddings.httpx.AsyncClient", return_value=mock_client),
        patch(
            "app.embeddings.cloudflare_run_url",
            return_value="https://example.test/run",
        ),
    ):
        with pytest.raises(InvalidEmbeddingError, match="Batch embedding count"):
            await client.embed_texts(["a", "b"])


def test_validate_embedding_matrix_rejects_non_finite() -> None:
    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=10)
    matrix = np.asarray([_vector(1), _vector(2)], dtype=np.float64)
    matrix[0, 0] = np.nan
    with pytest.raises(InvalidEmbeddingError, match="finite"):
        client._validate_embedding_matrix(matrix, expected_count=2)


@pytest.mark.asyncio
async def test_embed_texts_rejects_zero_vector() -> None:
    zero = [0.0] * 384
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = httpx.Response(
        200,
        json=_embedding_payload([zero, _vector(2)]),
        request=httpx.Request("POST", "https://example.test"),
    )

    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=10)
    with (
        patch("app.embeddings.httpx.AsyncClient", return_value=mock_client),
        patch(
            "app.embeddings.cloudflare_run_url",
            return_value="https://example.test/run",
        ),
    ):
        with pytest.raises(InvalidEmbeddingError, match="nonzero"):
            await client.embed_texts(["a", "b"])


@pytest.mark.asyncio
async def test_embed_texts_provider_http_error() -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = httpx.Response(
        500,
        json={"success": False, "errors": [{"message": "internal"}]},
        request=httpx.Request("POST", "https://example.test"),
    )

    client = CloudflareEmbeddingClient(api_token="test-token", batch_size=10)
    with (
        patch("app.embeddings.httpx.AsyncClient", return_value=mock_client),
        patch(
            "app.embeddings.cloudflare_run_url",
            return_value="https://example.test/run",
        ),
    ):
        with pytest.raises(EmbeddingRequestError, match="HTTP 500"):
            await client.embed_texts(["a", "b"])
