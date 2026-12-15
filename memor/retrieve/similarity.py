"""Similarity units.

The store reports **true cosine** for every vector search. It did not always:
until December 2026 it returned ``1 - L2`` (sqlite-vec's ``vec0`` tables use
Euclidean distance by default) while the code and comments called that number
cosine. Embeddings are unit-length, so the two scales rank identically, but a
threshold written in one and read in the other is wrong, and some were: a
dedup at "0.92" was really asking for cosine 0.997.

The legacy converters stay for reading numbers recorded on the old scale,
such as sweeps quoted in comments and ``sim`` fields in older recall logs.
"""
from __future__ import annotations

import math

#: Inclusive lower bound (true cosine) for soft disputes.
DISPUTE_COSINE_LO = 0.80
#: Exclusive upper bound — at/above this is exact dedup, not a dispute.
DISPUTE_COSINE_HI = 0.92

#: Default dense relevance floor, in true cosine.
#:
#: This is exactly the old ``1 - L2`` floor of -0.05, converted, so the gate
#: admits the same candidates it always did. It was swept and chosen on that
#: scale; see ``memor.recall.DEFAULT_MIN_SIMILARITY``. Moving it is a separate,
#: measured decision -- this constant only makes the number honest.
DEFAULT_MIN_COSINE = 0.44875


def l2_to_cosine(distance: float) -> float:
    """Cosine for a Euclidean distance between unit vectors: 1 - d²/2."""
    d = float(distance)
    return 1.0 - (d * d) / 2.0


def stored_sim_to_cosine(stored_sim: float) -> float:
    """Convert a legacy ``1 - L2`` score to cosine.

    For unit vectors, L2 = √(2 − 2 cos θ), so
    ``stored_sim = 1 − L2`` ⇒ ``cos = 1 − (1 − stored_sim)² / 2``.
    """
    return l2_to_cosine(1.0 - float(stored_sim))


def cosine_to_stored_sim(cosine: float) -> float:
    """Inverse of :func:`stored_sim_to_cosine`: cosine to the legacy scale."""
    cos = max(-1.0, min(1.0, float(cosine)))
    l2 = math.sqrt(max(0.0, 2.0 - 2.0 * cos))
    return 1.0 - l2


def cosine_in_dispute_band(cosine: float) -> bool:
    """True when a store similarity (true cosine) is in [LO, HI)."""
    return DISPUTE_COSINE_LO <= float(cosine) < DISPUTE_COSINE_HI
