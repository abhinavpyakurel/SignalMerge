from pydantic import BaseModel, Field, field_validator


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


class AnalyzeRequest(BaseModel):
    reports: list[ReportItem] = Field(..., min_length=2, max_length=50)


class DuplicateGroup(BaseModel):
    report_ids: list[str]
    canonical_text: str


class AnalyzeResponse(BaseModel):
    method: str = Field(
        description=(
            "Duplicate matching method. Analysis Service returns 'embedding' "
            "(Cloudflare Workers AI BGE cosine similarity)."
        )
    )
    duplicate_groups: list[DuplicateGroup]
    unique_count: int
    duplicate_count: int
