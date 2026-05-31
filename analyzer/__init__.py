"""Analyzer package — crypto giveaway tweet legitimacy scoring.

Public API
----------
.. autoclass:: LegitimacyScorer
.. autoclass:: ScoringResult
"""

from __future__ import annotations

from analyzer.legitimacy_scorer import LegitimacyScorer, ScoringResult

__all__: list[str] = [
    "LegitimacyScorer",
    "ScoringResult",
]
