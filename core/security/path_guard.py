import os
from pathlib import Path

from core.infra.config import config
from core.infra.logger_config import logger
from core.shared.errors import SecurityError
from core.shared.paths import get_app_root

_RESERVED_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


class PathGuard:
    """Validates filesystem paths against configured workspace boundaries.

    Enforces the Principle of Least Privilege by neutralizing directory traversal
    (e.g., '../'), symlink redirections, and access to system-critical directories.
    """

    def __init__(self, allowed_workspaces: list[str | Path] | None = None) -> None:
        self._workspaces: list[Path] = []
        if allowed_workspaces is not None and len(allowed_workspaces) > 0:
            for ws in allowed_workspaces:
                self._add_workspace(ws)
        else:
            # Fallback to config or application root directory
            configured = (
                config.get("tools", {})
                .get("developer", {})
                .get("allowed_workspaces", [])
            )
            if configured:
                for ws in configured:
                    self._add_workspace(ws)
            else:
                self._workspaces.append(get_app_root().resolve())

    def _add_workspace(self, workspace: str | Path) -> None:
        raw = Path(workspace).expanduser()
        # Relative entries are anchored to the app root, never to the CWD,
        # which can be C:\Windows\System32 when launched via autostart.
        p = (raw if raw.is_absolute() else get_app_root() / raw).resolve()
        if p not in self._workspaces:
            self._workspaces.append(p)

    def get_allowed_workspaces(self) -> list[Path]:
        """Returns the list of resolved, canonical allowed workspace paths."""
        return list(self._workspaces)

    def validate_path(
        self, path: str | Path, base_dir: str | Path | None = None
    ) -> Path:
        """Validates that a path is contained within at least one allowed workspace.

        Args:
            path: Target file or directory path (absolute or relative).
            base_dir: Optional base directory if path is relative.

        Returns:
            Resolved canonical Path.

        Raises:
            SecurityError: If path attempts traversal outside allowed workspaces.
        """
        raw_str = str(path)
        self._reject_unsafe_syntax(raw_str)
        raw_path = Path(raw_str)
        if raw_path.drive and not raw_path.is_absolute():
            raise SecurityError(f"Drive-relative path '{path}' is not allowed.")

        if not raw_path.is_absolute():
            base = Path(base_dir).resolve() if base_dir else get_app_root().resolve()
            candidate = (base / raw_path).resolve()
        else:
            candidate = raw_path.resolve()

        for ws in self._workspaces:
            try:
                if candidate.is_relative_to(ws):
                    return candidate
            except ValueError:
                continue

        logger.warning(
            f"PathGuard violation: '{path}' resolved to '{candidate}', "
            f"which is not within allowed workspaces: {[str(w) for w in self._workspaces]}"
        )
        raise SecurityError(f"Path '{path}' is not within any allowed workspace.")

    @staticmethod
    def _reject_unsafe_syntax(raw_str: str) -> None:
        """Rejects null bytes, NTFS alternate data streams and DOS device names."""
        if "\x00" in raw_str:
            raise SecurityError("Path contains a null byte.")
        drive, rest = os.path.splitdrive(raw_str)
        if ":" in rest:
            raise SecurityError(f"Path '{raw_str}' contains an invalid ':' (ADS).")
        for part in rest.replace("\\", "/").split("/"):
            stem = part.split(".", 1)[0].rstrip(" ").upper()
            if stem in _RESERVED_DEVICE_NAMES:
                raise SecurityError(f"Reserved Windows device name in '{raw_str}'.")

    def is_safe_path(
        self, path: str | Path, base_dir: str | Path | None = None
    ) -> bool:
        """Checks if a path is safe and within allowed workspaces without raising an error."""
        try:
            self.validate_path(path, base_dir=base_dir)
            return True
        except SecurityError:
            return False
