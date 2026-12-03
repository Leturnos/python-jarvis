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
