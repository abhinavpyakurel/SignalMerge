"""Embedding-based duplicate matching via cosine similarity and union-find.

Transitive grouping limitation
------------------------------
Pairs with cosine similarity >= SIMILARITY_THRESHOLD are merged with union-find.
Similarity is **not** transitive in the geometric sense: if A~B and B~C both meet
the threshold, A and C are placed in the same duplicate group even when A~C is
below the threshold. Groups can therefore chain through intermediate reports.
This is intentional for connected-component clustering and can over-merge when
thresholds are low or texts form long similarity chains.
"""

from __future__ import annotations

import numpy as np

from app.config import MATCHING_METHOD, SIMILARITY_THRESHOLD
from app.embeddings import CloudflareEmbeddingClient, get_embedding_client
from app.schemas import AnalyzeResponse, DuplicateGroup, ReportItem


class _UnionFind:
    def __init__(self, size: int) -> None:
        self._parent = list(range(size))
        self._rank = [0] * size

    def find(self, index: int) -> int:
        parent = self._parent[index]
        if parent != index:
            self._parent[index] = self.find(parent)
        return self._parent[index]

    def union(self, left: int, right: int) -> None:
        root_left = self.find(left)
        root_right = self.find(right)
        if root_left == root_right:
            return
        if self._rank[root_left] < self._rank[root_right]:
            self._parent[root_left] = root_right
        elif self._rank[root_left] > self._rank[root_right]:
            self._parent[root_right] = root_left
        else:
            self._parent[root_right] = root_left
            self._rank[root_left] += 1


def cosine_similarity_matrix(embeddings: np.ndarray) -> np.ndarray:
    """Return pairwise cosine similarities for L2-normalized rows."""
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    # Caller validates nonzero embeddings; guard anyway for safe division.
    safe_norms = np.where(norms == 0.0, 1.0, norms)
    normalized = embeddings / safe_norms
    return normalized @ normalized.T


def group_by_similarity(
    reports: list[ReportItem],
    embeddings: np.ndarray,
    *,
    threshold: float = SIMILARITY_THRESHOLD,
) -> AnalyzeResponse:
    """Cluster reports whose pairwise cosine similarity is >= threshold."""
    if len(reports) != embeddings.shape[0]:
        raise ValueError("reports and embeddings length mismatch")

    similarities = cosine_similarity_matrix(embeddings)
    forest = _UnionFind(len(reports))
    for i in range(len(reports)):
        for j in range(i + 1, len(reports)):
            if similarities[i, j] >= threshold:
                forest.union(i, j)

    clusters: dict[int, list[int]] = {}
    for index in range(len(reports)):
        root = forest.find(index)
        clusters.setdefault(root, []).append(index)

    # Preserve first-seen root order from input order.
    ordered_clusters = sorted(clusters.values(), key=lambda members: members[0])

    duplicate_groups: list[DuplicateGroup] = []
    for members in ordered_clusters:
        if len(members) < 2:
            continue
        canonical_index = members[0]
        duplicate_groups.append(
            DuplicateGroup(
                report_ids=[reports[i].id for i in members],
                canonical_text=reports[canonical_index].text,
            )
        )

    return AnalyzeResponse(
        method=MATCHING_METHOD,
        duplicate_groups=duplicate_groups,
        unique_count=len(ordered_clusters),
        duplicate_count=sum(len(group.report_ids) for group in duplicate_groups),
    )


async def find_embedding_duplicates(
    reports: list[ReportItem],
    *,
    client: CloudflareEmbeddingClient | None = None,
    threshold: float = SIMILARITY_THRESHOLD,
) -> AnalyzeResponse:
    """Embed report texts and return threshold-based duplicate groups.

    Does not fall back to exact-text matching on provider failure.
    """
    embedding_client = client or get_embedding_client()
    embeddings = await embedding_client.embed_texts([report.text for report in reports])
    return group_by_similarity(reports, embeddings, threshold=threshold)
