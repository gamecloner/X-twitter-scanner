"""
Configuration loader for the Twitter Crypto Giveaway Scanner Bot.

Loads settings from a `.env` file, validates that all required credentials
are present, and exposes a typed, singleton `config` instance for the rest
of the application.

Usage::

    from config import config

    print(config.twitter_username)
    if config.has_twitter_api():
        print("Official API fallback is available")
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PROJECT_ROOT: Final[Path] = Path(__file__).resolve().parent
_ENV_PATH: Final[Path] = _PROJECT_ROOT / ".env"

_VALID_LOG_LEVELS: Final[frozenset[str]] = frozenset(
    {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_env(key: str, default: str | None = None) -> str | None:
    """Return an env var's value, treating blank strings as missing."""
    value = os.getenv(key, default)
    if value is not None:
        value = value.strip()
    return value if value else default


def _require_env(key: str) -> str:
    """Return an env var or terminate with a clear error message."""
    value = _get_env(key)
    if not value:
        _die(
            f"Required environment variable '{key}' is missing or empty.\n"
            f"  → Set it in your .env file or export it in your shell.\n"
            f"  → See .env.example for a template."
        )
    return value  # type: ignore[return-value]


def _die(message: str) -> None:
    """Print a fatal error and exit immediately."""
    print(f"\n╔══ CONFIGURATION ERROR ══════════════════════════════════╗", file=sys.stderr)
    for line in message.splitlines():
        print(f"║  {line}", file=sys.stderr)
    print(f"╚════════════════════════════════════════════════════════╝\n", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# Config dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BotConfig:
    """Immutable, validated configuration for the scanner bot.

    All fields are populated from environment variables at construction time.
    The class is frozen (immutable) to prevent accidental mutation at runtime.

    Attributes:
        twitter_username: Twitter/X login username (required).
        twitter_email:    Email associated with the Twitter/X account.
        twitter_password: Twitter/X login password (required).
        twitter_bearer_token: Official API v2 bearer token (optional).
        twitter_api_key:      Official API consumer key (optional).
        twitter_api_secret:   Official API consumer secret (optional).
        twitter_access_token:  Official API access token (optional).
        twitter_access_secret: Official API access token secret (optional).
        telegram_bot_token: Telegram bot token from @BotFather (required).
        telegram_chat_id:   Telegram chat / channel ID for alerts (required).
        scan_interval_hours:   Hours between scan cycles (default: 6).
        legitimacy_threshold:  Min score 0-100 to trigger alert (default: 60).
        log_level: Python logging level name (default: INFO).
    """

    # -- Twitter / Twikit (required) ----------------------------------------
    twitter_username: str
    twitter_email: str
    twitter_password: str

    # -- Twitter API v2 (optional paid fallback) ----------------------------
    twitter_bearer_token: str = ""
    twitter_api_key: str = ""
    twitter_api_secret: str = ""
    twitter_access_token: str = ""
    twitter_access_secret: str = ""

    # -- Telegram (required) ------------------------------------------------
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # -- Bot behaviour ------------------------------------------------------
    scan_interval_hours: int = 6
    legitimacy_threshold: int = 60
    log_level: str = "INFO"

    # -- Internal bookkeeping -----------------------------------------------
    project_root: Path = field(default=_PROJECT_ROOT, repr=False)

    # -- Public helpers -----------------------------------------------------

    def has_twitter_api(self) -> bool:
        """Return ``True`` if all five official Twitter API credentials are set.

        When this returns ``True`` the bot may use Tweepy as a fallback when
        Twikit scraping encounters rate-limits or auth failures.
        """
        return all(
            [
                self.twitter_bearer_token,
                self.twitter_api_key,
                self.twitter_api_secret,
                self.twitter_access_token,
                self.twitter_access_secret,
            ]
        )

    @property
    def db_path(self) -> Path:
        """Default SQLite database path inside the project root."""
        return self.project_root / "scanner.db"

    @property
    def cookies_path(self) -> Path:
        """Path where Twikit persists session cookies."""
        return self.project_root / "cookies.json"

    @property
    def logs_dir(self) -> Path:
        """Directory for rotating log files."""
        return self.project_root / "logs"


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def _load_config() -> BotConfig:
    """Build a validated :class:`BotConfig` from the environment.

    This function:
    1. Loads the ``.env`` file (if it exists).
    2. Reads and validates all required environment variables.
    3. Parses numeric / enum settings with safe defaults.
    4. Returns an immutable ``BotConfig`` instance.

    Raises
    ------
    SystemExit
        If any required variable is missing or a value is out of range.
    """

    # 1. Load .env -----------------------------------------------------------
    if _ENV_PATH.is_file():
        load_dotenv(_ENV_PATH, override=False)
        logger.debug("Loaded .env from %s", _ENV_PATH)
    else:
        logger.warning(
            "No .env file found at %s — relying on exported env vars.", _ENV_PATH
        )

    # 2. Twitter credentials — require EITHER Twikit OR API bearer token -----
    twitter_username = _get_env("TWITTER_USERNAME", "") or ""
    twitter_email = _get_env("TWITTER_EMAIL", "") or ""
    twitter_password = _get_env("TWITTER_PASSWORD", "") or ""
    twitter_bearer_token_check = _get_env("TWITTER_BEARER_TOKEN", "") or ""

    has_twikit = all([twitter_username, twitter_email, twitter_password])
    has_api = bool(twitter_bearer_token_check)

    if not has_twikit and not has_api:
        _die(
            "No Twitter credentials found.\n"
            "  → Provide TWITTER_USERNAME + TWITTER_EMAIL + TWITTER_PASSWORD (for Twikit)\n"
            "  → OR provide TWITTER_BEARER_TOKEN (for official API)\n"
            "  → See .env.example for a template."
        )

    # 3. Telegram (required) -------------------------------------------------
    telegram_bot_token = _require_env("TELEGRAM_BOT_TOKEN")
    telegram_chat_id = _require_env("TELEGRAM_CHAT_ID")

    # 3. Optional Twitter API creds ------------------------------------------
    twitter_bearer_token = _get_env("TWITTER_BEARER_TOKEN", "")  or ""
    twitter_api_key = _get_env("TWITTER_API_KEY", "")  or ""
    twitter_api_secret = _get_env("TWITTER_API_SECRET", "")  or ""
    twitter_access_token = _get_env("TWITTER_ACCESS_TOKEN", "")  or ""
    twitter_access_secret = _get_env("TWITTER_ACCESS_SECRET", "")  or ""

    # 4. Scan interval -------------------------------------------------------
    raw_interval = _get_env("SCAN_INTERVAL_HOURS", "6") or "6"
    try:
        scan_interval_hours = int(raw_interval)
        if scan_interval_hours < 1:
            raise ValueError("must be ≥ 1")
    except ValueError:
        _die(
            f"SCAN_INTERVAL_HOURS='{raw_interval}' is not a valid positive integer.\n"
            f"  → Use a whole number ≥ 1 (e.g. 6)."
        )
        scan_interval_hours = 6  # unreachable, keeps type-checker happy

    # 5. Legitimacy threshold ------------------------------------------------
    raw_threshold = _get_env("LEGITIMACY_THRESHOLD", "60") or "60"
    try:
        legitimacy_threshold = int(raw_threshold)
        if not (0 <= legitimacy_threshold <= 100):
            raise ValueError("must be 0-100")
    except ValueError:
        _die(
            f"LEGITIMACY_THRESHOLD='{raw_threshold}' is not valid.\n"
            f"  → Use an integer between 0 and 100 (e.g. 60)."
        )
        legitimacy_threshold = 60

    # 6. Log level -----------------------------------------------------------
    raw_log_level = (_get_env("LOG_LEVEL", "INFO") or "INFO").upper()
    if raw_log_level not in _VALID_LOG_LEVELS:
        _die(
            f"LOG_LEVEL='{raw_log_level}' is not recognised.\n"
            f"  → Choose from: {', '.join(sorted(_VALID_LOG_LEVELS))}."
        )

    # 7. Build config --------------------------------------------------------
    cfg = BotConfig(
        twitter_username=twitter_username,
        twitter_email=twitter_email,
        twitter_password=twitter_password,
        twitter_bearer_token=twitter_bearer_token,
        twitter_api_key=twitter_api_key,
        twitter_api_secret=twitter_api_secret,
        twitter_access_token=twitter_access_token,
        twitter_access_secret=twitter_access_secret,
        telegram_bot_token=telegram_bot_token,
        telegram_chat_id=telegram_chat_id,
        scan_interval_hours=scan_interval_hours,
        legitimacy_threshold=legitimacy_threshold,
        log_level=raw_log_level,
    )

    logger.info(
        "Configuration loaded — scan every %dh, threshold %d, API fallback %s",
        cfg.scan_interval_hours,
        cfg.legitimacy_threshold,
        "enabled" if cfg.has_twitter_api() else "disabled",
    )

    return cfg


# ---------------------------------------------------------------------------
# Singleton — imported by other modules as `from config import config`
# ---------------------------------------------------------------------------

config: Final[BotConfig] = _load_config()
