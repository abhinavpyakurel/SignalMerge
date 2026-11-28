import httpx
from fastapi import HTTPException

from app.config import (
    ANALYSIS_SERVICE_URL,
    HTTP_CONNECT_TIMEOUT_SECONDS,
    HTTP_READ_TIMEOUT_SECONDS,
)
from app.schemas import AnalysisRequest, AnalysisResponse


class AnalysisServiceClient:
    def __init__(self, base_url: str = ANALYSIS_SERVICE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = httpx.Timeout(
            connect=HTTP_CONNECT_TIMEOUT_SECONDS,
            read=HTTP_READ_TIMEOUT_SECONDS,
            write=HTTP_READ_TIMEOUT_SECONDS,
            pool=HTTP_CONNECT_TIMEOUT_SECONDS,
        )

    async def analyze(self, request: AnalysisRequest) -> AnalysisResponse:
        url = f"{self.base_url}/internal/v1/analyze"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json=request.model_dump())
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=504,
                detail="Analysis Service request timed out",
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=502,
                detail="Analysis Service is unreachable",
            ) from exc

        # Preserve upstream timeout / quota unavailability for the public API.
        if response.status_code in (503, 504):
            detail = "Analysis Service is temporarily unavailable"
            if response.status_code == 504:
                detail = "Analysis Service request timed out"
            raise HTTPException(status_code=response.status_code, detail=detail)

        if response.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail="Analysis Service returned an unexpected response",
            )

        try:
            return AnalysisResponse.model_validate(response.json())
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail="Analysis Service returned an invalid response",
            ) from exc
