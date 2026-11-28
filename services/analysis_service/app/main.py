from fastapi import FastAPI, HTTPException

from app.exceptions import (
    EmbeddingQuotaError,
    EmbeddingRequestError,
    EmbeddingTimeoutError,
    InvalidEmbeddingError,
)
from app.matching import find_embedding_duplicates
from app.schemas import AnalyzeRequest, AnalyzeResponse

app = FastAPI(title="SignalMerge Analysis Service", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "analysis-service"}


@app.post("/internal/v1/analyze", response_model=AnalyzeResponse)
async def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    """Accept internal analysis requests and return embedding-based duplicate groups.

    Provider failures are returned as explicit HTTP errors. There is no silent
    fallback to exact-text matching.
    """
    try:
        return await find_embedding_duplicates(request.reports)
    except EmbeddingTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except EmbeddingQuotaError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InvalidEmbeddingError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except EmbeddingRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RuntimeError as exc:
        # Missing credentials / misconfiguration — treat as unavailable.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
