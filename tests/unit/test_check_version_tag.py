from pathlib import Path

import pytest

from scripts.check_version_tag import check_version_tag


def test_check_version_tag_accepts_match(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "python-jarvis"\nversion = "1.0.0"\n', encoding="utf-8"
    )

    check_version_tag("v1.0.0", pyproject)
    check_version_tag("1.0.0", pyproject)


def test_check_version_tag_rejects_mismatch(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "python-jarvis"\nversion = "1.0.0"\n', encoding="utf-8"
    )

    with pytest.raises(SystemExit) as exc_info:
        check_version_tag("v1.0.1", pyproject)
    assert exc_info.value.code == 1


def test_release_workflow_valid_and_avoids_removed_openwakeword_helper():
    import yaml

    workflow_path = (
        Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"
    )
    text = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(text)
    assert parsed["name"] == "Release"
    assert "download_models" not in text
    assert "dist/Jarvis-windows-x64.zip" in text
    assert "dist/SHA256SUMS.txt" in text
