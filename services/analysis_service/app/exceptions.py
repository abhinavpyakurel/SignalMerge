class EmbeddingError(Exception):
    """Base class for embedding provider failures."""


class EmbeddingTimeoutError(EmbeddingError):
    """Cloudflare Workers AI request timed out."""


class EmbeddingQuotaError(EmbeddingError):
    """Cloudflare Workers AI quota or rate limit exhausted."""


class InvalidEmbeddingError(EmbeddingError):
    """Provider returned malformed, non-finite, or zero embeddings."""


class EmbeddingRequestError(EmbeddingError):
    """Unexpected Cloudflare Workers AI HTTP or payload failure."""
