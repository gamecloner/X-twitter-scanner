"""Scanner package — Twitter/X crypto-giveaway discovery.

Public API
----------
.. autoclass:: TwikitScanner
.. autoclass:: TweepyScanner
.. autoclass:: ScannerFactory
.. data:: SEARCH_QUERIES
"""

from .search_queries import MAX_RESULTS_PER_QUERY, SEARCH_QUERIES
from .twitter_scanner import ScannerFactory, TweepyScanner, TwikitScanner

__all__ = [
    "TwikitScanner",
    "TweepyScanner",
    "ScannerFactory",
    "SEARCH_QUERIES",
    "MAX_RESULTS_PER_QUERY",
]
