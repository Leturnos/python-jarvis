from pathlib import Path
from unittest.mock import MagicMock, patch

from core.execution.execution_plan import RiskLevel
from core.security.path_guard import PathGuard
from core.tools.git_tool import ScopedGitTool


def test_git_tool_metadata():
    tool = ScopedGitTool()
    assert tool.name == "git"
    assert tool.risk_level == RiskLevel.SAFE
    schema = tool.get_parameters_schema()
    assert "action" in schema["properties"]
    assert "workspace" in schema["properties"]


@patch("subprocess.run")
def test_git_status_success(mock_run, tmp_path: Path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    mock_proc = MagicMock()
    mock_proc.stdout = "## main...origin/main\n M core/controller.py\n?? new_file.py\n"
    mock_run.return_value = mock_proc

    tool = ScopedGitTool(path_guard=guard)
    result = tool.execute(action="status", workspace=str(workspace))

    assert result["success"] is True
    assert result["action"] == "status"
    assert "M core/controller.py" in result["output"]
    mock_run.assert_called_once()
    args, kwargs = mock_run.call_args
    assert args[0] == ["git", "status", "--short", "--branch"]
    assert kwargs["cwd"] == workspace.resolve()
    assert kwargs["check"] is True
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["timeout"] == 15.0
    assert kwargs["env"].get("GIT_TERMINAL_PROMPT") == "0"


@patch("subprocess.run")
def test_git_diff_summary_truncates(mock_run, tmp_path: Path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    # 10 lines of diff
    mock_proc = MagicMock()
    mock_proc.stdout = "\n".join(f"+ line {i}" for i in range(10))
    mock_run.return_value = mock_proc

    tool = ScopedGitTool(path_guard=guard)
    result = tool.execute(action="diff", workspace=str(workspace), max_lines=5)

    assert result["success"] is True
    assert result["truncated"] is True
    assert "line 4" in result["output"]
    assert "truncad" in result["output"].lower()


@patch("subprocess.run")
def test_git_commit_success(mock_run, tmp_path: Path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    mock_proc = MagicMock()
    mock_proc.stdout = "[main 1234567] feat: test commit\n 1 file changed\n"
    mock_run.return_value = mock_proc

    tool = ScopedGitTool(path_guard=guard, allow_commit=True)
    result = tool.execute(
        action="commit",
        workspace=str(workspace),
        message="feat: test commit",
        authorized=True,
    )

    assert result["success"] is True
    assert "[main 1234567]" in result["output"]
    mock_run.assert_called_once()
    args, kwargs = mock_run.call_args
    assert args[0] == ["git", "commit", "-m", "feat: test commit"]
    assert kwargs["cwd"] == workspace.resolve()
    assert kwargs["check"] is True
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["timeout"] == 20.0
    assert kwargs["env"].get("GIT_TERMINAL_PROMPT") == "0"


def test_git_tool_blocks_unauthorized_workspace(tmp_path: Path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    tool = ScopedGitTool(path_guard=guard)
    result = tool.execute(action="status", workspace="C:\\Windows")

    assert result["success"] is False
    assert "allowed workspace" in result["error"].lower()


def test_git_commit_disallowed_when_config_false(tmp_path: Path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])

    tool = ScopedGitTool(path_guard=guard, allow_commit=False)
    result = tool.execute(
        action="commit", workspace=str(workspace), message="feat: disallowed"
    )

    assert result["success"] is False
    assert "not allowed" in result["error"].lower()


@patch("subprocess.run")
def test_git_timeout_handling(mock_run, tmp_path: Path):
    import subprocess

    workspace = tmp_path / "repo"
    workspace.mkdir()
    guard = PathGuard(allowed_workspaces=[str(workspace)])
    mock_run.side_effect = subprocess.TimeoutExpired(cmd="git", timeout=15.0)

    tool = ScopedGitTool(path_guard=guard)
    result = tool.execute(action="status", workspace=str(workspace))

    assert result["success"] is False
    assert "expirou" in result["error"].lower()


@patch("subprocess.run")
def test_git_commit_requires_explicit_authorized_flag(mock_run, tmp_path: Path):
    tool = ScopedGitTool(path_guard=PathGuard([str(tmp_path)]), allow_commit=True)
    res_missing = tool.execute(
        action="commit", workspace=str(tmp_path), message="feat: test"
    )
    assert res_missing["success"] is False
    assert "não autorizado" in res_missing["error"].lower()
    res_false = tool.execute(
        action="commit",
        workspace=str(tmp_path),
        message="feat: test",
        authorized=False,
    )
    assert res_false["success"] is False
    res_truthy_str = tool.execute(
        action="commit",
        workspace=str(tmp_path),
        message="feat: test",
        authorized="true",
    )
    assert res_truthy_str["success"] is False
    mock_run.assert_not_called()
