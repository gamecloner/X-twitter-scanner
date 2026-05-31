"""Core legitimacy scoring engine for crypto giveaway tweets.

This module implements a multi-factor scoring system that evaluates the
probability that a given crypto giveaway tweet is legitimate.  Each tweet is
scored across six independent factors, producing a total score between 0 and
100.  The final verdict is one of ``LEGIT``, ``SUSPICIOUS``, or ``SCAM``.

Scoring Factors
---------------
1. **Account Age (0-20 pts)** – older accounts are more trustworthy.
2. **Follower Credibility (0-15 pts)** – healthy follower/following ratios.
3. **Engagement Authenticity (0-15 pts)** – natural engagement rates.
4. **Content Safety (0-20 pts)** – absence of known scam language.
5. **Link Safety (0-15 pts)** – URL analysis.
6. **Historical Trust (0-15 pts)** – verified status / known accounts.

Usage
-----
>>> scorer = LegitimacyScorer()
>>> result = scorer.score({
...     "tweet_id": "123",
...     "text": "RT + Follow to win 1 ETH!",
...     "author_username": "somecryptoproject",
...     "author_followers": 50000,
...     ...
... })
>>> print(result.verdict, result.total_score)
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Final

from analyzer.patterns import (
    IMPERSONATION_TARGETS,
    LEGIT_INDICATORS,
    SCAM_PATTERNS,
    SCAM_PHRASES,
    SUSPICIOUS_URL_PATTERNS,
    TRUSTED_ACCOUNTS,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_DEFAULT_EXPIRY_DAYS: Final[int] = 7
"""Fallback expiry window when no explicit deadline is found in the tweet."""

_MAX_CONTENT_SCORE: Final[int] = 20
_MAX_ACCOUNT_AGE_SCORE: Final[int] = 20
_MAX_FOLLOWER_SCORE: Final[int] = 15
_MAX_ENGAGEMENT_SCORE: Final[int] = 15
_MAX_LINK_SCORE: Final[int] = 15
_MAX_TRUST_SCORE: Final[int] = 15

# Pre-compiled patterns for expiry detection
_EXPIRY_ABSOLUTE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:ends?\s+(?:on\s+)?|deadline[:\s]+|until\s+|before\s+)"
    r"(\d{4}[-/]\d{1,2}[-/]\d{1,2}"         # 2026-06-01
    r"|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May"
    r"|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?"
    r"|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+\d{1,2}(?:st|nd|rd|th)?(?:[,\s]+\d{4})?)",
    re.IGNORECASE,
)

_EXPIRY_RELATIVE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(\d+)\s*(hour|day|week)s?\s*(?:left|remaining)?",
    re.IGNORECASE,
)

# URL extraction helper
_URL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"https?://[^\s)<>\"']+",
    re.IGNORECASE,
)

# Known safe top-level domains for link scoring
_KNOWN_SAFE_DOMAINS: Final[frozenset[str]] = frozenset(
    {
        "twitter.com",
        "x.com",
        "github.com",
        "ethereum.org",
        "solana.com",
        "polygon.technology",
        "arbitrum.io",
        "optimism.io",
        "binance.com",
        "coinbase.com",
        "kraken.com",
        "medium.com",
        "mirror.xyz",
        "discord.gg",
        "discord.com",
        "t.me",
        "youtube.com",
    }
)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ScoringResult:
    """Immutable result produced by :class:`LegitimacyScorer`.

    Attributes
    ----------
    total_score:
        Aggregate score in the range 0-100 (higher → more legitimate).
    verdict:
        Human-readable label: ``'LEGIT'``, ``'SUSPICIOUS'``, or ``'SCAM'``.
    breakdown:
        Mapping of factor name → individual score.
    flags:
        Specific red-flag descriptions found during analysis.
    expires_at:
        Detected (or default) expiry datetime in ISO-8601 format, or
        ``None`` when a reference timestamp is unavailable.
    """

    total_score: int
    verdict: str
    breakdown: dict[str, int]
    flags: list[str]
    expires_at: str | None


# ---------------------------------------------------------------------------
# Scorer
# ---------------------------------------------------------------------------
class LegitimacyScorer:
    """Multi-factor legitimacy scorer for crypto giveaway tweets.

    All scoring is deterministic and stateless – no external API calls are
    made.  Create a single instance and reuse it across many tweets.

    Parameters
    ----------
    legit_threshold:
        Minimum total score to receive a ``'LEGIT'`` verdict.  Default 60.
    suspicious_threshold:
        Minimum total score to receive a ``'SUSPICIOUS'`` verdict (below
        *legit_threshold*).  Default 40.  Scores below this are ``'SCAM'``.
    """

    def __init__(
        self,
        *,
        legit_threshold: int = 60,
        suspicious_threshold: int = 40,
    ) -> None:
        if suspicious_threshold >= legit_threshold:
            raise ValueError(
                f"suspicious_threshold ({suspicious_threshold}) must be "
                f"less than legit_threshold ({legit_threshold})"
            )
        self._legit_threshold = legit_threshold
        self._suspicious_threshold = suspicious_threshold
        logger.info(
            "LegitimacyScorer initialised (legit>=%d, suspicious>=%d)",
            legit_threshold,
            suspicious_threshold,
        )

    # -- public API ---------------------------------------------------------

    def score(self, tweet_data: dict[str, Any]) -> ScoringResult:
        """Score a single tweet and return a :class:`ScoringResult`.

        Parameters
        ----------
        tweet_data:
            Dictionary with (at minimum) the following keys:

            * ``text`` (str) – tweet body
            * ``author_username`` (str)
            * ``author_followers`` (int)
            * ``author_following`` (int)
            * ``author_created_at`` (str, ISO-8601)
            * ``author_verified`` (bool)
            * ``tweet_created_at`` (str, ISO-8601)
            * ``likes`` (int)
            * ``retweets`` (int)

            Missing keys are handled gracefully with sensible defaults.

        Returns
        -------
        ScoringResult
            The immutable scoring result.
        """
        flags: list[str] = []

        # Compute each factor
        account_age = self._score_account_age(tweet_data, flags)
        follower = self._score_follower_credibility(tweet_data, flags)
        engagement = self._score_engagement_authenticity(tweet_data, flags)
        content = self._score_content_safety(tweet_data, flags)
        link = self._score_link_safety(tweet_data, flags)
        trust = self._score_historical_trust(tweet_data, flags)

        breakdown: dict[str, int] = {
            "account_age": account_age,
            "follower_credibility": follower,
            "engagement_authenticity": engagement,
            "content_safety": content,
            "link_safety": link,
            "historical_trust": trust,
        }

        total = sum(breakdown.values())
        total = max(0, min(100, total))  # clamp

        verdict = self._determine_verdict(total)
        expires_at = self._detect_expiry(tweet_data)

        result = ScoringResult(
            total_score=total,
            verdict=verdict,
            breakdown=breakdown,
            flags=flags,
            expires_at=expires_at,
        )

        logger.info(
            "Scored tweet %s → %d (%s) | flags=%d",
            tweet_data.get("tweet_id", "?"),
            total,
            verdict,
            len(flags),
        )
        logger.debug("Breakdown: %s", breakdown)
        return result

    # -- verdict ------------------------------------------------------------

    def _determine_verdict(self, total: int) -> str:
        """Map a numeric total score to a human-readable verdict."""
        if total >= self._legit_threshold:
            return "LEGIT"
        if total >= self._suspicious_threshold:
            return "SUSPICIOUS"
        return "SCAM"

    # -- Factor 1: Account Age (0-20) --------------------------------------

    def _score_account_age(
        self,
        data: dict[str, Any],
        flags: list[str],
    ) -> int:
        """Score based on how old the author's account is.

        Thresholds
        ----------
        * < 30 days → 0
        * 30-90 days → 5
        * 90-365 days → 12
        * 1-2 years → 16
        * > 2 years → 20
        """
        created_at_raw: str | None = data.get("author_created_at")
        if not created_at_raw:
            flags.append("Account creation date unavailable")
            return 0

        try:
            created_at = _parse_iso(created_at_raw)
        except (ValueError, TypeError) as exc:
            logger.warning("Cannot parse author_created_at '%s': %s", created_at_raw, exc)
            flags.append("Account creation date unparseable")
            return 0

        age_days = (datetime.now(timezone.utc) - created_at).days

        if age_days < 0:
            # Future date — likely fabricated
            flags.append(f"Account creation date is in the future ({created_at_raw})")
            return 0

        if age_days < 30:
            flags.append(f"Very new account ({age_days} days old)")
            return 0
        if age_days < 90:
            flags.append(f"New account ({age_days} days old)")
            return 5
        if age_days < 365:
            return 12
        if age_days < 730:  # 2 years
            return 16
        return _MAX_ACCOUNT_AGE_SCORE  # > 2 years

    # -- Factor 2: Follower Credibility (0-15) -----------------------------

    def _score_follower_credibility(
        self,
        data: dict[str, Any],
        flags: list[str],
    ) -> int:
        """Score based on follower count and follower/following ratio.

        Penalties
        ---------
        * following > followers × 2 → -5 (follow-for-follow pattern)
        * followers > 1 M **and** account < 6 months → -10 (bought followers)
        """
        followers: int = _safe_int(data.get("author_followers", 0))
        following: int = _safe_int(data.get("author_following", 0))

        # Base score from follower tier
        if followers < 100:
            base = 0
            flags.append(f"Very few followers ({followers})")
        elif followers < 1_000:
            base = 5
        elif followers < 10_000:
            base = 8
        elif followers < 100_000:
            base = 12
        else:
            base = 15

        # Penalty: follow-for-follow
        if following > 0 and followers > 0 and following > followers * 2:
            penalty_msg = (
                f"Follow-for-follow pattern (following {following} vs "
                f"followers {followers})"
            )
            flags.append(penalty_msg)
            base = max(0, base - 5)

        # Penalty: bought followers (> 1 M but account < 6 months)
        if followers > 1_000_000:
            created_at_raw = data.get("author_created_at")
            if created_at_raw:
                try:
                    created_at = _parse_iso(created_at_raw)
                    age_days = (datetime.now(timezone.utc) - created_at).days
                    if age_days < 180:
                        flags.append(
                            f"Suspiciously high followers ({followers:,}) "
                            f"for a {age_days}-day-old account"
                        )
                        base = max(0, base - 10)
                except (ValueError, TypeError):
                    pass  # already handled in account-age scoring

        return min(base, _MAX_FOLLOWER_SCORE)

    # -- Factor 3: Engagement Authenticity (0-15) --------------------------

    def _score_engagement_authenticity(
        self,
        data: dict[str, Any],
        flags: list[str],
    ) -> int:
        """Score based on engagement rate relative to follower count.

        Natural engagement rate ≈ 1-5 %.  Rates far above or below this
        range are suspicious.
        """
        likes: int = _safe_int(data.get("likes", 0))
        retweets: int = _safe_int(data.get("retweets", 0))
        followers: int = max(_safe_int(data.get("author_followers", 0)), 1)

        engagement_rate: float = (likes + retweets) / followers

        if engagement_rate > 0.5:
            flags.append(
                f"Engagement rate astronomically high "
                f"({engagement_rate:.2%}) — almost certainly manipulated"
            )
            return 0
        if engagement_rate > 0.1:
            flags.append(
                f"Engagement rate suspiciously high "
                f"({engagement_rate:.2%}) — possible bot amplification"
            )
            return 3
        if engagement_rate < 0.005:
            flags.append(
                f"Engagement rate unusually low ({engagement_rate:.2%})"
            )
            return 5
        # Natural range 0.005 – 0.1 (we already handled > 0.1 above)
        return _MAX_ENGAGEMENT_SCORE

    # -- Factor 4: Content Safety (0-20) -----------------------------------

    def _score_content_safety(
        self,
        data: dict[str, Any],
        flags: list[str],
    ) -> int:
        """Scan tweet text for scam phrases, regex patterns, and impersonation.

        Starts at 20 and deducts points for each red flag found.  Legitimate
        indicators can add points back (capped at 20).
        """
        text: str = (data.get("text") or "").lower()
        author_name: str = (data.get("author_name") or "").lower()
        score = _MAX_CONTENT_SCORE

        # Scam phrases (-5 each)
        for phrase in SCAM_PHRASES:
            if phrase in text:
                flags.append(f"Scam phrase detected: '{phrase}'")
                score -= 5

        # Scam regex patterns (-7 each)
        for pattern in SCAM_PATTERNS:
            if pattern.search(text):
                flags.append(f"Scam pattern matched: /{pattern.pattern}/")
                score -= 7

        # Impersonation check (-15)
        impersonation_detected = False
        for target in IMPERSONATION_TARGETS:
            if target in author_name:
                # Only flag if the account is NOT the actual known account
                author_username = (data.get("author_username") or "").lower()
                if author_username not in TRUSTED_ACCOUNTS:
                    flags.append(
                        f"Possible impersonation of '{target}' "
                        f"(author: '{data.get('author_name', '?')}')"
                    )
                    score -= 15
                    impersonation_detected = True
                    break  # one impersonation penalty is enough

        # Legit indicators (+3 each, capped at max)
        for indicator in LEGIT_INDICATORS:
            if indicator in text:
                score += 3

        return max(0, min(score, _MAX_CONTENT_SCORE))

    # -- Factor 5: Link Safety (0-15) -------------------------------------

    def _score_link_safety(
        self,
        data: dict[str, Any],
        flags: list[str],
    ) -> int:
        """Evaluate URLs found in the tweet text.

        Heuristics
        ----------
        * No links → 10 (neutral; many legit giveaways are text-only)
        * All links to known-safe domains → 15
        * URL shorteners detected → 5
        * Suspicious URL patterns → 0
        """
        text: str = data.get("text") or ""
        urls: list[str] = _URL_PATTERN.findall(text)

        if not urls:
            return 8  # no URLs — neutral for a giveaway

        has_shortener = False
        has_suspicious = False
        all_safe = True

        for url in urls:
            domain = _extract_domain(url)

            if domain in _KNOWN_SAFE_DOMAINS:
                continue  # safe

            all_safe = False

            # Check URL shorteners
            if domain in {"bit.ly", "tinyurl.com", "t.co", "shorturl.at", "ow.ly", "is.gd", "buff.ly"}:
                has_shortener = True
                flags.append(f"URL shortener detected: {url}")

            # Check suspicious patterns
            for pattern in SUSPICIOUS_URL_PATTERNS:
                if pattern.search(url):
                    has_suspicious = True
                    flags.append(f"Suspicious URL pattern: {url}")
                    break

        if has_suspicious:
            return 0
        if has_shortener:
            return 5
        if all_safe:
            return _MAX_LINK_SCORE
        # Unknown domains that aren't obviously bad
        return 8

    # -- Factor 6: Historical Trust (0-15) ---------------------------------

    def _score_historical_trust(
        self,
        data: dict[str, Any],
        flags: list[str],
    ) -> int:
        """Score based on verified status and presence in trusted-account list."""
        author_username: str = (data.get("author_username") or "").lower()
        author_verified: bool = bool(data.get("author_verified", False))

        score = 5  # baseline for unknown accounts

        if author_username in TRUSTED_ACCOUNTS:
            score = _MAX_TRUST_SCORE
            logger.debug("Author '%s' is in TRUSTED_ACCOUNTS list", author_username)

        if author_verified:
            score = min(score + 5, _MAX_TRUST_SCORE)

        return score

    # -- Expiry Detection ---------------------------------------------------

    def _detect_expiry(self, data: dict[str, Any]) -> str | None:
        """Attempt to parse an expiry date/time from the tweet text.

        Falls back to ``tweet_created_at + 7 days`` when no explicit
        deadline is found.

        Returns
        -------
        str or None
            ISO-8601 datetime string, or ``None`` if neither the text nor
            ``tweet_created_at`` provides a usable reference.
        """
        text: str = data.get("text") or ""
        tweet_created_raw: str | None = data.get("tweet_created_at")

        # --- Try absolute date patterns first ---
        abs_match = _EXPIRY_ABSOLUTE_PATTERN.search(text)
        if abs_match:
            raw_date = abs_match.group(1).strip()
            parsed = self._try_parse_date(raw_date, tweet_created_raw)
            if parsed is not None:
                logger.debug("Detected absolute expiry: %s", parsed.isoformat())
                return parsed.isoformat()

        # --- Try relative patterns ("48 hours", "3 days left") ---
        rel_match = _EXPIRY_RELATIVE_PATTERN.search(text)
        if rel_match:
            amount = int(rel_match.group(1))
            unit = rel_match.group(2).lower()

            # Determine base timestamp
            base = self._get_base_timestamp(tweet_created_raw)

            delta: timedelta | None = None
            if unit.startswith("hour"):
                delta = timedelta(hours=amount)
            elif unit.startswith("day"):
                delta = timedelta(days=amount)
            elif unit.startswith("week"):
                delta = timedelta(weeks=amount)

            if delta is not None and base is not None:
                expiry = base + delta
                logger.debug("Detected relative expiry: %s", expiry.isoformat())
                return expiry.isoformat()

        # --- Fallback: tweet_created_at + DEFAULT_EXPIRY_DAYS ---
        if tweet_created_raw:
            try:
                base = _parse_iso(tweet_created_raw)
                fallback = base + timedelta(days=_DEFAULT_EXPIRY_DAYS)
                logger.debug(
                    "No expiry found; defaulting to %d days from tweet creation: %s",
                    _DEFAULT_EXPIRY_DAYS,
                    fallback.isoformat(),
                )
                return fallback.isoformat()
            except (ValueError, TypeError) as exc:
                logger.warning(
                    "Cannot parse tweet_created_at for fallback expiry: %s", exc
                )

        return None

    # -- Private helpers ----------------------------------------------------

    @staticmethod
    def _try_parse_date(
        raw_date: str,
        tweet_created_raw: str | None,
    ) -> datetime | None:
        """Best-effort parsing of a human-readable date string.

        Supports formats like:
        * ``2026-06-01``
        * ``June 5``  / ``June 5th``  / ``June 5, 2026``
        """
        # Try ISO-style first: 2026-06-01 or 2026/06/01
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(raw_date, fmt).replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                continue

        # Try "Month Day" variants
        # Strip ordinal suffixes (st, nd, rd, th)
        cleaned = re.sub(r"(\d+)(?:st|nd|rd|th)", r"\1", raw_date)
        for fmt in ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y", "%B %d", "%b %d"):
            try:
                parsed = datetime.strptime(cleaned.strip(), fmt)
                # If year is missing (defaults to 1900), infer from tweet
                if parsed.year == 1900:
                    year = datetime.now(timezone.utc).year
                    if tweet_created_raw:
                        try:
                            year = _parse_iso(tweet_created_raw).year
                        except (ValueError, TypeError):
                            pass
                    parsed = parsed.replace(year=year)
                return parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                continue

        logger.debug("Could not parse date string: '%s'", raw_date)
        return None

    @staticmethod
    def _get_base_timestamp(tweet_created_raw: str | None) -> datetime | None:
        """Return a UTC datetime from *tweet_created_raw*, or ``None``."""
        if not tweet_created_raw:
            return None
        try:
            return _parse_iso(tweet_created_raw)
        except (ValueError, TypeError) as exc:
            logger.warning("Cannot parse base timestamp '%s': %s", tweet_created_raw, exc)
            return None


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

def _parse_iso(raw: str) -> datetime:
    """Parse an ISO-8601 datetime string into a timezone-aware datetime.

    Handles both the ``Z`` suffix and ``+HH:MM`` offsets.  Strings without
    timezone information are assumed to be UTC.
    """
    # Normalise the "Z" suffix to "+00:00" for fromisoformat
    normalised = raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalised)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _safe_int(value: Any) -> int:
    """Coerce *value* to ``int``, returning ``0`` on failure."""
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def _extract_domain(url: str) -> str:
    """Extract the bare domain from a URL string.

    >>> _extract_domain("https://www.twitter.com/user/status/123")
    'twitter.com'
    """
    # Strip scheme
    domain = re.sub(r"^https?://", "", url, flags=re.IGNORECASE)
    # Strip path
    domain = domain.split("/")[0]
    # Strip port
    domain = domain.split(":")[0]
    # Strip leading www.
    if domain.startswith("www."):
        domain = domain[4:]
    return domain.lower()
