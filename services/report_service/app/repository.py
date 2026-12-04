"""Short-lived DB sessions for analysis persistence.

Each helper opens its own session, commits, and closes before returning.
Callers must not keep a transaction open across HTTP calls.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Analysis, AnalysisStatus


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def create_pending_analysis(report_count: int) -> Analysis:
    with SessionLocal() as session:
        analysis = Analysis(
            id=uuid.uuid4(),
            status=AnalysisStatus.PENDING.value,
            report_count=report_count,
            result=None,
        )
        session.add(analysis)
        session.commit()
        session.refresh(analysis)
        session.expunge(analysis)
        return analysis


def mark_analysis_completed(analysis_id: uuid.UUID, result: dict) -> Analysis:
    with SessionLocal() as session:
        analysis = session.get(Analysis, analysis_id)
        if analysis is None:
            raise LookupError(f"Analysis {analysis_id} not found")
        analysis.status = AnalysisStatus.COMPLETED.value
        analysis.result = result
        analysis.updated_at = _utcnow()
        session.commit()
        session.refresh(analysis)
        session.expunge(analysis)
        return analysis


def mark_analysis_failed(analysis_id: uuid.UUID) -> Analysis:
    with SessionLocal() as session:
        analysis = session.get(Analysis, analysis_id)
        if analysis is None:
            raise LookupError(f"Analysis {analysis_id} not found")
        analysis.status = AnalysisStatus.FAILED.value
        analysis.result = None
        analysis.updated_at = _utcnow()
        session.commit()
        session.refresh(analysis)
        session.expunge(analysis)
        return analysis


def get_analysis(analysis_id: uuid.UUID) -> Analysis | None:
    with SessionLocal() as session:
        analysis = session.execute(
            select(Analysis).where(Analysis.id == analysis_id)
        ).scalar_one_or_none()
        if analysis is not None:
            session.expunge(analysis)
        return analysis
