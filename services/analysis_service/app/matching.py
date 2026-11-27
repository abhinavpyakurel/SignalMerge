from collections import OrderedDict

from app.schemas import AnalyzeResponse, DuplicateGroup, ReportItem


def find_exact_duplicates(reports: list[ReportItem]) -> AnalyzeResponse:
    """Group reports by exact stripped text. Temporary non-AI matching method."""
    groups: OrderedDict[str, list[str]] = OrderedDict()
    for report in reports:
        groups.setdefault(report.text, []).append(report.id)

    duplicate_groups = [
        DuplicateGroup(report_ids=ids, canonical_text=text)
        for text, ids in groups.items()
        if len(ids) >= 2
    ]

    return AnalyzeResponse(
        method="exact",
        duplicate_groups=duplicate_groups,
        unique_count=len(groups),
        duplicate_count=sum(len(group.report_ids) for group in duplicate_groups),
    )
