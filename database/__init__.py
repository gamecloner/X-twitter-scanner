"""Database module for the Twitter Crypto Giveaway Scanner.

Exports the DatabaseManager class for async SQLite persistence
of scanned tweets and scan session metadata.
"""

from database.db_manager import DatabaseManager

__all__ = ["DatabaseManager"]
