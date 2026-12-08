from pathlib import Path
from unittest.mock import patch

from core.cache.sqlite_cache import SQLiteLLMCache
from core.media.providers.spotify import SpotifyProvider
from core.plugins.macro_manager import MacroManager
from core.plugins.plugin_manager import PluginManager
from core.shared.paths import get_app_root, get_user_plugins_dir
from core.shared.sqlite_base import SQLiteBase


def test_plugin_manager_resolves_against_app_root_when_cwd_is_arbitrary(
    tmp_path, monkeypatch
):
    # Simulate Windows Startup Registry running from C:\Windows\System32 (or arbitrary dir)
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    assert Path.cwd() == fake_system32

    # Default arguments resolve to app_root / "plugins"
    pm = PluginManager()
    app_root = get_app_root()
    expected_plugins_dir = str(app_root / "plugins")
    assert pm.plugins_dir == expected_plugins_dir
    assert not (fake_system32 / "plugins").exists()


def test_plugin_manager_custom_paths(tmp_path, monkeypatch):
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    # 1. Custom relative path resolves against get_app_root()
    pm_rel = PluginManager(plugins_dir="custom_plugins")
    assert pm_rel.plugins_dir == str(get_app_root() / "custom_plugins")
    assert not (fake_system32 / "custom_plugins").exists()

    # 2. Custom absolute path is preserved as-is
    abs_plugins = tmp_path / "abs_plugins"
    abs_plugins.mkdir()
    pm_abs = PluginManager(plugins_dir=abs_plugins)
    assert pm_abs.plugins_dir == str(abs_plugins)


def test_macro_manager_resolves_against_app_root_when_cwd_is_arbitrary(
    tmp_path, monkeypatch
):
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    mm = MacroManager()
    expected_macros_path = str(get_user_plugins_dir() / "macros.yaml")
    assert mm.macros_path == expected_macros_path
    assert not (fake_system32 / "plugins").exists()
    assert not (fake_system32 / "custom_plugins").exists()


def test_macro_manager_custom_paths(tmp_path, monkeypatch):
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    # 1. Custom relative path resolves against get_app_root()
    mm_rel = MacroManager(macros_path="custom/macro.yaml")
    assert mm_rel.macros_path == str(get_app_root() / "custom" / "macro.yaml")

    # 2. Custom absolute path is preserved as-is
    abs_macro = tmp_path / "custom_macro.yaml"
    mm_abs = MacroManager(macros_path=abs_macro)
    assert mm_abs.macros_path == str(abs_macro)


def test_sqlite_cache_resolves_against_app_root_when_cwd_is_arbitrary(
    tmp_path, monkeypatch
):
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    # Mock _init_db to avoid writing to real data/llm_cache.db in unit test
    with patch.object(SQLiteLLMCache, "_init_db"):
        cache = SQLiteLLMCache()
        expected_db_path = str(get_app_root() / "data" / "llm_cache.db")
        assert cache.db_path == expected_db_path
        assert not (fake_system32 / "data").exists()


def test_sqlite_cache_in_memory():
    # Verify that in-memory cache connections work without OperationalError
    cache = SQLiteLLMCache(db_path=":memory:")
    assert cache.db_path == ":memory:"
    with cache.connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)


def test_sqlite_base_resolves_relative_paths_against_app_root(tmp_path, monkeypatch):
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    # Use a mock or isolated name
    base = SQLiteBase(tmp_path / "isolated.db")
    assert base.db_path == str(tmp_path / "isolated.db")

    # Relative path
    base_rel = SQLiteBase("isolated_rel.db")
    assert base_rel.db_path == str(get_app_root() / "isolated_rel.db")
    assert not (fake_system32 / "isolated_rel.db").exists()


def test_sqlite_base_supports_memory_database():
    base = SQLiteBase(":memory:")
    assert base.db_path == ":memory:"
    with base.connection() as conn:
        cursor = conn.cursor()
        cursor.execute("CREATE TABLE test_mem (id INT);")
        cursor.execute("INSERT INTO test_mem VALUES (42);")
        cursor.execute("SELECT id FROM test_mem;")
        assert cursor.fetchone() == (42,)


def test_spotify_provider_resolves_against_app_root_when_cwd_is_arbitrary(
    tmp_path, monkeypatch
):
    fake_system32 = tmp_path / "system32"
    fake_system32.mkdir()
    monkeypatch.chdir(fake_system32)

    sp = SpotifyProvider()
    expected_playlists_path = str(get_app_root() / "data" / "media" / "playlists.json")
    assert sp.playlists_path == expected_playlists_path
    assert not (fake_system32 / "data").exists()


def test_get_user_config_path_and_log_dir_dev_mode():
    from core.shared.paths import get_app_root, get_log_dir, get_user_config_path

    # In non-frozen (dev) mode, resolves to project root
    assert get_user_config_path() == get_app_root() / "config.yaml"
    assert get_log_dir() == get_app_root() / "logs"


def test_get_user_config_path_and_log_dir_frozen_mode(tmp_path, monkeypatch):
    import sys

    from core.shared.paths import get_log_dir, get_user_config_path

    fake_appdata = tmp_path / "AppData" / "Roaming"
    fake_appdata.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(fake_appdata))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    fake_app_root = tmp_path / "JarvisApp"
    fake_app_root.mkdir()
    template_config = fake_app_root / "config.yaml"
    template_config.write_text("template: true", encoding="utf-8")
    legacy_logs = fake_app_root / "logs"
    legacy_logs.mkdir()
    (legacy_logs / "jarvis.log").write_text("legacy log line", encoding="utf-8")

    with patch("core.shared.paths.get_app_root", return_value=fake_app_root):
        config_path = get_user_config_path()
        assert config_path == fake_appdata / "Jarvis" / "config.yaml"
        assert config_path.exists()
        assert config_path.read_text(encoding="utf-8") == "template: true"

        log_dir = get_log_dir()
        assert log_dir == fake_appdata / "Jarvis" / "logs"
        assert log_dir.exists()
        assert (log_dir / "jarvis.log").exists()
        assert (log_dir / "jarvis.log").read_text(encoding="utf-8") == "legacy log line"


def test_get_user_config_path_and_log_dir_portable_mode(tmp_path, monkeypatch):
    import sys

    from core.shared.paths import get_log_dir, get_user_config_path

    fake_appdata = tmp_path / "AppData" / "Roaming"
    fake_appdata.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(fake_appdata))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    fake_app_root = tmp_path / "JarvisApp"
    fake_app_root.mkdir()
    (fake_app_root / "portable.flag").touch()
    (fake_app_root / "config.yaml").write_text("portable: true", encoding="utf-8")

    with patch("core.shared.paths.get_app_root", return_value=fake_app_root):
        config_path = get_user_config_path()
        assert config_path == fake_app_root / "config.yaml"

        log_dir = get_log_dir()
        assert log_dir == fake_app_root / "logs"


def test_manage_autostart_uses_context_manager_and_minimal_permissions(tmp_path):
    import sys
    from unittest.mock import MagicMock, call

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key

    with (
        patch.object(utils, "winreg") as mock_winreg,
        patch.object(sys, "frozen", True, create=True),
        patch.object(sys, "executable", str(tmp_path / "Jarvis.exe")),
    ):
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_SET_VALUE = 2
        mock_winreg.REG_SZ = 1
        mock_winreg.OpenKey.return_value = mock_key

        res = utils.manage_autostart(enable=True)
        assert "successfully added" in res
        assert mock_winreg.OpenKey.call_args_list == [
            call(1, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, 2),
            call(
                1,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
                0,
                2,
            ),
        ]
        mock_winreg.DeleteValue.assert_called_once_with(mock_key, "JarvisAI")
        assert mock_key.__exit__.call_count == 2


def test_manage_autostart_enable_ignores_missing_startup_approved_override(tmp_path):
    import sys
    from unittest.mock import MagicMock

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key

    with (
        patch.object(utils, "winreg") as mock_winreg,
        patch.object(sys, "frozen", True, create=True),
        patch.object(sys, "executable", str(tmp_path / "Jarvis.exe")),
    ):
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_SET_VALUE = 2
        mock_winreg.REG_SZ = 1
        mock_winreg.OpenKey.return_value = mock_key
        mock_winreg.DeleteValue.side_effect = FileNotFoundError()

        res = utils.manage_autostart(enable=True)
        assert "successfully added" in res


def test_is_autostart_enabled_check_false_when_startup_approved_disabled():
    from unittest.mock import MagicMock

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key

    with patch.object(utils, "winreg") as mock_winreg:
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_READ = 131097
        mock_winreg.OpenKey.return_value = mock_key
        mock_winreg.QueryValueEx.side_effect = [
            ('"C:\\Jarvis\\Jarvis.exe" --hidden', 1),
            (b"\x03" + b"\x00" * 11, 3),
        ]

        assert utils.is_autostart_enabled_check() is False
        assert mock_key.__exit__.call_count == 2


def test_is_autostart_enabled_check_true_when_startup_approved_enabled():
    from unittest.mock import MagicMock

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key

    with patch.object(utils, "winreg") as mock_winreg:
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_READ = 131097
        mock_winreg.OpenKey.return_value = mock_key
        mock_winreg.QueryValueEx.side_effect = [
            ('"C:\\Jarvis\\Jarvis.exe" --hidden', 1),
            (b"\x02" + b"\x00" * 11, 3),
        ]

        assert utils.is_autostart_enabled_check() is True
        assert mock_key.__exit__.call_count == 2


def test_is_autostart_enabled_check_true_when_startup_approved_missing():
    from unittest.mock import MagicMock

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key

    with patch.object(utils, "winreg") as mock_winreg:
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_READ = 131097
        mock_winreg.OpenKey.return_value = mock_key
        mock_winreg.QueryValueEx.side_effect = [
            ('"C:\\Jarvis\\Jarvis.exe" --hidden', 1),
            FileNotFoundError(),
        ]

        assert utils.is_autostart_enabled_check() is True
        assert mock_key.__exit__.call_count == 2


def test_manage_autostart_disable_safe_unlink_and_closes_key(tmp_path):
    from unittest.mock import MagicMock

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key
    res_dir = tmp_path / "resources"
    res_dir.mkdir()

    with (
        patch.object(utils, "winreg") as mock_winreg,
        patch.object(utils, "get_resources_dir", return_value=res_dir),
    ):
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_SET_VALUE = 2
        mock_winreg.OpenKey.return_value = mock_key

        # Even when launcher.vbs does not exist, safe unlink must not fail
        res = utils.manage_autostart(enable=False)
        assert "removed from Startup" in res
        mock_key.__exit__.assert_called_once()


def test_is_autostart_enabled_check_closes_key_on_missing_value():
    from unittest.mock import MagicMock

    from core.shared import utils

    mock_key = MagicMock()
    mock_key.__enter__.return_value = mock_key

    with patch.object(utils, "winreg") as mock_winreg:
        mock_winreg.HKEY_CURRENT_USER = 1
        mock_winreg.KEY_READ = 131097
        mock_winreg.OpenKey.return_value = mock_key
        mock_winreg.QueryValueEx.side_effect = FileNotFoundError()

        assert utils.is_autostart_enabled_check() is False
        mock_winreg.OpenKey.assert_called_once_with(
            1, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, 131097
        )
        mock_key.__exit__.assert_called_once()
