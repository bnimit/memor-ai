"""Similarity units: the store reports cosine; legacy 1−L2 converts exactly."""
from __future__ import annotations

import math

import pytest

from memor.retrieve.similarity import (
    DISPUTE_COSINE_HI,
    DISPUTE_COSINE_LO,
    cosine_in_dispute_band,
    cosine_to_stored_sim,
    stored_sim_to_cosine,
)


def test_identical_vectors_are_cosine_one():
    assert stored_sim_to_cosine(1.0) == 1.0


def test_orthogonal_unit_vectors():
    # L2(orthogonal unit) = √2 → stored_sim = 1 − √2
    sim = 1.0 - math.sqrt(2.0)
    assert stored_sim_to_cosine(sim) == pytest.approx(0.0, abs=1e-9)


def test_round_trip_band_edges():
    for cos in (DISPUTE_COSINE_LO, 0.85, DISPUTE_COSINE_HI - 1e-9):
        sim = cosine_to_stored_sim(cos)
        assert stored_sim_to_cosine(sim) == pytest.approx(cos, abs=1e-9)


def test_dispute_band_includes_lo_excludes_hi():
    assert cosine_in_dispute_band(0.80)
    assert cosine_in_dispute_band(0.85)
    assert not cosine_in_dispute_band(0.92)
    assert not cosine_in_dispute_band(0.79)
    assert not cosine_in_dispute_band(0.95)


def test_default_floor_is_the_old_floor_converted():
    """The units fix must not move the gate: -0.05 on 1-L2 is cosine 0.44875."""
    from memor.retrieve.similarity import DEFAULT_MIN_COSINE
    assert DEFAULT_MIN_COSINE == pytest.approx(stored_sim_to_cosine(-0.05), abs=1e-12)


def test_store_search_reports_cosine(tmp_path):
    """The store's similarity is the dot product of unit vectors, not 1 - L2."""
    from memor.store.sqlite_store import SqliteStore
    from memor.types import Artifact, Scope

    s = SqliteStore(str(tmp_path / "m.db"), dim=2)
    c = math.cos(math.radians(60))  # 0.5
    vecs = {"same": [1.0, 0.0], "sixty": [c, math.sin(math.radians(60))],
            "ortho": [0.0, 1.0]}
    arts = [Artifact(id=i, kind="note", project="p", source="t", text=i,
                     token_count=1, created_at=1.0) for i in vecs]
    s.add_artifacts(arts, list(vecs.values()))
    got = {a.id: sim for a, sim in s.search([1.0, 0.0], Scope(project="p"), k=3)}
    assert got["same"] == pytest.approx(1.0, abs=1e-6)
    assert got["sixty"] == pytest.approx(0.5, abs=1e-6)
    assert got["ortho"] == pytest.approx(0.0, abs=1e-6)
