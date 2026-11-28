from __future__ import annotations

import numpy as np

from app.matching import cosine_similarity_matrix, group_by_similarity
from app.schemas import ReportItem


def test_cosine_similarity_matrix_self_similarity() -> None:
    matrix = np.eye(3, 384)
    similarities = cosine_similarity_matrix(matrix)
    assert similarities.shape == (3, 3)
    assert np.allclose(np.diag(similarities), 1.0)


def test_group_by_similarity_finds_near_duplicates(unit_vectors: np.ndarray) -> None:
    reports = [
        ReportItem(id="r1", text="Server is down"),
        ReportItem(id="r2", text="The server went down"),
        ReportItem(id="r3", text="Login fails"),
    ]
    result = group_by_similarity(reports, unit_vectors, threshold=0.9)
    assert result.method == "embedding"
    assert result.unique_count == 2
    assert result.duplicate_count == 2
    assert result.duplicate_groups[0].report_ids == ["r1", "r2"]
    assert result.duplicate_groups[0].canonical_text == "Server is down"


def test_group_by_similarity_all_unique_at_high_threshold(
    unit_vectors: np.ndarray,
) -> None:
    reports = [
        ReportItem(id="a", text="one"),
        ReportItem(id="b", text="two"),
        ReportItem(id="c", text="three"),
    ]
    result = group_by_similarity(reports, unit_vectors, threshold=0.9999)
    assert result.duplicate_groups == []
    assert result.unique_count == 3
    assert result.duplicate_count == 0


def test_union_find_transitive_chaining() -> None:
    """A~B and B~C above threshold places A and C together (documented limitation)."""
    reports = [
        ReportItem(id="a", text="alpha"),
        ReportItem(id="b", text="beta"),
        ReportItem(id="c", text="gamma"),
    ]
    # A·B and B·C are high; A·C is below the threshold but still grouped.
    embeddings = np.zeros((3, 384), dtype=np.float64)
    embeddings[0, 0] = 1.0
    embeddings[0, 1] = 0.0
    embeddings[1, 0] = 0.8
    embeddings[1, 1] = 0.6
    embeddings[2, 0] = 0.6
    embeddings[2, 1] = 0.8
    embeddings = embeddings / np.linalg.norm(embeddings, axis=1, keepdims=True)

    similarities = cosine_similarity_matrix(embeddings)
    assert similarities[0, 1] >= 0.75
    assert similarities[1, 2] >= 0.75
    assert similarities[0, 2] < 0.75

    result = group_by_similarity(reports, embeddings, threshold=0.75)
    assert len(result.duplicate_groups) == 1
    assert result.duplicate_groups[0].report_ids == ["a", "b", "c"]
    assert result.unique_count == 1
