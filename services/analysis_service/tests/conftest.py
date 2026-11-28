from __future__ import annotations

import numpy as np
import pytest


@pytest.fixture
def unit_vectors() -> np.ndarray:
    """Three 384-d vectors: v0≈v1 (near-duplicates), v2 orthogonal-ish."""
    rng = np.random.default_rng(42)
    base = rng.normal(size=384)
    base = base / np.linalg.norm(base)
    near = base + rng.normal(scale=0.01, size=384)
    near = near / np.linalg.norm(near)
    other = rng.normal(size=384)
    other = other / np.linalg.norm(other)
    return np.vstack([base, near, other])
