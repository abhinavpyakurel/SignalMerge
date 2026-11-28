import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from app.models import Analysis, AnalysisStatus
from app.schemas import AnalysisResult, DuplicateGroup


@pytest.fixture
def sample_result() -> AnalysisResult:
    return AnalysisResult(
        method="embedding",
        duplicate_groups=[
            DuplicateGroup(report_ids=["r1", "r2"], canonical_text="Server is down")
        ],
        unique_count=2,
        duplicate_count=2,
    )


@pytest.fixture
def pending_analysis() -> Analysis:
    now = datetime.now(timezone.utc)
    return Analysis(
        id=uuid.uuid4(),
        status=AnalysisStatus.PENDING.value,
        report_count=3,
        result=None,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def mock_repository(pending_analysis: Analysis, sample_result: AnalysisResult):
    """Stub persistence so unit tests do not require PostgreSQL."""

    def complete(analysis_id: uuid.UUID, result: dict) -> Analysis:
        return Analysis(
            id=analysis_id,
            status=AnalysisStatus.COMPLETED.value,
            report_count=pending_analysis.report_count,
            result=result,
            created_at=pending_analysis.created_at,
            updated_at=datetime.now(timezone.utc),
        )

    def fail(analysis_id: uuid.UUID) -> Analysis:
        return Analysis(
            id=analysis_id,
            status=AnalysisStatus.FAILED.value,
            report_count=pending_analysis.report_count,
            result=None,
            created_at=pending_analysis.created_at,
            updated_at=datetime.now(timezone.utc),
        )

    with (
        patch(
            "app.repository.create_pending_analysis",
            return_value=pending_analysis,
        ) as create_mock,
        patch(
            "app.repository.mark_analysis_completed",
            side_effect=complete,
        ) as complete_mock,
        patch(
            "app.repository.mark_analysis_failed",
            side_effect=fail,
        ) as fail_mock,
        patch("app.repository.get_analysis") as get_mock,
    ):
        yield {
            "pending": pending_analysis,
            "sample_result": sample_result,
            "create": create_mock,
            "complete": complete_mock,
            "fail": fail_mock,
            "get": get_mock,
        }
