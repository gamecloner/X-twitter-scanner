"""Curated search queries optimized for discovering crypto giveaways on Twitter/X.

Each query leverages Twitter's advanced search operators to maximise
signal-to-noise ratio while staying within rate-limit budgets.
"""

from typing import Final

# ---------------------------------------------------------------------------
# Search queries
# ---------------------------------------------------------------------------
# These queries are designed to surface *original* tweets (not retweets)
# written in English that announce crypto-related giveaways, airdrops,
# contests, and competitions.  Periodically review and adjust the list
# based on evolving scam/spam patterns and new token tickers.
# ---------------------------------------------------------------------------

SEARCH_QUERIES: Final[list[str]] = [
    '"crypto giveaway" -is:retweet lang:en',
    '"airdrop" (crypto OR token OR NFT) -is:retweet lang:en',
    '"$BTC giveaway" OR "$ETH giveaway" OR "$SOL giveaway" lang:en',
    '"NFT giveaway" -is:retweet lang:en',
    '"win crypto" OR "free crypto" -is:retweet lang:en',
    '"trading competition" (crypto OR exchange) lang:en',
    '"RT to win" (crypto OR token OR NFT) lang:en',
    '"crypto contest" OR "crypto challenge" lang:en',
    '"token giveaway" -is:retweet lang:en',
    '"USDT giveaway" OR "USDC giveaway" lang:en',
]

# Maximum number of tweets to retrieve per query.
MAX_RESULTS_PER_QUERY: Final[int] = 20
