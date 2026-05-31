"""Twitter Crypto Giveaway Scanner Bot — Main Entry Point.

Orchestrates the complete pipeline:

    Scheduler  →  Twitter Scanner  →  Legitimacy Analyzer  →  Telegram Notifier

CLI Usage::

    python main.py                  # Start the scheduler daemon
    python main.py --scan-now       # Run a single scan immediately
    python main.py --test-telegram  # Send a test message to verify Telegram
    python main.py --stats          # Print database statistics

"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Logging bootstrap — must happen before we import config (which logs)
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parent
_LOGS_DIR = _PROJECT_ROOT / "logs"
_LOGS_DIR.mkdir(exist_ok=True)


def _setup_logging(level_name: str = "INFO") -> None:
    """Configure structured logging with console + rotating file output."""
    level = getattr(logging, level_name.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    # Avoid duplicate handlers on reload
    if root.handlers:
        return

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)-30s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler
    console_h = logging.StreamHandler(sys.stdout)
    console_h.setFormatter(fmt)
    console_h.setLevel(level)
    root.addHandler(console_h)

    # Rotating file handler (5 MB × 5 backups)
    file_h = logging.handlers.RotatingFileHandler(
        _LOGS_DIR / "scanner.log",
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_h.setFormatter(fmt)
    file_h.setLevel(level)
    root.addHandler(file_h)


# Pre-bootstrap with INFO so config loader output is visible.
_setup_logging("INFO")

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Deferred imports (config triggers .env loading + validation)
# ---------------------------------------------------------------------------

def _lazy_imports():
    """Import heavy modules only when needed (avoids import-time config crash
    when just running ``--help``)."""
    # We import here so config.py's _load_config() runs *after* logging is set up.
    # pylint: disable=import-outside-toplevel
    from config import config  # type: ignore[import-untyped]
    from analyzer.legitimacy_scorer import LegitimacyScorer, ScoringResult
    from database.db_manager import DatabaseManager
    from notifier.telegram_bot import TelegramNotifier
    from scanner.twitter_scanner import ScannerFactory

    return config, LegitimacyScorer, ScoringResult, DatabaseManager, TelegramNotifier, ScannerFactory


# ---------------------------------------------------------------------------
# Scan cycle
# ---------------------------------------------------------------------------

async def run_scan_cycle(
    config: Any,
    db: Any,
    scorer: Any,
    notifier: Any,
    scanner_factory: Any,
) -> None:
    """Execute a single scan→analyse→notify cycle.

    Parameters
    ----------
    config:    BotConfig instance.
    db:        DatabaseManager (already initialised).
    scorer:    LegitimacyScorer instance.
    notifier:  TelegramNotifier instance.
    scanner_factory: ScannerFactory class.
    """
    logger.info("=" * 60)
    logger.info("🔍  STARTING SCAN CYCLE")
    logger.info("=" * 60)

    # --- Start session tracking ---
    session_id = await db.start_session()

    tweets_found = 0
    tweets_new = 0
    tweets_legit = 0
    tweets_scam = 0

    try:
        # 1. Create scanner and authenticate
        scanner_config = {
            "twitter_username": config.twitter_username,
            "twitter_email": config.twitter_email,
            "twitter_password": config.twitter_password,
            "twitter_bearer_token": config.twitter_bearer_token,
            "cookies_file": str(config.cookies_path),
        }
        scanner = scanner_factory.create(scanner_config)
        await scanner.login()

        # 2. Search Twitter for crypto giveaways
        raw_tweets = await scanner.search_giveaways()
        tweets_found = len(raw_tweets)
        logger.info("📡 Scanner returned %d tweet(s).", tweets_found)

        # 3. Deduplicate against database
        new_tweets: list[dict[str, Any]] = []
        for tweet in raw_tweets:
            if not await db.is_already_scanned(tweet["tweet_id"]):
                new_tweets.append(tweet)

        tweets_new = len(new_tweets)
        logger.info(
            "🆕 %d new tweet(s) after deduplication (skipped %d already seen).",
            tweets_new,
            tweets_found - tweets_new,
        )

        # 4. Score each tweet
        legit_results: list[tuple[dict[str, Any], Any]] = []

        for tweet in new_tweets:
            result = scorer.score(tweet)

            # Persist to database
            await db.save_tweet_result(
                tweet_data={
                    "tweet_id": tweet["tweet_id"],
                    "author_username": tweet["author_username"],
                    "author_name": tweet.get("author_name", ""),
                    "author_followers": tweet.get("author_followers", 0),
                    "tweet_text": tweet.get("text", ""),
                    "tweet_url": tweet.get("tweet_url", ""),
                    "tweet_created_at": tweet.get("tweet_created_at", ""),
                },
                score=result.total_score,
                verdict=result.verdict,
                score_breakdown=result.breakdown,
                expires_at=result.expires_at,
            )

            if result.verdict == "LEGIT":
                tweets_legit += 1
                legit_results.append((tweet, result))
                logger.info(
                    "✅ LEGIT [%d/100] @%s: %s",
                    result.total_score,
                    tweet["author_username"],
                    tweet["text"][:80],
                )
            elif result.verdict == "SUSPICIOUS":
                logger.info(
                    "⚠️  SUSPICIOUS [%d/100] @%s: %s",
                    result.total_score,
                    tweet["author_username"],
                    tweet["text"][:80],
                )
                tweets_scam += 1
            else:
                logger.info(
                    "🚫 SCAM [%d/100] @%s: %s",
                    result.total_score,
                    tweet["author_username"],
                    tweet["text"][:80],
                )
                tweets_scam += 1

        # 5. Notify via Telegram for legitimate giveaways
        for tweet, result in legit_results:
            # Build the tweet_data dict the notifier expects
            notifier_data = {
                "author_username": tweet["author_username"],
                "author_followers": tweet.get("author_followers", 0),
                "author_created_at": tweet.get("author_created_at", ""),
                "text": tweet.get("text", ""),
                "url": tweet.get("tweet_url", ""),
                "created_at": tweet.get("tweet_created_at", ""),
                "expires_at": result.expires_at,
            }

            # Build scoring result in the format the notifier expects
            notifier_scoring = {
                "total_score": result.total_score,
                "max_score": 100,
                "verdict": result.verdict,
                "breakdown": [
                    {"name": _pretty_factor_name(k), "score": v, "max_score": _factor_max(k)}
                    for k, v in result.breakdown.items()
                ],
                "flags": result.flags,
            }

            success = await notifier.send_giveaway_alert(notifier_data, notifier_scoring)
            if success:
                await db.mark_notified(tweet["tweet_id"])
                logger.info(
                    "📨 Telegram alert sent for tweet %s", tweet["tweet_id"]
                )
            else:
                logger.warning(
                    "⚠️  Failed to send Telegram alert for tweet %s",
                    tweet["tweet_id"],
                )

        # 6. Send scan summary to Telegram
        next_scan_time = datetime.now(timezone.utc).strftime("%H:%M UTC")
        await notifier.send_scan_summary({
            "tweets_scanned": tweets_found,
            "new_tweets": tweets_new,
            "legitimate": tweets_legit,
            "suspicious": tweets_scam,
            "next_scan": f"in {config.scan_interval_hours}h (≈{next_scan_time})",
        })

        # 7. Cleanup old records (30+ days)
        deleted = await db.cleanup_old(days=30)
        if deleted > 0:
            logger.info("🗑️  Cleaned up %d old record(s).", deleted)

        # Finalise session
        await db.end_session(
            session_id=session_id,
            tweets_found=tweets_found,
            tweets_new=tweets_new,
            tweets_legit=tweets_legit,
            tweets_scam=tweets_scam,
            status="COMPLETED",
        )

        logger.info("=" * 60)
        logger.info(
            "✅ SCAN COMPLETE — found=%d new=%d legit=%d scam=%d",
            tweets_found, tweets_new, tweets_legit, tweets_scam,
        )
        logger.info("=" * 60)

    except Exception as exc:
        logger.exception("❌ Scan cycle failed: %s", exc)

        # Record the failure in the session
        try:
            await db.end_session(
                session_id=session_id,
                tweets_found=tweets_found,
                tweets_new=tweets_new,
                tweets_legit=tweets_legit,
                tweets_scam=tweets_scam,
                status="FAILED",
                error_message=str(exc),
            )
        except Exception:
            logger.warning("Could not update session on failure.", exc_info=True)

        # Notify admin via Telegram
        try:
            await notifier.send_error_alert(
                f"Scan cycle failed: {exc}\n\n"
                f"Found: {tweets_found} | New: {tweets_new} | "
                f"Legit: {tweets_legit} | Scam: {tweets_scam}"
            )
        except Exception:
            logger.warning("Could not send error alert to Telegram.", exc_info=True)


# ---------------------------------------------------------------------------
# Factor name helpers
# ---------------------------------------------------------------------------

_FACTOR_MAX_MAP: dict[str, int] = {
    "account_age": 20,
    "follower_credibility": 15,
    "engagement_authenticity": 15,
    "content_safety": 20,
    "link_safety": 15,
    "historical_trust": 15,
}

_FACTOR_PRETTY_NAMES: dict[str, str] = {
    "account_age": "Account Age",
    "follower_credibility": "Followers",
    "engagement_authenticity": "Engagement",
    "content_safety": "Content",
    "link_safety": "Links",
    "historical_trust": "Trust",
}


def _pretty_factor_name(key: str) -> str:
    return _FACTOR_PRETTY_NAMES.get(key, key.replace("_", " ").title())


def _factor_max(key: str) -> int:
    return _FACTOR_MAX_MAP.get(key, 15)


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

async def cmd_scan_now() -> None:
    """Run a single scan cycle immediately."""
    config, LegitimacyScorer, _, DatabaseManager, TelegramNotifier, ScannerFactory = _lazy_imports()
    _setup_logging(config.log_level)

    scorer = LegitimacyScorer(legit_threshold=config.legitimacy_threshold)
    notifier = TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id)

    async with DatabaseManager(str(config.db_path)) as db:
        await db.initialize()
        await run_scan_cycle(config, db, scorer, notifier, ScannerFactory)


async def cmd_test_telegram() -> None:
    """Send a test message to verify Telegram connectivity."""
    config, *_ = _lazy_imports()
    _setup_logging(config.log_level)

    from notifier.telegram_bot import TelegramNotifier
    notifier = TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id)

    logger.info("Sending test message to Telegram...")
    success = await notifier.send_test_message()
    if success:
        logger.info("✅ Test message sent successfully! Check your Telegram.")
        print("\n✅ Test message sent successfully! Check your Telegram channel.")
    else:
        logger.error("❌ Failed to send test message.")
        print("\n❌ Failed to send test message. Check your bot token and chat ID.")
        sys.exit(1)


async def cmd_stats() -> None:
    """Print database statistics."""
    config, _, _, DatabaseManager, *_ = _lazy_imports()
    _setup_logging(config.log_level)

    async with DatabaseManager(str(config.db_path)) as db:
        await db.initialize()
        stats = await db.get_stats()

    print("\n📊 Scanner Statistics")
    print("━" * 40)
    print(f"  Total Scanned:  {stats['total_scanned']:,}")
    print(f"  Legitimate:     {stats['total_legit']:,}")
    print(f"  Scam:           {stats['total_scam']:,}")
    print(f"  Notified:       {stats['total_notified']:,}")
    print(f"  Last Scan:      {stats['last_scan_time'] or 'Never'}")
    print("━" * 40)


async def cmd_daemon() -> None:
    """Start the scheduled scanning daemon."""
    config, LegitimacyScorer, _, DatabaseManager, TelegramNotifier, ScannerFactory = _lazy_imports()
    _setup_logging(config.log_level)

    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.interval import IntervalTrigger
    except ImportError:
        logger.error(
            "APScheduler is required for daemon mode. "
            "Install it with: pip install apscheduler"
        )
        sys.exit(1)

    scorer = LegitimacyScorer(legit_threshold=config.legitimacy_threshold)
    notifier = TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id)

    print(r"""
  ╔══════════════════════════════════════════════════════════╗
  ║                                                          ║
  ║   🤖  Twitter Crypto Giveaway Scanner Bot                ║
  ║                                                          ║
  ║   Scanning for genuine crypto giveaways & competitions   ║
  ║   Filtering scams • Forwarding to Telegram               ║
  ║                                                          ║
  ╚══════════════════════════════════════════════════════════╝
    """)

    logger.info("Starting scanner daemon...")
    logger.info("  Scan interval:  every %d hour(s)", config.scan_interval_hours)
    logger.info("  Threshold:      %d/100", config.legitimacy_threshold)
    logger.info("  Database:       %s", config.db_path)
    logger.info("  Logs:           %s", config.logs_dir)

    # Open database (stays open for daemon lifetime)
    db = DatabaseManager(str(config.db_path))
    await db._connect()
    await db.initialize()

    # Send startup notification
    await notifier.send_test_message()

    # Define the scheduled job
    async def _scheduled_scan() -> None:
        try:
            await run_scan_cycle(config, db, scorer, notifier, ScannerFactory)
        except Exception:
            logger.exception("Scheduled scan cycle raised an unhandled exception.")

    # Configure scheduler
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        _scheduled_scan,
        trigger=IntervalTrigger(hours=config.scan_interval_hours),
        id="crypto_scanner",
        name="Crypto Giveaway Scanner",
        max_instances=1,
        next_run_time=datetime.now(timezone.utc),  # Run immediately on start
    )

    # Graceful shutdown
    stop_event = asyncio.Event()

    def _handle_signal(sig: int, frame: Any) -> None:
        logger.info("Received signal %s — shutting down...", signal.Signals(sig).name)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    scheduler.start()
    logger.info("⏰ Scheduler started. Press Ctrl+C to stop.")

    try:
        await stop_event.wait()
    finally:
        scheduler.shutdown(wait=False)
        await db.close()
        logger.info("🛑 Scanner daemon stopped.")


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Twitter Crypto Scanner",
        description=(
            "🤖 Scans Twitter/X for crypto giveaways, analyses legitimacy, "
            "and forwards genuine opportunities to Telegram."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                  Start the scanner daemon (runs every N hours)
  python main.py --scan-now       Run one scan cycle immediately
  python main.py --test-telegram  Verify Telegram bot connectivity
  python main.py --stats          Show database statistics
        """,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--scan-now",
        action="store_true",
        help="Run a single scan cycle immediately and exit.",
    )
    group.add_argument(
        "--test-telegram",
        action="store_true",
        help="Send a test message to Telegram and exit.",
    )
    group.add_argument(
        "--stats",
        action="store_true",
        help="Print database statistics and exit.",
    )
    return parser


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()

    if args.scan_now:
        asyncio.run(cmd_scan_now())
    elif args.test_telegram:
        asyncio.run(cmd_test_telegram())
    elif args.stats:
        asyncio.run(cmd_stats())
    else:
        asyncio.run(cmd_daemon())


if __name__ == "__main__":
    main()
