import tempfile
from pathlib import Path
from unittest.mock import patch

from core.persistence.history_db import HistoryManager


def test_history_manager_default_path_uses_app_root():
    with tempfile.TemporaryDirectory() as temp_dir:
        fake_root = Path(temp_dir)
        with patch("core.persistence.history_db.get_app_root", return_value=fake_root):
            with patch.dict(
                "core.persistence.history_db.config",
                {"paths": {"data_dir": "custom_data"}},
            ):
                hm = HistoryManager(db_path=None)
                try:
                    expected_db_path = str(fake_root / "custom_data" / "history.db")
                    assert (
                        Path(hm.db_path).resolve() == Path(expected_db_path).resolve()
                    )
                    assert (fake_root / "custom_data").is_dir()
                finally:
                    hm.close()


def test_history_manager_default_path_uses_user_data_dir():
    with tempfile.TemporaryDirectory() as temp_dir:
        fake_data_dir = Path(temp_dir)
        with patch(
            "core.persistence.history_db.get_user_data_dir", return_value=fake_data_dir
        ):
            with patch.dict(
                "core.persistence.history_db.config",
                {"paths": {"data_dir": "data"}},
            ):
                hm = HistoryManager(db_path=None)
                try:
                    expected_db_path = str(fake_data_dir / "history.db")
                    assert (
                        Path(hm.db_path).resolve() == Path(expected_db_path).resolve()
                    )
                finally:
                    hm.close()


def test_sqlite_base_sets_wal_once_and_busy_timeout_per_connection(
    tmp_path: Path, monkeypatch
):
    import sqlite3

    from core.shared.sqlite_base import SQLiteBase

    executed_pragmas: list[str] = []
    real_connect = sqlite3.connect

    class _ConnProxy:
        def __init__(self, real_conn: sqlite3.Connection) -> None:
            self._conn = real_conn

        def execute(self, sql: str, *args, **kwargs):
            if sql.strip().upper().startswith("PRAGMA"):
                executed_pragmas.append(sql.strip())
            return self._conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._conn, name)

    def fake_connect(*args, **kwargs):
        return _ConnProxy(real_connect(*args, **kwargs))

    monkeypatch.setattr("core.shared.sqlite_base.sqlite3.connect", fake_connect)

    db = SQLiteBase(tmp_path / "test_wal_once.db")
    with db.connection() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY)")
    with db.connection() as conn:
        conn.execute("INSERT INTO t DEFAULT VALUES")
    with db.connection() as conn:
        conn.execute("SELECT COUNT(*) FROM t")

    wal_calls = [p for p in executed_pragmas if "JOURNAL_MODE=WAL" in p.upper()]
    busy_calls = [p for p in executed_pragmas if "BUSY_TIMEOUT=5000" in p.upper()]
    assert len(wal_calls) == 1
    assert len(busy_calls) == 3


def test_sqlite_base_memory_db_skips_wal_pragma(monkeypatch):
    import sqlite3

    from core.shared.sqlite_base import SQLiteBase

    executed_pragmas: list[str] = []
    real_connect = sqlite3.connect

    class _ConnProxy:
        def __init__(self, real_conn: sqlite3.Connection) -> None:
            self._conn = real_conn

        def execute(self, sql: str, *args, **kwargs):
            if sql.strip().upper().startswith("PRAGMA"):
                executed_pragmas.append(sql.strip())
            return self._conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._conn, name)

    monkeypatch.setattr(
        "core.shared.sqlite_base.sqlite3.connect",
        lambda *a, **kw: _ConnProxy(real_connect(*a, **kw)),
    )

    db = SQLiteBase(":memory:")
    with db.connection():
        pass

    assert not any("JOURNAL_MODE=WAL" in p.upper() for p in executed_pragmas)
    assert any("BUSY_TIMEOUT=5000" in p.upper() for p in executed_pragmas)


def test_get_last_successful_json_skips_null_entries_from_sleep_and_mute(
    tmp_path: Path,
):
    hm = HistoryManager(db_path=str(tmp_path / "history_skip_null.db"))
    try:
        hm.log_execution(
            "abrir spotify",
            "voice",
            "open_spotify",
            "safe",
            "success",
            action_json='{"intent": "open_spotify", "steps": []}',
        )
        hm.log_execution(
            "ir dormir",
            "voice",
            "sleep",
            "safe",
            "success",
            action_json=None,
        )
        hm.log_execution(
            "silenciar",
            "voice",
            "mute",
            "safe",
            "success",
            action_json=None,
        )
        last = hm.get_last_successful_json()
        assert last == '{"intent": "open_spotify", "steps": []}'
    finally:
        hm.close()


def test_metrics_worker_calls_task_done_on_shutdown_sentinel(tmp_path: Path):
    hm = HistoryManager(db_path=str(tmp_path / "history_metrics_done.db"))
    hm.log_metric("test_metric", 1.5)
    hm.close()
    assert hm.metrics_queue.unfinished_tasks == 0
