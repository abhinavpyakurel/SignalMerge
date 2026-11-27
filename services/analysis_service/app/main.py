from fastapi import FastAPI

from app.matching import find_exact_duplicates
from app.schemas import AnalyzeRequest, AnalyzeResponse

app = FastAPI(title="SignalMerge Analysis Service", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "analysis-service"}


@app.post("/internal/v1/analyze", response_model=AnalyzeResponse)
async def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    """Accept internal analysis requests and return exact-text duplicate groups."""
    return find_exact_duplicates(request.reports)
