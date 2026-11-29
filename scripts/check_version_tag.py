"""Validates that a git release tag matches the version in pyproject.toml."""

import sys
import tomllib
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def check_version_tag(tag: str, pyproject_path: Path | None = None) -> None:
    """Raises SystemExit(1) if tag (without leading 'v') does not match project.version."""
    target = pyproject_path or (ROOT_DIR / "pyproject.toml")
    with open(target, "rb") as f:
        data = tomllib.load(f)

    expected = str(data.get("project", {}).get("version", "")).strip()
    actual = tag.strip().lstrip("vV")

    if not expected or actual != expected:
        print(
            f"Version mismatch: tag '{tag}' (normalized '{actual}') "
            f"does not match pyproject.toml version '{expected}'.",
            file=sys.stderr,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(
            "Usage: uv run python scripts/check_version_tag.py <tag>", file=sys.stderr
        )
        raise SystemExit(1)
    check_version_tag(sys.argv[1])
    print(f"Release tag '{sys.argv[1]}' matches pyproject.toml version.")
