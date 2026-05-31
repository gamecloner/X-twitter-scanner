"""Twitter scanner implementations for discovering crypto giveaway tweets.

This module provides two concrete scanner back-ends:

* **TwikitScanner** — free, session-based scraping via the ``twikit`` library.
* **TweepyScanner** — paid Twitter API v2 access via ``tweepy``.

Both expose the same public interface so callers can swap between them
transparently.  Use :class:`ScannerFactory` to automatically select the
best available back-end based on configuration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .search_queries import MAX_RESULTS_PER_QUERY, SEARCH_QUERIES

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_URL_RE = re.compile(r"https?://[^\s]+")


def _extract_urls(text: str) -> list[str]:
    """Return all URLs found in *text*."""
    return _URL_RE.findall(text)


def _extract_hashtags(text: str) -> list[str]:
    """Return all hashtags (without ``#``) found in *text*."""
    return re.findall(r"#(\w+)", text)


# ---------------------------------------------------------------------------
# Scanner protocol (structural subtyping)
# ---------------------------------------------------------------------------

@runtime_checkable
class Scanner(Protocol):
    """Minimal interface every scanner must satisfy."""

    async def search_giveaways(self) -> list[dict[str, Any]]: ...


# ═══════════════════════════════════════════════════════════════════════════
# TwikitScanner — free, cookie-based scraping
# ═══════════════════════════════════════════════════════════════════════════

class TwikitScanner:
    """Scrape Twitter/X for crypto-giveaway tweets using ``twikit``.

    Parameters
    ----------
    username:
        Twitter username (handle without ``@``).
    email:
        E-mail address associated with the Twitter account.
    password:
        Account password.
    cookies_file:
        Path to a JSON file used to persist session cookies between runs.
        Defaults to ``cookies.json`` in the current working directory.
    """

    def __init__(
        self,
        username: str,
        email: str,
        password: str,
        cookies_file: str = "cookies.json",
    ) -> None:
        self._username = username
        self._email = email
        self._password = password
        self._cookies_path = Path(cookies_file)
        self._client: Any = None  # twikit.Client — lazy import

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    async def login(self) -> None:
        """Authenticate with Twitter/X.

        The method first attempts to restore a previous session from *cookies_file*.
        If that fails (file missing, expired, etc.) it performs a fresh login and
        persists the resulting cookies for next time.
        """
        try:
            from twikit import Client  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ImportError(
                "The 'twikit' package is required for TwikitScanner. "
                "Install it with:  pip install twikit"
            ) from exc

        self._client = Client(language="en-US")

        # --- Try restoring cookies first --------------------------------
        if self._cookies_path.is_file():
            try:
                self._client.load_cookies(str(self._cookies_path))
                logger.info(
                    "Session restored from cookies file: %s",
                    self._cookies_path,
                )
                return
            except Exception:
                logger.warning(
                    "Failed to restore session from %s — performing fresh login.",
                    self._cookies_path,
                    exc_info=True,
                )

        # --- Fresh login ------------------------------------------------
        try:
            await self._client.login(
                auth_info_1=self._username,
                auth_info_2=self._email,
                password=self._password,
            )
            logger.info("Successfully logged in as @%s.", self._username)
        except Exception:
            logger.exception("Login failed for @%s.", self._username)
            raise

        # --- Persist cookies for future runs ----------------------------
        try:
            self._client.save_cookies(str(self._cookies_path))
            logger.info("Cookies saved to %s.", self._cookies_path)
        except Exception:
            logger.warning(
                "Could not save cookies to %s.",
                self._cookies_path,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    async def search_giveaways(self) -> list[dict[str, Any]]:
        """Run all curated search queries and return de-duplicated tweet data.

        Returns
        -------
        list[dict[str, Any]]
            A list of normalised tweet dictionaries (see
            :meth:`_extract_tweet_data` for the schema).
        """
        if self._client is None:
            raise RuntimeError(
                "Scanner not authenticated. Call `await login()` first."
            )

        seen_ids: set[str] = set()
        results: list[dict[str, Any]] = []

        for idx, query in enumerate(SEARCH_QUERIES, start=1):
            logger.info(
                "[TwikitScanner] Running query %d/%d: %s",
                idx,
                len(SEARCH_QUERIES),
                query,
            )

            try:
                tweets = await self._client.search_tweet(
                    query,
                    product="Latest",
                    count=MAX_RESULTS_PER_QUERY,
                )

                for tweet in tweets:
                    try:
                        data = self._extract_tweet_data(tweet)
                    except Exception:
                        logger.warning(
                            "Failed to extract data from tweet; skipping.",
                            exc_info=True,
                        )
                        continue

                    if data["tweet_id"] not in seen_ids:
                        seen_ids.add(data["tweet_id"])
                        results.append(data)

                logger.info(
                    "[TwikitScanner] Query %d returned %d tweet(s). "
                    "Total unique so far: %d.",
                    idx,
                    len(tweets) if tweets else 0,
                    len(results),
                )

            except Exception:
                logger.error(
                    "[TwikitScanner] Query %d failed: %s",
                    idx,
                    query,
                    exc_info=True,
                )

            # --- Rate-limit jitter between queries ----------------------
            if idx < len(SEARCH_QUERIES):
                delay = random.uniform(1.0, 3.0)
                logger.debug(
                    "[TwikitScanner] Sleeping %.1fs before next query.", delay
                )
                await asyncio.sleep(delay)

        logger.info(
            "[TwikitScanner] Scan complete — %d unique tweet(s) collected.",
            len(results),
        )
        return results

    # ------------------------------------------------------------------
    # Data normalisation
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_tweet_data(tweet: Any) -> dict[str, Any]:
        """Normalise a ``twikit`` tweet object into a flat dictionary.

        Parameters
        ----------
        tweet:
            A tweet object returned by ``twikit.Client.search_tweet``.

        Returns
        -------
        dict[str, Any]
            Normalised tweet data with a consistent schema.
        """
        user = tweet.user
        tweet_id = str(tweet.id)
        username = getattr(user, "screen_name", "") or getattr(user, "name", "")

        return {
            "tweet_id": tweet_id,
            "text": tweet.text or "",
            "author_username": username,
            "author_name": getattr(user, "name", ""),
            "author_followers": getattr(user, "followers_count", 0) or 0,
            "author_following": getattr(user, "following_count", 0)
            or getattr(user, "friends_count", 0)
            or 0,
            "author_verified": bool(
                getattr(user, "verified", False)
                or getattr(user, "is_blue_verified", False)
            ),
            "author_created_at": str(getattr(user, "created_at", "")),
            "tweet_created_at": str(getattr(tweet, "created_at", "")),
            "likes": getattr(tweet, "favorite_count", 0) or 0,
            "retweets": getattr(tweet, "retweet_count", 0) or 0,
            "replies": getattr(tweet, "reply_count", 0) or 0,
            "urls": _extract_urls(tweet.text or ""),
            "hashtags": _extract_hashtags(tweet.text or ""),
            "tweet_url": f"https://x.com/{username}/status/{tweet_id}",
        }


# ═══════════════════════════════════════════════════════════════════════════
# TweepyScanner — paid API v2 access
# ═══════════════════════════════════════════════════════════════════════════

class TweepyScanner:
    """Query the Twitter API v2 for crypto-giveaway tweets using ``tweepy``.

    Parameters
    ----------
    bearer_token:
        Twitter API v2 bearer token.
    """

    # Fields requested from the API to build the normalised dict.
    _TWEET_FIELDS = [
        "created_at",
        "public_metrics",
        "entities",
        "author_id",
    ]
    _USER_FIELDS = [
        "name",
        "username",
        "public_metrics",
        "verified",
        "created_at",
    ]
    _EXPANSIONS = ["author_id"]

    def __init__(self, bearer_token: str) -> None:
        self._bearer_token = bearer_token
        self._client: Any = None  # tweepy.Client — lazy import

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    async def login(self) -> None:
        """Initialise the Tweepy client (no interactive auth needed)."""
        try:
            import tweepy  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ImportError(
                "The 'tweepy' package is required for TweepyScanner. "
                "Install it with:  pip install tweepy"
            ) from exc

        self._client = tweepy.Client(
            bearer_token=self._bearer_token,
            wait_on_rate_limit=True,
        )
        logger.info("[TweepyScanner] Client initialised with bearer token.")

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    async def search_giveaways(self) -> list[dict[str, Any]]:
        """Run all curated search queries and return de-duplicated tweet data.

        Returns
        -------
        list[dict[str, Any]]
            A list of normalised tweet dictionaries.
        """
        if self._client is None:
            raise RuntimeError(
                "Scanner not authenticated. Call `await login()` first."
            )

        seen_ids: set[str] = set()
        results: list[dict[str, Any]] = []

        for idx, query in enumerate(SEARCH_QUERIES, start=1):
            logger.info(
                "[TweepyScanner] Running query %d/%d: %s",
                idx,
                len(SEARCH_QUERIES),
                query,
            )

            try:
                # Tweepy's search_recent_tweets is synchronous — run in executor.
                response = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda q=query: self._client.search_recent_tweets(
                        query=q,
                        max_results=min(MAX_RESULTS_PER_QUERY, 100),
                        tweet_fields=self._TWEET_FIELDS,
                        user_fields=self._USER_FIELDS,
                        expansions=self._EXPANSIONS,
                    ),
                )

                if response is None or response.data is None:
                    logger.info(
                        "[TweepyScanner] Query %d returned no results.", idx
                    )
                    continue

                # Build a lookup of author_id → user object.
                users_map: dict[str, Any] = {}
                if response.includes and "users" in response.includes:
                    for user in response.includes["users"]:
                        users_map[str(user.id)] = user

                for tweet in response.data:
                    try:
                        author = users_map.get(str(tweet.author_id))
                        data = self._extract_tweet_data(tweet, author)
                    except Exception:
                        logger.warning(
                            "[TweepyScanner] Failed to extract data from "
                            "tweet %s; skipping.",
                            getattr(tweet, "id", "?"),
                            exc_info=True,
                        )
                        continue

                    if data["tweet_id"] not in seen_ids:
                        seen_ids.add(data["tweet_id"])
                        results.append(data)

                logger.info(
                    "[TweepyScanner] Query %d returned %d tweet(s). "
                    "Total unique so far: %d.",
                    idx,
                    len(response.data),
                    len(results),
                )

            except Exception:
                logger.error(
                    "[TweepyScanner] Query %d failed: %s",
                    idx,
                    query,
                    exc_info=True,
                )

            # --- Rate-limit jitter between queries ----------------------
            if idx < len(SEARCH_QUERIES):
                delay = random.uniform(1.0, 3.0)
                logger.debug(
                    "[TweepyScanner] Sleeping %.1fs before next query.", delay
                )
                await asyncio.sleep(delay)

        logger.info(
            "[TweepyScanner] Scan complete — %d unique tweet(s) collected.",
            len(results),
        )
        return results

    # ------------------------------------------------------------------
    # Data normalisation
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_tweet_data(
        tweet: Any,
        author: Any | None = None,
    ) -> dict[str, Any]:
        """Normalise a ``tweepy`` tweet + user into a flat dictionary.

        Parameters
        ----------
        tweet:
            A ``tweepy.Tweet`` object from the API v2 response.
        author:
            The corresponding ``tweepy.User`` object (from ``includes``).

        Returns
        -------
        dict[str, Any]
            Normalised tweet data matching the project-wide schema.
        """
        tweet_id = str(tweet.id)
        text: str = tweet.text or ""
        metrics: dict[str, int] = tweet.public_metrics or {}

        # --- Author info -----------------------------------------------
        username = getattr(author, "username", "") if author else ""
        author_name = getattr(author, "name", "") if author else ""
        author_metrics: dict[str, int] = (
            getattr(author, "public_metrics", {}) or {}
        ) if author else {}

        author_created_at = ""
        if author and hasattr(author, "created_at") and author.created_at:
            author_created_at = (
                author.created_at.isoformat()
                if hasattr(author.created_at, "isoformat")
                else str(author.created_at)
            )

        # --- Tweet timestamp -------------------------------------------
        tweet_created_at = ""
        if hasattr(tweet, "created_at") and tweet.created_at:
            tweet_created_at = (
                tweet.created_at.isoformat()
                if hasattr(tweet.created_at, "isoformat")
                else str(tweet.created_at)
            )

        # --- URLs & hashtags from entities, with text fallback ----------
        urls: list[str] = []
        hashtags: list[str] = []

        entities = getattr(tweet, "entities", None) or {}
        if isinstance(entities, dict):
            for u in entities.get("urls", []):
                expanded = u.get("expanded_url") or u.get("url", "")
                if expanded:
                    urls.append(expanded)
            for h in entities.get("hashtags", []):
                tag = h.get("tag", "")
                if tag:
                    hashtags.append(tag)

        # Fallback to regex extraction when entities are sparse.
        if not urls:
            urls = _extract_urls(text)
        if not hashtags:
            hashtags = _extract_hashtags(text)

        return {
            "tweet_id": tweet_id,
            "text": text,
            "author_username": username,
            "author_name": author_name,
            "author_followers": author_metrics.get("followers_count", 0),
            "author_following": author_metrics.get("following_count", 0),
            "author_verified": bool(getattr(author, "verified", False))
            if author
            else False,
            "author_created_at": author_created_at,
            "tweet_created_at": tweet_created_at,
            "likes": metrics.get("like_count", 0),
            "retweets": metrics.get("retweet_count", 0),
            "replies": metrics.get("reply_count", 0),
            "urls": urls,
            "hashtags": hashtags,
            "tweet_url": f"https://x.com/{username}/status/{tweet_id}",
        }


# ═══════════════════════════════════════════════════════════════════════════
# ScannerFactory
# ═══════════════════════════════════════════════════════════════════════════

class ScannerFactory:
    """Select and instantiate the most appropriate scanner back-end.

    The factory inspects *config* (a ``dict``) and returns the first
    viable scanner in preference order:

    1. **TwikitScanner** — when ``twitter_username``, ``twitter_email``,
       and ``twitter_password`` are all present.
    2. **TweepyScanner** — when ``twitter_bearer_token`` is present.

    Raises
    ------
    RuntimeError
        If *config* contains insufficient credentials for either back-end.
    """

    @staticmethod
    def create(config: dict[str, Any]) -> TwikitScanner | TweepyScanner:
        """Build a scanner from the supplied *config* mapping.

        Parameters
        ----------
        config:
            A dictionary that may contain the following keys:

            * ``twitter_username`` / ``twitter_email`` / ``twitter_password``
              — for :class:`TwikitScanner`.
            * ``twitter_bearer_token`` — for :class:`TweepyScanner`.
            * ``cookies_file`` *(optional)* — cookie persistence path.

        Returns
        -------
        TwikitScanner | TweepyScanner
        """
        username = config.get("twitter_username", "").strip()
        email = config.get("twitter_email", "").strip()
        password = config.get("twitter_password", "").strip()

        if username and email and password:
            logger.info(
                "ScannerFactory: selecting TwikitScanner (free, session-based)."
            )
            return TwikitScanner(
                username=username,
                email=email,
                password=password,
                cookies_file=config.get("cookies_file", "cookies.json"),
            )

        bearer_token = config.get("twitter_bearer_token", "").strip()
        if bearer_token:
            logger.info(
                "ScannerFactory: selecting TweepyScanner (paid API v2)."
            )
            return TweepyScanner(bearer_token=bearer_token)

        raise RuntimeError(
            "Cannot create a scanner: no valid Twitter credentials found in "
            "config.  Provide either (twitter_username + twitter_email + "
            "twitter_password) for Twikit, or (twitter_bearer_token) for "
            "Tweepy."
        )
