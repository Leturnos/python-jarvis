from pathlib import Path

from core.execution.execution_plan import RiskLevel
from core.security.path_guard import PathGuard
from core.tools.project_tool import ProjectInspectTool


def test_project_tool_metadata():
    tool = ProjectInspectTool()
    assert tool.name == "project_inspect"
    assert tool.risk_level == RiskLevel.SAFE
    schema = tool.get_parameters_schema()
    assert "action" in schema["properties"]


def test_project_tool_list_files(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    (workspace / "file1.py").write_text("a = 1", encoding="utf-8")
    sub = workspace / "sub"
    sub.mkdir()
    (sub / "file2.py").write_text("b = 2", encoding="utf-8")

    # Ignored directory
    git_dir = workspace / ".git"
    git_dir.mkdir()
    (git_dir / "HEAD").write_text("ref", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    tool = ProjectInspectTool(path_guard=guard)

    result = tool.execute(action="list_files", workspace=str(workspace), max_depth=2)
    assert result["success"] is True
    assert "file1.py" in result["tree"]
    assert "file2.py" in result["tree"]
    assert ".git" not in result["tree"]


def test_project_tool_read_file_snippet(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    target_file = workspace / "sample.py"
    target_file.write_text("print('hello world')\n", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    tool = ProjectInspectTool(path_guard=guard)

    result = tool.execute(action="read_file", file_path=str(target_file))
    assert result["success"] is True
    assert "print('hello world')" in result["content"]


def test_project_tool_read_file_truncation(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    target_file = workspace / "large.txt"
    target_file.write_text("A" * 200, encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    tool = ProjectInspectTool(path_guard=guard)

    result = tool.execute(action="read_file", file_path=str(target_file), max_bytes=50)
    assert result["success"] is True
    assert result["truncated"] is True
    assert len(result["content"]) == 50


def test_project_tool_blocks_traversal_on_read(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    outside = tmp_path / "secret.env"
    outside.write_text("KEY=123", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    tool = ProjectInspectTool(path_guard=guard)

    result = tool.execute(action="read_file", file_path=str(outside))
    assert result["success"] is False
    assert "allowed workspace" in result["error"].lower()


def test_project_tool_blocks_protected_files(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    env_file = workspace / ".env"
    env_file.write_text("OPENAI_API_KEY=sk-test", encoding="utf-8")
    cfg_file = workspace / "config.yaml"
    cfg_file.write_text("dry_run: true", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    tool = ProjectInspectTool(path_guard=guard)

    # Read .env blocked even if inside workspace
    res_env = tool.execute(action="read_file", file_path=str(env_file))
    assert res_env["success"] is False
    assert "protegido" in res_env["error"].lower()

    # Read config.yaml blocked
    res_cfg = tool.execute(action="read_file", file_path=str(cfg_file))
    assert res_cfg["success"] is False
    assert "protegido" in res_cfg["error"].lower()

    # List files hides protected files
    res_list = tool.execute(action="list_files", workspace=str(workspace))
    assert res_list["success"] is True
    assert ".env" not in res_list["tree"]
    assert "config.yaml" not in res_list["tree"]


def test_project_tool_read_file_relative_path_uses_workspace_as_base(tmp_path: Path):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    (workspace / "notes.py").write_text("x = 42", encoding="utf-8")

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    tool = ProjectInspectTool(path_guard=guard)

    result = tool.execute(
        action="read_file", workspace=str(workspace), file_path="notes.py"
    )
    assert result["success"] is True
    assert "x = 42" in result["content"]


def test_project_tool_list_files_skips_symlinks_escaping_workspace(
    tmp_path: Path, monkeypatch
):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("s = 1", encoding="utf-8")
    link_dir = workspace / "link"
    real_symlink = True
    try:
        link_dir.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        # Windows without Developer Mode/Admin denies os.symlink; simulate symlink check cleanly.
        real_symlink = False
        link_dir.mkdir()
        (link_dir / "secret.py").write_text("s = 1", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def fake_is_symlink(self: Path) -> bool:
            if self == link_dir:
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    if not real_symlink:
        orig_is_safe_path = guard.is_safe_path

        def fake_is_safe_path(path: str | Path) -> bool:
            if Path(path) == link_dir:
                return False
            return orig_is_safe_path(path)

        monkeypatch.setattr(guard, "is_safe_path", fake_is_safe_path)

    tool = ProjectInspectTool(path_guard=guard)

    result = tool.execute(action="list_files", workspace=str(workspace), max_depth=3)
    assert result["success"] is True
    assert "secret.py" not in result["tree"]


def test_project_tool_list_files_skips_junctions_escaping_workspace(
    tmp_path: Path, monkeypatch
):
    workspace = tmp_path / "my_project"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("s = 1", encoding="utf-8")

    # Simulate an NTFS junction inside workspace pointing to outside
    junction_dir = workspace / "junction_escape"
    junction_dir.mkdir()
    (junction_dir / "secret.py").write_text("s = 1", encoding="utf-8")

    orig_is_junction = Path.is_junction

    def fake_is_junction(self: Path) -> bool:
        if self == junction_dir:
            return True
        return orig_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", fake_is_junction)

    guard = PathGuard(allowed_workspaces=[str(workspace)])
    # Ensure guard.is_safe_path returns False for the junction escaping workspace
    orig_is_safe_path = guard.is_safe_path

    def fake_is_safe_path(path: str | Path) -> bool:
        if Path(path) == junction_dir:
            return False
        return orig_is_safe_path(path)

    monkeypatch.setattr(guard, "is_safe_path", fake_is_safe_path)

    tool = ProjectInspectTool(path_guard=guard)
    result = tool.execute(action="list_files", workspace=str(workspace), max_depth=3)
    assert result["success"] is True
    assert "junction_escape" not in result["tree"]
    assert "secret.py" not in result["tree"]
