"""Async SQLite database manager for the Twitter Crypto Giveaway Scanner.

Provides production-grade persistence for scanned tweets and scan sessions
using aiosqlite with full async/await support, context-manager lifecycle,
comprehensive error handling, and structured logging.

Usage::

    async with DatabaseManager("scanner.db") as db:
        await db.initialize()
        session_id = await db.start_session()
        ...
        await db.end_session(session_id, ...)
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import aiosqlite

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SQL constants
# ---------------------------------------------------------------------------

_CREATE_SCANNED_TWEETS = """
CREATE TABLE IF NOT EXISTS scanned_tweets (
    tweet_id          TEXT PRIMARY KEY,
    author_username   TEXT NOT NULL,
    author_name       TEXT,
    author_followers  INTEGER DEFAULT 0,
    tweet_text        TEXT,
    tweet_url         TEXT,
    score             INTEGER DEFAULT 0,
    verdict           TEXT DEFAULT 'UNKNOWN',
    score_breakdown   TEXT,
    notified          BOOLEAN DEFAULT FALSE,
    expires_at        TEXT,
    scanned_at        TEXT DEFAULT (datetime('now')),
    tweet_created_at  TEXT
);
"""

_CREATE_SCAN_SESSIONS = """
CREATE TABLE IF NOT EXISTS scan_sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    completed_at    TEXT,
    tweets_found    INTEGER DEFAULT 0,
    tweets_new      INTEGER DEFAULT 0,
    tweets_legit    INTEGER DEFAULT 0,
    tweets_scam     INTEGER DEFAULT 0,
    status          TEXT DEFAULT 'RUNNING',
    error_message   TEXT
);
"""

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_scanned_tweets_verdict  ON scanned_tweets(verdict);",
    "CREATE INDEX IF NOT EXISTS idx_scanned_tweets_scanned  ON scanned_tweets(scanned_at);",
    "CREATE INDEX IF NOT EXISTS idx_scanned_tweets_notified ON scanned_tweets(notified);",
    "CREATE INDEX IF NOT EXISTS idx_scan_sessions_status    ON scan_sessions(status);",
]


class DatabaseError(Exception):
    """Base exception for database operations."""


class DatabaseConnectionError(DatabaseError):
    """Raised when the database connection cannot be established or is lost."""


class DatabaseQueryError(DatabaseError):
    """Raised when a query fails to execute."""


class DatabaseManager:
    """Async SQLite database manager with context-manager support.

    Parameters
    ----------
    db_path:
        Filesystem path to the SQLite database file.  Created automatically
        on first ``initialize()`` call.
    """

    def __init__(self, db_path: str = "scanner.db") -> None:
        self.db_path = db_path
        self._connection: aiosqlite.Connection | None = None
        logger.debug("DatabaseManager configured with db_path=%s", db_path)

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "DatabaseManager":
        """Open the database connection and return *self*."""
        await self._connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        """Close the database connection on context exit."""
        await self.close()

    # ------------------------------------------------------------------
    # Connection helpers
    # ------------------------------------------------------------------

    async def _connect(self) -> None:
        """Establish the underlying aiosqlite connection."""
        if self._connection is not None:
            return
        try:
            self._connection = await aiosqlite.connect(self.db_path)
            # Return rows as sqlite3.Row for dict-like access.
            self._connection.row_factory = aiosqlite.Row
            # Enable WAL mode for better concurrent-read performance.
            await self._connection.execute("PRAGMA journal_mode=WAL;")
            await self._connection.execute("PRAGMA foreign_keys=ON;")
            logger.info("Database connection established: %s", self.db_path)
        except Exception as exc:
            logger.error("Failed to connect to database %s: %s", self.db_path, exc)
            raise DatabaseConnectionError(
                f"Cannot connect to database at {self.db_path}"
            ) from exc

    @property
    def _db(self) -> aiosqlite.Connection:
        """Return the active connection, raising if not connected."""
        if self._connection is None:
            raise DatabaseConnectionError(
                "Database is not connected. Call initialize() or use the async context manager."
            )
        return self._connection

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """Create tables and indexes if they do not already exist.

        Safe to call multiple times — all DDL uses ``IF NOT EXISTS``.
        """
        await self._connect()
        try:
            await self._db.execute(_CREATE_SCANNED_TWEETS)
            await self._db.execute(_CREATE_SCAN_SESSIONS)
            for idx_sql in _CREATE_INDEXES:
                await self._db.execute(idx_sql)
            await self._db.commit()
            logger.info("Database schema initialised successfully.")
        except Exception as exc:
            logger.error("Schema initialisation failed: %s", exc)
            raise DatabaseQueryError("Failed to initialise database schema") from exc

    # ------------------------------------------------------------------
    # Tweet operations
    # ------------------------------------------------------------------

    async def is_already_scanned(self, tweet_id: str) -> bool:
        """Return ``True`` if *tweet_id* has been persisted previously.

        Used for deduplication so we never process the same tweet twice.
        """
        try:
            cursor = await self._db.execute(
                "SELECT 1 FROM scanned_tweets WHERE tweet_id = ? LIMIT 1;",
                (tweet_id,),
            )
            row = await cursor.fetchone()
            return row is not None
        except Exception as exc:
            logger.error("Dedup check failed for tweet %s: %s", tweet_id, exc)
            raise DatabaseQueryError(
                f"Failed to check if tweet {tweet_id} was already scanned"
            ) from exc

    async def save_tweet_result(
        self,
        tweet_data: dict[str, Any],
        score: int,
        verdict: str,
        score_breakdown: dict[str, Any],
        notified: bool = False,
        expires_at: str | None = None,
    ) -> None:
        """Persist a scored tweet result.

        Parameters
        ----------
        tweet_data:
            Raw tweet payload — must contain at minimum ``tweet_id`` and
            ``author_username``.  Optional keys: ``author_name``,
            ``author_followers``, ``tweet_text``, ``tweet_url``,
            ``tweet_created_at``.
        score:
            Aggregate legitimacy / scam score.
        verdict:
            Human-readable verdict string (e.g. ``"LEGIT"``, ``"SCAM"``).
        score_breakdown:
            Per-signal scoring dict, serialised as JSON for storage.
        notified:
            Whether a notification has already been dispatched.
        expires_at:
            Optional ISO-8601 datetime after which the giveaway expires.
        """
        breakdown_json = json.dumps(score_breakdown, default=str)
        try:
            await self._db.execute(
                """
                INSERT OR REPLACE INTO scanned_tweets
                    (tweet_id, author_username, author_name, author_followers,
                     tweet_text, tweet_url, score, verdict, score_breakdown,
                     notified, expires_at, tweet_created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    tweet_data["tweet_id"],
                    tweet_data["author_username"],
                    tweet_data.get("author_name"),
                    tweet_data.get("author_followers", 0),
                    tweet_data.get("tweet_text"),
                    tweet_data.get("tweet_url"),
                    score,
                    verdict,
                    breakdown_json,
                    notified,
                    expires_at,
                    tweet_data.get("tweet_created_at"),
                ),
            )
            await self._db.commit()
            logger.debug(
                "Saved tweet %s — score=%d verdict=%s",
                tweet_data["tweet_id"],
                score,
                verdict,
            )
        except KeyError as exc:
            logger.error("tweet_data missing required key: %s", exc)
            raise DatabaseQueryError(
                f"tweet_data is missing a required field: {exc}"
            ) from exc
        except Exception as exc:
            logger.error(
                "Failed to save tweet %s: %s",
                tweet_data.get("tweet_id", "UNKNOWN"),
                exc,
            )
            raise DatabaseQueryError("Failed to save tweet result") from exc

    async def mark_notified(self, tweet_id: str) -> None:
        """Set the ``notified`` flag to ``TRUE`` for *tweet_id*."""
        try:
            await self._db.execute(
                "UPDATE scanned_tweets SET notified = TRUE WHERE tweet_id = ?;",
                (tweet_id,),
            )
            await self._db.commit()
            logger.debug("Marked tweet %s as notified.", tweet_id)
        except Exception as exc:
            logger.error("Failed to mark tweet %s as notified: %s", tweet_id, exc)
            raise DatabaseQueryError(
                f"Failed to mark tweet {tweet_id} as notified"
            ) from exc

    # ------------------------------------------------------------------
    # Session tracking
    # ------------------------------------------------------------------

    async def start_session(self) -> int:
        """Create a new scan session row and return its ID."""
        started_at = datetime.now(timezone.utc).isoformat()
        try:
            cursor = await self._db.execute(
                "INSERT INTO scan_sessions (started_at, status) VALUES (?, 'RUNNING');",
                (started_at,),
            )
            await self._db.commit()
            session_id = cursor.lastrowid
            if session_id is None:  # pragma: no cover — defensive
                raise DatabaseQueryError("lastrowid was None after INSERT")
            logger.info("Scan session %d started at %s.", session_id, started_at)
            return session_id
        except DatabaseQueryError:
            raise
        except Exception as exc:
            logger.error("Failed to start scan session: %s", exc)
            raise DatabaseQueryError("Failed to start scan session") from exc

    async def end_session(
        self,
        session_id: int,
        tweets_found: int,
        tweets_new: int,
        tweets_legit: int,
        tweets_scam: int,
        status: str = "COMPLETED",
        error_message: str | None = None,
    ) -> None:
        """Finalise an existing scan session with summary statistics.

        Parameters
        ----------
        session_id:
            The session ID returned by :meth:`start_session`.
        tweets_found / tweets_new / tweets_legit / tweets_scam:
            Aggregate counts for the session.
        status:
            Final status — typically ``"COMPLETED"`` or ``"FAILED"``.
        error_message:
            Optional error description if ``status`` is ``"FAILED"``.
        """
        completed_at = datetime.now(timezone.utc).isoformat()
        try:
            await self._db.execute(
                """
                UPDATE scan_sessions
                SET completed_at  = ?,
                    tweets_found  = ?,
                    tweets_new    = ?,
                    tweets_legit  = ?,
                    tweets_scam   = ?,
                    status        = ?,
                    error_message = ?
                WHERE id = ?;
                """,
                (
                    completed_at,
                    tweets_found,
                    tweets_new,
                    tweets_legit,
                    tweets_scam,
                    status,
                    error_message,
                    session_id,
                ),
            )
            await self._db.commit()
            logger.info(
                "Scan session %d ended — status=%s found=%d new=%d legit=%d scam=%d",
                session_id,
                status,
                tweets_found,
                tweets_new,
                tweets_legit,
                tweets_scam,
            )
        except Exception as exc:
            logger.error("Failed to end scan session %d: %s", session_id, exc)
            raise DatabaseQueryError(
                f"Failed to end scan session {session_id}"
            ) from exc

    # ------------------------------------------------------------------
    # Analytics & maintenance
    # ------------------------------------------------------------------

    async def get_stats(self) -> dict[str, Any]:
        """Return high-level scanner statistics.

        Returns
        -------
        dict with keys:
            ``total_scanned``, ``total_legit``, ``total_scam``,
            ``total_notified``, ``last_scan_time``.
        """
        try:
            cursor = await self._db.execute(
                "SELECT COUNT(*) AS cnt FROM scanned_tweets;"
            )
            total_scanned = (await cursor.fetchone())[0]  # type: ignore[index]

            cursor = await self._db.execute(
                "SELECT COUNT(*) AS cnt FROM scanned_tweets WHERE verdict = 'LEGIT';"
            )
            total_legit = (await cursor.fetchone())[0]  # type: ignore[index]

            cursor = await self._db.execute(
                "SELECT COUNT(*) AS cnt FROM scanned_tweets WHERE verdict = 'SCAM';"
            )
            total_scam = (await cursor.fetchone())[0]  # type: ignore[index]

            cursor = await self._db.execute(
                "SELECT COUNT(*) AS cnt FROM scanned_tweets WHERE notified = TRUE;"
            )
            total_notified = (await cursor.fetchone())[0]  # type: ignore[index]

            cursor = await self._db.execute(
                "SELECT MAX(scanned_at) AS last_scan FROM scanned_tweets;"
            )
            row = await cursor.fetchone()
            last_scan_time: str | None = row[0] if row else None  # type: ignore[index]

            stats = {
                "total_scanned": total_scanned,
                "total_legit": total_legit,
                "total_scam": total_scam,
                "total_notified": total_notified,
                "last_scan_time": last_scan_time,
            }
            logger.debug("Stats retrieved: %s", stats)
            return stats
        except Exception as exc:
            logger.error("Failed to retrieve stats: %s", exc)
            raise DatabaseQueryError("Failed to retrieve scanner stats") from exc

    async def cleanup_old(self, days: int = 30) -> int:
        """Delete scanned tweets older than *days* days.

        Returns the number of rows deleted.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        try:
            cursor = await self._db.execute(
                "DELETE FROM scanned_tweets WHERE scanned_at < ?;",
                (cutoff,),
            )
            await self._db.commit()
            deleted = cursor.rowcount
            logger.info(
                "Cleaned up %d tweet(s) older than %d days (cutoff=%s).",
                deleted,
                days,
                cutoff,
            )
            return deleted
        except Exception as exc:
            logger.error("Cleanup failed: %s", exc)
            raise DatabaseQueryError("Failed to clean up old records") from exc

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------

    async def close(self) -> None:
        """Gracefully close the database connection."""
        if self._connection is not None:
            try:
                await self._connection.close()
                logger.info("Database connection closed: %s", self.db_path)
            except Exception as exc:
                logger.warning("Error while closing database: %s", exc)
            finally:
                self._connection = None
