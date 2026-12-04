from pathlib import Path

import pytest

from core.security.path_guard import PathGuard
from core.shared.errors import SecurityError


def test_path_guard_allows_paths_within_workspace(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    sub_file = workspace / "src" / "main.py"
    sub_file.parent.mkdir(parents=True)
    sub_file.write_text("print('hello')", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])

    validated = guard.validate_path(sub_file)
    assert validated == sub_file.resolve()
    assert guard.is_safe_path(sub_file) is True


def test_path_guard_resolves_relative_subpaths(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    # Relative to workspace
    validated = guard.validate_path("src/app.py", base_dir=workspace)
    assert validated == (workspace / "src" / "app.py").resolve()
    assert guard.is_safe_path("src/app.py", base_dir=workspace) is True


def test_path_guard_blocks_directory_traversal(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    outside_file = tmp_path / "secret.txt"
    outside_file.write_text("secret", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])

    traversal_path = workspace / ".." / "secret.txt"
    with pytest.raises(SecurityError) as exc_info:
        guard.validate_path(traversal_path)

    assert "not within any allowed workspace" in str(exc_info.value).lower()
    assert guard.is_safe_path(traversal_path) is False


def test_path_guard_blocks_system_directories(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    system_paths = ["C:\\Windows\\System32", "C:\\Program Files", "/etc/passwd"]
    for p in system_paths:
        with pytest.raises(SecurityError):
            guard.validate_path(p)
        assert guard.is_safe_path(p) is False


def test_path_guard_defaults_to_project_root_when_empty():
    from core.shared.paths import get_app_root

    guard = PathGuard(allowed_workspaces=[])
    allowed = guard.get_allowed_workspaces()
    assert len(allowed) >= 1
    assert get_app_root().resolve() in allowed


def test_path_guard_relative_workspace_anchors_to_app_root_not_cwd(
    tmp_path, monkeypatch
):
    fake_root, fake_cwd = tmp_path / "jarvis_root", tmp_path / "System32"
    fake_root.mkdir()
    fake_cwd.mkdir()
    monkeypatch.setattr("core.security.path_guard.get_app_root", lambda: fake_root)
    monkeypatch.chdir(fake_cwd)
    guard = PathGuard(allowed_workspaces=["."])
    assert guard.get_allowed_workspaces() == [fake_root.resolve()]
    assert guard.is_safe_path(fake_cwd / "hosts") is False
    assert guard.is_safe_path("README.md") is True


@pytest.mark.parametrize(
    "bad_path",
    [
        "CON",
        "nul.txt",
        "sub/PRN",
        "readme.md:Zone.Identifier",
        "a\x00b.txt",
        "C:rel.txt",
    ],
)
def test_path_guard_rejects_windows_reserved_ads_null_and_drive_relative(
    tmp_path, bad_path
):
    guard = PathGuard(allowed_workspaces=[str(tmp_path)])
    with pytest.raises(SecurityError):
        guard.validate_path(bad_path, base_dir=tmp_path)


def test_path_guard_does_not_expand_env_vars_in_untrusted_path(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN_TEST", "topsecret_val")
    guard = PathGuard(allowed_workspaces=[str(tmp_path)])
    validated = guard.validate_path("%SECRET_TOKEN_TEST%", base_dir=tmp_path)
    assert "topsecret_val" not in str(validated)
