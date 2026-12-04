import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.models import AnalysisStatus


class ReportItem(BaseModel):
    id: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1, max_length=500)

    @field_validator("id")
    @classmethod
    def id_must_be_nonempty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("id must be a nonempty string")
        return stripped

    @field_validator("text")
    @classmethod
    def text_must_be_nonempty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("text must be a nonempty string")
        if len(stripped) > 500:
            raise ValueError("text must be at most 500 characters")
        return stripped


class AnalysisRequest(BaseModel):
    reports: list[ReportItem] = Field(..., min_length=2, max_length=50)


class DuplicateGroup(BaseModel):
    report_ids: list[str]
    canonical_text: str


class AnalysisResult(BaseModel):
    """Non-sensitive analysis output. Does not include original report payloads."""

    method: str = Field(
        description=(
            "Duplicate matching method from Analysis Service. "
            "Current producer value is 'embedding'."
        )
    )
    duplicate_groups: list[DuplicateGroup]
    unique_count: int
    duplicate_count: int


# Backward-compatible alias used by the Analysis Service client.
AnalysisResponse = AnalysisResult


class AnalysisRecordResponse(BaseModel):
    id: uuid.UUID
    status: AnalysisStatus
    report_count: int
    result: AnalysisResult | None = None
    created_at: datetime
    updated_at: datetime
