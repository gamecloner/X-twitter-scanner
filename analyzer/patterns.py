"""Scam detection patterns, keywords, and known entities.

This module contains all the static data used by the LegitimacyScorer to
evaluate whether a crypto giveaway tweet is legitimate or a scam.  The data
is organised into several categories:

* **SCAM_PHRASES** – plain-text phrases whose presence in a tweet is a
  strong red flag.
* **SCAM_PATTERNS** – compiled regular-expression objects that catch more
  nuanced or variable scam language.
* **IMPERSONATION_TARGETS** – lowercased names of well-known crypto
  personalities that scammers frequently impersonate.
* **TRUSTED_ACCOUNTS** – lowercased Twitter handles of legitimate,
  well-known crypto projects and exchanges.
* **SUSPICIOUS_URL_PATTERNS** – compiled regular-expression objects that
  flag domains / URL structures commonly used by scammers.
* **LEGIT_INDICATORS** – phrases that suggest the giveaway has legitimate
  structure (official rules, deadlines, sponsorships, etc.).
"""

from __future__ import annotations

import re
from typing import Final

# ---------------------------------------------------------------------------
# Red-flag phrases — strongly indicate a scam
# ---------------------------------------------------------------------------
SCAM_PHRASES: Final[list[str]] = [
    # -- requests to send crypto --
    "send eth",
    "send btc",
    "send sol",
    "send usdt",
    "send crypto",
    "deposit first",
    "send first",
    "pay first",
    # -- unrealistic return promises --
    "double your",
    "triple your",
    "10x your",
    "100x guaranteed",
    "1000x",
    "guaranteed return",
    "guaranteed profit",
    # -- wallet / key harvesting --
    "connect wallet",
    "connect your wallet",
    "verify your wallet",
    "enter seed phrase",
    "private key",
    "seed phrase",
    "drop your wallet",
    "paste your wallet",
    "share your wallet",
    "dm me your",
    "send me your",
    # -- artificial urgency --
    "act now",
    "hurry up",
    "last chance",
    "only minutes left",
    "limited spots",
    "first 100 people",
    "first 50",
    # -- hidden fee scams --
    "verification fee",
    "gas fee required",
    "small fee",
    "activation fee",
    "processing fee",
    # -- pressure to claim --
    "claim now before",
    "claim immediately",
]

# ---------------------------------------------------------------------------
# Compiled regex patterns for more complex scam detection
# ---------------------------------------------------------------------------
_RAW_SCAM_PATTERNS: Final[list[str]] = [
    r"send\s+\d+\.?\d*\s*(?:ETH|BTC|SOL|USDT|BNB).*(?:get|receive|back)",
    r"double\s+your\s+(?:crypto|ETH|BTC|SOL|investment|money)",
    r"(?:drop|paste|share|send)\s+(?:your|ur)\s+(?:wallet|address)",
    r"(?:connect|verify|validate)\s+(?:your|ur)\s+wallet",
    r"(?:gas|verification|processing|activation)\s+fee",
    r"small\s+(?:fee|amount|payment)\s+(?:to|for)\s+(?:claim|verify|activate)",
    r"(?:just|already)\s+(?:received|got|claimed)\s+\d+",
]

SCAM_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(p, re.IGNORECASE) for p in _RAW_SCAM_PATTERNS
]

# ---------------------------------------------------------------------------
# Impersonation targets — well-known crypto personalities
# ---------------------------------------------------------------------------
IMPERSONATION_TARGETS: Final[list[str]] = [
    "elon musk",
    "elonmusk",
    "vitalik buterin",
    "vitalik",
    "cz binance",
    "changpeng zhao",
    "michael saylor",
    "brian armstrong",
    "sam altman",
    "justin sun",
    "charles hoskinson",
    "gavin wood",
    "anatoly yakovenko",
    "richard heart",
    "do kwon",
    "sbf",
    "sam bankman",
]

# ---------------------------------------------------------------------------
# Trusted / known-legitimate crypto accounts (lowercased handles)
# ---------------------------------------------------------------------------
TRUSTED_ACCOUNTS: Final[list[str]] = [
    # Major exchanges
    "binance",
    "coinaborase",
    "kucoincom",
    "okx",
    "bybit_official",
    "gate_io",
    "krakenexchange",
    "coinbase",
    # Layer-1 / Layer-2 projects
    "ethereum",
    "solana",
    "0xpolygon",
    "arbitrum",
    "optimismfnd",
    # DeFi protocols
    "uniswap",
    "aaborave",
    "chainlink",
    # Other major projects
    "avalancheavax",
    "nearprotocol",
    "cosmos",
    "ripple",
    "cardano",
]

# ---------------------------------------------------------------------------
# Suspicious URL domain patterns (compiled)
# ---------------------------------------------------------------------------
_RAW_SUSPICIOUS_URL_PATTERNS: Final[list[str]] = [
    r"(?:claim|airdrop|giveaway|reward|free).*\.(?:com|io|xyz|net)",
    r"(?:bit\.ly|tinyurl|t\.co|shorturl)",
    r"(?:docs\.google\.com/forms)",  # Google-form giveaways are usually scams
]

SUSPICIOUS_URL_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(p, re.IGNORECASE) for p in _RAW_SUSPICIOUS_URL_PATTERNS
]

# ---------------------------------------------------------------------------
# Positive / legitimacy indicators
# ---------------------------------------------------------------------------
LEGIT_INDICATORS: Final[list[str]] = [
    "terms and conditions",
    "official rules",
    "no purchase necessary",
    "void where prohibited",
    "must be 18",
    "age requirement",
    "ends on",
    "deadline",
    "winner announced",
    "powered by",
    "sponsored by",
    "in partnership with",
]
