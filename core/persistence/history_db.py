import queue
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from core.infra.config import config
from core.infra.logger_config import logger
from core.shared.paths import get_app_root, get_user_data_dir
from core.shared.sqlite_base import SQLiteBase


class HistoryManager(SQLiteBase):
    def __init__(self, db_path: str | None = None) -> None:
        if db_path is None:
            custom_data_dir = config.get("paths", {}).get("data_dir")
            if custom_data_dir and custom_data_dir != "data":
                custom_path = Path(custom_data_dir)
                if not custom_path.is_absolute():
                    custom_path = get_app_root() / custom_path
                db_path = str(custom_path / "history.db")
            else:
                db_path = str(get_user_data_dir() / "history.db")

        SQLiteBase.__init__(self, db_path)
        self._init_db()

        # Metrics background writer
        self.metrics_queue: queue.Queue[Any] = queue.Queue()
        self.worker_thread = threading.Thread(target=self._metrics_worker, daemon=True)
        self.worker_thread.start()

    def _init_db(self) -> None:
        """Initializes the SQLite database and creates the history table if it doesn't exist."""
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS command_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                        input_text TEXT,
                        input_source TEXT,
                        intent TEXT,
                        confidence REAL,
                        risk_level TEXT,
                        execution_status TEXT,
                        error_message TEXT,
                        action_json TEXT
                    )
                """)

                # Migration check: Add action_json if it doesn't exist
                cursor.execute("PRAGMA table_info(command_history)")
                columns = [column[1] for column in cursor.fetchall()]
                if "action_json" not in columns:
                    logger.info("Migrating history database: Adding action_json column")
                    cursor.execute(
                        "ALTER TABLE command_history ADD COLUMN action_json TEXT"
                    )

                # New table for rate limiting
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS api_usage (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT NOT NULL,
                        requests_count INTEGER DEFAULT 0,
                        tokens_count INTEGER DEFAULT 0,
                        UNIQUE(date)
                    )
                """)

                # New table for metrics
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS metrics (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                        metric_name TEXT NOT NULL,
                        metric_value REAL NOT NULL,
                        tags TEXT
                    )
                """)

                # Performance Indexes
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_history_status_intent
                    ON command_history(execution_status, intent, timestamp)
                """)
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_metrics_name_time
                    ON metrics(metric_name, timestamp)
                """)
        except Exception as e:
            logger.error(f"Failed to initialize history database: {e}")

    def log_execution(
        self,
        input_text: str,
        input_source: str,
        intent: str,
        risk_level: str,
        status: str,
        confidence: float = 1.0,
        error_msg: str | None = None,
        action_json: str | None = None,
    ) -> None:
        """Logs a command execution into the database."""
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO command_history
                    (timestamp, input_text, input_source, intent, confidence, risk_level, execution_status, error_message, action_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        datetime.now().isoformat(),
                        input_text,
                        input_source,
                        intent,
                        float(confidence),
                        risk_level,
                        status,
                        error_msg,
                        action_json,
                    ),
                )
                logger.debug(
                    f"History logged: {intent} ({status}) with confidence {confidence:.2f}"
                )
        except Exception as e:
            logger.error(f"Failed to log execution to history: {e}")

    def get_last_successful_json(self) -> str | None:
        """Returns the action_json of the most recent successful action (excluding replay/macro)."""
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT action_json FROM command_history
                    WHERE execution_status = 'success'
                    AND intent NOT IN ('replay', 'create_macro', 'explain_last_action')
                    AND action_json IS NOT NULL
                    ORDER BY timestamp DESC, id DESC
                    LIMIT 1
                """
                )
                row = cursor.fetchone()
                return row[0] if row else None
        except Exception as e:
            logger.error(f"Error retrieving last successful action_json: {e}")
            return None

    def get_recent_history_json(self, limit: int = 5) -> list[str]:
        """Returns the action_json of the last N successful actions."""
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT action_json FROM command_history
                    WHERE execution_status = 'success'
                    AND intent NOT IN ('replay', 'create_macro', 'explain_last_action')
                    AND action_json IS NOT NULL
                    ORDER BY timestamp DESC, id DESC
                    LIMIT ?
                """,
                    (limit,),
                )
                rows = cursor.fetchall()
                return [row[0] for row in rows]
        except Exception as e:
            logger.error(f"Error retrieving recent history json: {e}")
            return []

    def get_recent_interactions(self, limit: int = 3) -> list[dict[str, str]]:
        """Fetches the last N successful interactions for multi-turn LLM context."""
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT input_text, intent
                    FROM command_history
                    WHERE execution_status = 'success'
                    AND input_text IS NOT NULL
                    AND input_text != ''
                    AND input_text != 'N/A'
                    ORDER BY timestamp DESC
                    LIMIT ?
                """,
                    (limit,),
                )
                rows = cursor.fetchall()
                return [
                    {"query": str(r[0]), "intent": str(r[1])} for r in reversed(rows)
                ]
        except Exception as e:
            logger.error(f"Error retrieving recent interactions: {e}")
            return []

    def _metrics_worker(self) -> None:
        """Background thread that reads from metrics_queue and writes to SQLite in batches."""
        while True:
            metric = self.metrics_queue.get()
            if metric is None:  # Shutdown signal
                self.metrics_queue.task_done()
                break

            batch = [metric]
            should_stop = False
            while len(batch) < 50:
                try:
                    item = self.metrics_queue.get_nowait()
                    if item is None:
                        self.metrics_queue.task_done()
                        should_stop = True
                        break
                    batch.append(item)
                except queue.Empty:
                    break

            try:
                with self.connection() as conn:
                    cursor = conn.cursor()
                    cursor.executemany(
                        """
                        INSERT INTO metrics (timestamp, metric_name, metric_value, tags)
                        VALUES (?, ?, ?, ?)
                    """,
                        [(ts, name, float(val), tags) for ts, name, val, tags in batch],
                    )
            except Exception as e:
                logger.error(f"Error writing metric batch to DB: {e}")
            finally:
                for _ in batch:
                    self.metrics_queue.task_done()

            if should_stop:
                break

    def log_metric(
        self, metric_name: str, metric_value: float, tags: str | None = None
    ) -> None:
        """Enqueues a metric to be logged to the database asynchronously."""
        self.metrics_queue.put(
            (datetime.now().isoformat(), metric_name, metric_value, tags)
        )

    def get_recent_commands(self, limit: int = 10) -> list[str]:
        """Retrieves top unique recent execution command strings from SQLite history."""
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT input_text FROM command_history WHERE input_text IS NOT NULL AND input_text != '' ORDER BY id DESC LIMIT 50"
                )
                rows = cursor.fetchall()
                unique_commands = list(dict.fromkeys(r[0] for r in rows if r[0]))
                return unique_commands[:limit]
        except Exception as e:
            logger.error(f"Error fetching recent commands: {e}")
            return []

    def get_history(self, limit: int = 50) -> list[tuple[Any, ...]]:
        """Retrieves recent history records (id, timestamp, input_text, execution_status)."""
        try:
            with self.connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, timestamp, input_text, execution_status FROM command_history ORDER BY id DESC LIMIT ?",
                    (limit,),
                )
                return cursor.fetchall()
        except Exception as e:
            logger.error(f"Error fetching history records: {e}")
            return []

    def close(self) -> None:
        """Stops the background worker thread."""
        self.metrics_queue.put(None)
        if hasattr(self, "worker_thread") and self.worker_thread.is_alive():
            self.worker_thread.join(timeout=2.0)


# Singleton instance
history_manager = HistoryManager()
