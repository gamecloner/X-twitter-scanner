"""Production-grade Telegram notification system for the Twitter Crypto Giveaway Scanner.

Uses ``python-telegram-bot`` v20+ (async, ``telegram.Bot`` send-only mode).
All public ``send_*`` methods return ``True`` on success and ``False`` on failure
so callers never need to handle exceptions.

Retry strategy
--------------
* Up to 3 attempts with exponential back-off (1 s → 2 s → 4 s).
* On ``RetryAfter`` (Telegram 429), the bot sleeps for the duration the API
  tells it to, then retries.
* If MarkdownV2 formatting fails on every attempt, the message is
  automatically re-sent as plain text as a final fallback.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import telegram
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import (
    BadRequest,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)
from telegram.helpers import escape_markdown

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_MAX_RETRIES: int = 3
_BASE_BACKOFF_SECONDS: float = 1.0
_SEPARATOR: str = "━━━━━━━━━━━━━━━━━━━━━"


class TelegramNotifier:
    """Send-only Telegram notification client for the crypto-giveaway scanner.

    Parameters
    ----------
    bot_token:
        Telegram Bot API token obtained from @BotFather.
    chat_id:
        Target chat / channel / group ID that will receive notifications.
    """

    def __init__(self, bot_token: str, chat_id: str) -> None:
        if not bot_token or not bot_token.strip():
            raise ValueError("bot_token must be a non-empty string")
        if not chat_id or not chat_id.strip():
            raise ValueError("chat_id must be a non-empty string")

        self._bot: Bot = Bot(token=bot_token)
        self._chat_id: str = chat_id
        logger.info(
            "TelegramNotifier initialised (chat_id=%s, bot_lib_version=%s)",
            self._chat_id,
            telegram.__version__,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def send_giveaway_alert(
        self,
        tweet_data: dict[str, Any],
        scoring_result: Any,
    ) -> bool:
        """Format and send a detailed giveaway alert.

        Parameters
        ----------
        tweet_data:
            Dictionary with at least the following keys:
            ``author_username``, ``author_followers``, ``author_created_at``,
            ``text``, ``url``, ``created_at``.  Optional: ``expires_at``.
        scoring_result:
            Object (or dict) exposing ``total_score``, ``max_score``,
            ``verdict``, ``breakdown`` (list of dicts with ``name``,
            ``score``, ``max_score``), and ``flags`` (list[str]).

        Returns
        -------
        bool
            ``True`` if the message was delivered, ``False`` otherwise.
        """
        try:
            message = self._build_giveaway_message(tweet_data, scoring_result)
        except Exception:
            logger.exception("Failed to build giveaway alert message")
            return False
        return await self._send_with_retry(message)

    async def send_scan_summary(self, stats: dict[str, Any]) -> bool:
        """Send a concise summary after a scan cycle completes.

        Expected *stats* keys: ``tweets_scanned``, ``new_tweets``,
        ``legitimate``, ``suspicious``, ``next_scan``.
        """
        try:
            message = self._build_scan_summary(stats)
        except Exception:
            logger.exception("Failed to build scan summary message")
            return False
        return await self._send_with_retry(message)

    async def send_test_message(self) -> bool:
        """Send a connectivity-check message."""
        text = self._escape_md(
            "🤖 Twitter Crypto Scanner Bot is connected and ready!"
        )
        return await self._send_with_retry(text)

    async def send_error_alert(self, error_message: str) -> bool:
        """Notify the admin about an error condition."""
        header = self._escape_md("🚨 ERROR ALERT")
        sep = self._escape_md(_SEPARATOR)
        body = self._escape_md(error_message)
        timestamp = self._escape_md(
            datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        )
        text = (
            f"*{header}*\n"
            f"{sep}\n\n"
            f"{body}\n\n"
            f"⏰ {timestamp}"
        )
        return await self._send_with_retry(text)

    # ------------------------------------------------------------------
    # Message builders
    # ------------------------------------------------------------------

    def _build_giveaway_message(
        self,
        tweet_data: dict[str, Any],
        scoring_result: Any,
    ) -> str:
        """Construct a MarkdownV2-formatted giveaway alert."""
        sr = self._as_dict(scoring_result)

        total_score: int = int(sr.get("total_score", 0))
        max_score: int = int(sr.get("max_score", 100))
        verdict: str = str(sr.get("verdict", "UNKNOWN")).upper()
        breakdown: list[dict[str, Any]] = sr.get("breakdown", [])
        flags: list[str] = sr.get("flags", [])

        score_emoji = self._get_score_emoji(total_score, max_score)

        # ── Header ────────────────────────────────────────────────
        header = self._escape_md("🎁 GENUINE CRYPTO GIVEAWAY DETECTED")
        sep = self._escape_md(_SEPARATOR)

        # ── Score & Verdict ───────────────────────────────────────
        score_line = self._escape_md(
            f"📊 Legitimacy Score: {total_score}/{max_score}"
        ) + f" {score_emoji}"
        verdict_line = self._escape_md(f"🏷️ Verdict: {verdict}")

        # ── Author info ──────────────────────────────────────────
        author_username: str = tweet_data.get("author_username", "unknown")
        author_followers: int = int(tweet_data.get("author_followers", 0))
        author_created: str = tweet_data.get("author_created_at", "N/A")
        # Try to format the account-creation date nicely
        account_since = self._format_account_date(author_created)

        author_line = self._escape_md(f"👤 Author: @{author_username}")
        followers_line = self._escape_md(
            f"👥 Followers: {self._format_number(author_followers)}"
        )
        since_line = self._escape_md(f"📅 Account Since: {account_since}")

        # ── Tweet text ────────────────────────────────────────────
        tweet_text: str = tweet_data.get("text", "")
        # Truncate very long tweets for readability
        if len(tweet_text) > 280:
            tweet_text = tweet_text[:277] + "..."
        tweet_body = self._escape_md(f'"{tweet_text}"')
        tweet_label = self._escape_md("💬 Tweet:")

        # ── Link & timestamps ─────────────────────────────────────
        url: str = tweet_data.get("url", "")
        link_line = self._escape_md(f"🔗 Link: {url}")
        posted_line = self._escape_md(
            f"⏰ Posted: {tweet_data.get('created_at', 'N/A')}"
        )

        expires_at: str | None = tweet_data.get("expires_at")
        expiry_lines = ""
        if expires_at:
            expiry_lines = (
                self._escape_md(f"⏳ Expires: {expires_at}")
                + "\n"
                + self._escape_md(
                    f"⏱️ Time Left: {self._format_time_left(expires_at)}"
                )
                + "\n"
            )

        # ── Score breakdown ───────────────────────────────────────
        breakdown_label = self._escape_md("📋 Score Breakdown:")
        breakdown_lines: list[str] = []
        for item in breakdown:
            name = str(item.get("name", "?"))
            sc = int(item.get("score", 0))
            mx = int(item.get("max_score", 0))
            emoji = self._get_score_emoji(sc, mx)
            breakdown_lines.append(
                self._escape_md(f"  • {name}: {sc}/{mx}") + f" {emoji}"
            )
        breakdown_block = "\n".join(breakdown_lines) if breakdown_lines else self._escape_md("  (none)")

        # ── Flags ─────────────────────────────────────────────────
        if flags:
            flags_text = ", ".join(flags)
        else:
            flags_text = "None"
        flags_line = self._escape_md(f"⚠️ Flags: {flags_text}")

        # ── Tags ──────────────────────────────────────────────────
        tags = self._escape_md("#CryptoGiveaway #Legit")

        # ── Assemble ──────────────────────────────────────────────
        parts = [
            f"*{header}*",
            sep,
            "",
            score_line,
            verdict_line,
            "",
            author_line,
            followers_line,
            since_line,
            "",
            tweet_label,
            tweet_body,
            "",
            link_line,
            posted_line,
        ]
        if expiry_lines:
            parts.append(expiry_lines.rstrip("\n"))
        parts += [
            "",
            breakdown_label,
            breakdown_block,
            "",
            flags_line,
            "",
            tags,
        ]
        return "\n".join(parts)

    def _build_scan_summary(self, stats: dict[str, Any]) -> str:
        """Construct a MarkdownV2-formatted scan-cycle summary."""
        header = self._escape_md("📊 SCAN CYCLE COMPLETE")
        sep = self._escape_md(_SEPARATOR)

        scanned = self._escape_md(
            f"🔍 Tweets Scanned: {self._format_number(int(stats.get('tweets_scanned', 0)))}"
        )
        new = self._escape_md(
            f"✨ New Tweets: {self._format_number(int(stats.get('new_tweets', 0)))}"
        )
        legit = self._escape_md(
            f"✅ Legitimate: {self._format_number(int(stats.get('legitimate', 0)))}"
        )
        suspicious = self._escape_md(
            f"❌ Scam/Suspicious: {self._format_number(int(stats.get('suspicious', 0)))}"
        )
        next_scan = self._escape_md(
            f"⏰ Next Scan: {stats.get('next_scan', 'N/A')}"
        )

        return (
            f"*{header}*\n"
            f"{sep}\n"
            f"{scanned}\n"
            f"{new}\n"
            f"{legit}\n"
            f"{suspicious}\n"
            f"{next_scan}"
        )

    # ------------------------------------------------------------------
    # Sending with retry + fallback
    # ------------------------------------------------------------------

    async def _send_with_retry(self, markdown_text: str) -> bool:
        """Attempt to send *markdown_text* with retries and a plain-text fallback.

        Retry strategy:
        1. Up to ``_MAX_RETRIES`` attempts with exponential back-off.
        2. If the error is a ``RetryAfter`` (HTTP 429), honour the server's
           ``retry_after`` duration before retrying.
        3. If **all** MarkdownV2 attempts fail with ``BadRequest`` (malformed
           markup), strip formatting and retry once as plain text.
        """
        last_exc: Exception | None = None
        bad_request_count = 0

        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                await self._bot.send_message(
                    chat_id=self._chat_id,
                    text=markdown_text,
                    parse_mode=ParseMode.MARKDOWN_V2,
                    disable_web_page_preview=True,
                )
                logger.info(
                    "Message sent successfully on attempt %d/%d",
                    attempt,
                    _MAX_RETRIES,
                )
                return True

            except RetryAfter as exc:
                wait = exc.retry_after + 1  # +1 s safety margin
                logger.warning(
                    "Rate-limited by Telegram; retrying in %ds (attempt %d/%d)",
                    wait,
                    attempt,
                    _MAX_RETRIES,
                )
                await asyncio.sleep(wait)
                last_exc = exc

            except BadRequest as exc:
                bad_request_count += 1
                logger.warning(
                    "BadRequest from Telegram (attempt %d/%d): %s",
                    attempt,
                    _MAX_RETRIES,
                    exc,
                )
                last_exc = exc
                # No point retrying the same broken markup immediately — break
                # out and fall back to plain text below.
                break

            except (TimedOut, NetworkError) as exc:
                backoff = _BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning(
                    "Network error (attempt %d/%d): %s — retrying in %.1fs",
                    attempt,
                    _MAX_RETRIES,
                    exc,
                    backoff,
                )
                await asyncio.sleep(backoff)
                last_exc = exc

            except TelegramError as exc:
                logger.error(
                    "Unrecoverable TelegramError (attempt %d/%d): %s",
                    attempt,
                    _MAX_RETRIES,
                    exc,
                )
                last_exc = exc
                break

        # ── Plain-text fallback ───────────────────────────────────
        if bad_request_count > 0:
            return await self._send_plain_text_fallback(markdown_text)

        logger.error("All %d send attempts failed: %s", _MAX_RETRIES, last_exc)
        return False

    async def _send_plain_text_fallback(self, markdown_text: str) -> bool:
        """Strip MarkdownV2 markup and send as plain text (last resort)."""
        plain = self._strip_markdown(markdown_text)
        logger.info("Falling back to plain-text send")
        try:
            await self._bot.send_message(
                chat_id=self._chat_id,
                text=plain,
                disable_web_page_preview=True,
            )
            logger.info("Plain-text fallback sent successfully")
            return True
        except TelegramError as exc:
            logger.error("Plain-text fallback also failed: %s", exc)
            return False

    # ------------------------------------------------------------------
    # Helper / utility methods
    # ------------------------------------------------------------------

    @staticmethod
    def _escape_md(text: str) -> str:
        """Escape special characters for Telegram MarkdownV2.

        Delegates to the official ``telegram.helpers.escape_markdown``
        helper with ``version=2``.
        """
        return escape_markdown(str(text), version=2)

    @staticmethod
    def _format_number(n: int) -> str:
        """Format an integer with thousand separators.

        Examples
        --------
        >>> TelegramNotifier._format_number(245320)
        '245,320'
        """
        return f"{n:,}"

    @staticmethod
    def _format_time_left(expires_at: str) -> str:
        """Return a human-readable time-remaining string.

        *expires_at* is expected to be an ISO-8601 datetime string
        (optionally with timezone).  If parsing fails, ``"unknown"`` is
        returned.

        Examples
        --------
        >>> # Assuming now is 2026-05-29 18:00 UTC
        >>> TelegramNotifier._format_time_left("2026-06-05T23:59:00+00:00")
        '7d 5h'
        """
        try:
            # Handle both offset-aware and naive ISO strings
            expiry = datetime.fromisoformat(expires_at)
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            now = datetime.now(tz=timezone.utc)
            delta = expiry - now
            if delta.total_seconds() <= 0:
                return "expired"
            total_seconds = int(delta.total_seconds())
            days, remainder = divmod(total_seconds, 86_400)
            hours, remainder = divmod(remainder, 3_600)
            minutes, _ = divmod(remainder, 60)
            if days > 0:
                return f"{days}d {hours}h"
            if hours > 0:
                return f"{hours}h {minutes}m"
            return f"{minutes}m"
        except (ValueError, TypeError):
            logger.debug("Could not parse expires_at: %s", expires_at)
            return "unknown"

    @staticmethod
    def _get_score_emoji(score: int, max_score: int) -> str:
        """Return a status emoji based on the score-to-max ratio.

        * > 70 %  → ✅
        * > 40 %  → ⚠️
        * ≤ 40 % → ❌
        """
        if max_score <= 0:
            return "❓"
        ratio = score / max_score
        if ratio > 0.70:
            return "✅"
        if ratio > 0.40:
            return "⚠️"
        return "❌"

    @staticmethod
    def _format_account_date(raw: str) -> str:
        """Try to make account-creation dates friendlier (e.g. *March 2021*).

        Falls back to the raw string when parsing fails.
        """
        try:
            dt = datetime.fromisoformat(raw)
            return dt.strftime("%B %Y")
        except (ValueError, TypeError):
            return str(raw)

    @staticmethod
    def _strip_markdown(text: str) -> str:
        """Crudely remove MarkdownV2 escape back-slashes and formatting chars."""
        # Remove escape back-slashes added by escape_markdown
        cleaned = text.replace("\\", "")
        # Remove bold / italic markers
        for char in ("*", "_", "~", "`"):
            cleaned = cleaned.replace(char, "")
        return cleaned

    @staticmethod
    def _as_dict(obj: Any) -> dict[str, Any]:
        """Normalise *obj* to a dict — supports dicts, dataclasses, and
        objects with a ``__dict__`` attribute.
        """
        if isinstance(obj, dict):
            return obj
        if hasattr(obj, "__dict__"):
            return obj.__dict__
        return {}
