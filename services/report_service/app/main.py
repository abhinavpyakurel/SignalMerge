from fastapi import FastAPI

from app.clients.analysis import AnalysisServiceClient
from app.schemas import AnalysisRequest, AnalysisResponse

app = FastAPI(title="SignalMerge Report Service", version="0.1.0")
analysis_client = AnalysisServiceClient()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "report-service"}


@app.post("/api/v1/analyses", response_model=AnalysisResponse)
async def create_analysis(request: AnalysisRequest) -> AnalysisResponse:
    """Validate reports, orchestrate analysis over HTTP, return results."""
    return await analysis_client.analyze(request)
