import uuid

from fastapi import FastAPI, HTTPException

from app import repository
from app.clients.analysis import AnalysisServiceClient
from app.schemas import AnalysisRecordResponse, AnalysisRequest, AnalysisResult

app = FastAPI(title="SignalMerge Report Service", version="0.1.0")
analysis_client = AnalysisServiceClient()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "report-service"}


@app.post("/api/v1/analyses", response_model=AnalysisRecordResponse)
async def create_analysis(request: AnalysisRequest) -> AnalysisRecordResponse:
    """Validate reports, persist lifecycle, orchestrate analysis over HTTP."""
    # Short-lived write: pending row is committed before any upstream HTTP call.
    pending = repository.create_pending_analysis(report_count=len(request.reports))

    try:
        result = await analysis_client.analyze(request)
    except HTTPException:
        # Short-lived write: mark failed after the HTTP call has finished.
        repository.mark_analysis_failed(pending.id)
        raise

    # Short-lived write: mark completed after the HTTP call has finished.
    completed = repository.mark_analysis_completed(
        pending.id,
        result=result.model_dump(),
    )
    return _to_record_response(completed)


@app.get("/api/v1/analyses/{analysis_id}", response_model=AnalysisRecordResponse)
async def get_analysis(analysis_id: uuid.UUID) -> AnalysisRecordResponse:
    """Fetch a persisted analysis by unguessable UUID. Returns non-sensitive fields only."""
    analysis = repository.get_analysis(analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return _to_record_response(analysis)


def _to_record_response(analysis) -> AnalysisRecordResponse:
    result = None
    if analysis.result is not None:
        result = AnalysisResult.model_validate(analysis.result)
    return AnalysisRecordResponse(
        id=analysis.id,
        status=analysis.status,
        report_count=analysis.report_count,
        result=result,
        created_at=analysis.created_at,
        updated_at=analysis.updated_at,
    )
