import os
import sqlite3
import threading
from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from core.infra.logger_config import logger
from core.shared.paths import get_app_root


class SQLiteBase:
    """Base class to abstract common SQLite database operations with WAL mode and transaction handling."""

    def __init__(self, db_path: str | Path) -> None:
        db_str = str(db_path)
        if db_str == ":memory:" or db_str.startswith("file:"):
            self.db_path = db_str
        else:
            p = Path(db_path)
            self.db_path = str(p if p.is_absolute() else get_app_root() / p)
        self._wal_configured = False
        self._wal_lock = threading.Lock()
        self._ensure_dir()

    def _ensure_dir(self) -> None:
        """Ensures that the directory containing the database file exists."""
        if self.db_path == ":memory:" or self.db_path.startswith("file:"):
            return
        directory = os.path.dirname(os.path.abspath(self.db_path))
        if not os.path.exists(directory):
            try:
                os.makedirs(directory, exist_ok=True)
            except Exception as e:
                logger.error(
                    f"Failed to create directory {directory} for SQLite database: {e}"
                )
                raise

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection]:
        """Context manager to yield a safe SQLite connection, executing WAL mode once and autocommitting."""
        conn = None
        try:
            # 5-second timeout to mitigate 'database is locked' errors during concurrent writes
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            conn.execute("PRAGMA busy_timeout=5000;")

            is_memory = self.db_path == ":memory:" or self.db_path.startswith(
                "file::memory:"
            )
            if not is_memory and not self._wal_configured:
                with self._wal_lock:
                    if not self._wal_configured:
                        # Enable WAL once per DB instance for improved read/write concurrency
                        conn.execute("PRAGMA journal_mode=WAL;")
                        self._wal_configured = True

            yield conn
            conn.commit()
        except sqlite3.Error as e:
            logger.error(f"SQLite database error on {self.db_path}: {e}")
            if conn:
                conn.rollback()
            raise
        finally:
            if conn:
                conn.close()

    def get_connection(self) -> AbstractContextManager[sqlite3.Connection]:
        """Alias context manager for connection()."""
        return self.connection()
