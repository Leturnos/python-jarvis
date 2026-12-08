import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_shipped_config_has_no_absolute_workspaces():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8"))
    assert all(
        not Path(p).is_absolute()
        for p in cfg["tools"]["developer"]["allowed_workspaces"]
    )


def test_shipped_plugins_have_no_personal_commands():
    for f in (ROOT / "plugins").glob("*.yaml"):
        assert '"agy"' not in f.read_text("utf-8")


def test_pyproject_description_is_not_placeholder():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    assert data["project"]["description"] != "Add your description here"
    assert len(data["project"]["description"].strip()) > 10


def test_shipped_llm_defaults_avoid_retired_models():
    from core.shared.constants import DEFAULT_MODELS

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8"))
    providers = cfg["llm"]["providers"]
    retired = {"gemini-2.5-flash", "google/gemini-2.5-flash", "claude-3-5-haiku-latest"}

    for prov, entry in providers.items():
        model = entry["model"]
        assert model not in retired
        expected = DEFAULT_MODELS[prov].removeprefix("openrouter/")
        assert model == expected


def test_pyproject_declares_tts_dependencies_and_scripts_mypy():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    deps = [d.lower() for d in data["project"]["dependencies"]]
    assert any(d.startswith("espeakng-loader") for d in deps)
    assert any(d.startswith("phonemizer-fork") for d in deps)
    assert "scripts" in data["tool"]["mypy"]["files"]


def test_gitignore_ignores_portable_flag_and_env_variants():
    lines = {
        line.strip()
        for line in (ROOT / ".gitignore").read_text("utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "portable.flag" in lines
    assert ".env.*" in lines
    assert "!.env.example" in lines


def test_docs_exist_and_avoid_stale_keys():
    changelog = (ROOT / "CHANGELOG.md").read_text("utf-8")
    assert "1.0.0" in changelog

    readme = (ROOT / "README.md").read_text("utf-8")
    assert "Jarvis-windows-x64.zip" in readme
    assert "Painel do Jarvis" in readme
    assert "Mostrar Painel" not in readme
    assert "(`location`)" not in readme
    assert "playlists.json" in readme
    assert "portable.flag" in readme

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8"))
    assert "default_city" in cfg["tools"]["weather"]
    assert "location" not in cfg
    assert "ai" in cfg

    root_agents = (ROOT / "AGENTS.md").read_text("utf-8")
    assert "tools/" in root_agents
    assert "security/" in root_agents
    assert "pyside6-fluent-widgets" in root_agents
    assert "PyQt-Fluent-Widgets" not in root_agents
    assert "get_user_data_dir" in root_agents
    assert "get_user_config_path" in root_agents

    core_agents = (ROOT / "core" / "AGENTS.md").read_text("utf-8")
    assert "core/security/" in core_agents or "`security/`" in core_agents
    assert "core/tools/" in core_agents or "`tools/`" in core_agents
