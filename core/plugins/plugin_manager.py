import glob
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from core.infra.config import config, update_yaml_plugin_preset
from core.infra.logger_config import logger
from core.shared.paths import get_app_root, get_user_plugins_dir

_UNRESOLVED_ENV_VAR_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


def find_unresolved_env_vars(actions: list[dict[str, Any]]) -> list[str]:
    """Finds sorted unique unresolved '${VAR}' placeholders across plugin action structures."""
    found: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            found.update(_UNRESOLVED_ENV_VAR_RE.findall(node))
        elif isinstance(node, dict):
            for val in node.values():
                _walk(val)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(actions)
    return sorted(found)


class PluginManager:
    """Manages automation plugins and presets, with dynamic enable/disable controls."""

    def __init__(
        self,
        plugins_dir: str | Path | None = None,
        user_plugins_dir: str | Path | None = None,
    ) -> None:
        if plugins_dir is None:
            self.plugins_dir = str(get_app_root() / "plugins")
        else:
            p = Path(plugins_dir)
            self.plugins_dir = str(p if p.is_absolute() else get_app_root() / p)

        if user_plugins_dir is not None:
            up = Path(user_plugins_dir)
            self.user_plugins_dir: str | None = str(
                up if up.is_absolute() else get_app_root() / up
            )
        elif plugins_dir is None:
            self.user_plugins_dir = str(get_user_plugins_dir())
        else:
            self.user_plugins_dir = None

        self.intents: dict[
            str, Any
        ] = {}  # Map of intent_name -> { description, risk_level, actions, phrases, plugin_name, plugin_id }
        self.available_plugins: dict[str, dict[str, Any]] = {}
        self._builtin_plugin_ids: set[str] = set()
        self._change_listeners: list[Callable[[], None]] = []
        self.load_plugins()

    def register_change_listener(self, callback: Callable[[], None]) -> None:
        """Registers a callback function to be called when plugins are enabled or disabled."""
        self._change_listeners.append(callback)

    def _notify_listeners(self) -> None:
        """Notifies all registered listeners about plugin configuration changes."""
        for cb in self._change_listeners:
            try:
                cb()
            except Exception as e:
                logger.warning(f"Error notifying plugin change listener: {e}")

    def is_plugin_enabled(
        self, plugin_id: str, source: Literal["builtin", "user"] | None = None
    ) -> bool:
        """Checks whether a plugin is enabled according to configuration.

        User-only plugins (not overriding a built-in preset ID) default to enabled
        unless explicitly listed under plugins.disabled_presets.
        """
        plugins_cfg = config.get("plugins", {})
        effective_source = source or self.available_plugins.get(plugin_id, {}).get(
            "source", "builtin"
        )
        if effective_source == "user" and plugin_id not in self._builtin_plugin_ids:
            disabled_presets = plugins_cfg.get("disabled_presets")
            if isinstance(disabled_presets, list):
                return plugin_id not in disabled_presets
            return True

        if "enabled_presets" not in plugins_cfg:
            return True
        enabled_presets = plugins_cfg.get("enabled_presets")
        if not isinstance(enabled_presets, list):
            return True
        return plugin_id in enabled_presets

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> None:
        """Enables or disables a plugin preset, persists changes, and reloads active intents."""
        plugins_cfg = config.setdefault("plugins", {})
        is_user_only = (
            self.available_plugins.get(plugin_id, {}).get("source") == "user"
            and plugin_id not in self._builtin_plugin_ids
        )

        if is_user_only:
            update_yaml_plugin_preset(plugin_id, enabled, list_key="disabled_presets")
            raw_disabled = plugins_cfg.get("disabled_presets")
            disabled_list: list[str] = (
                raw_disabled if isinstance(raw_disabled, list) else []
            )
            plugins_cfg["disabled_presets"] = disabled_list
            if not enabled and plugin_id not in disabled_list:
                disabled_list.append(plugin_id)
            elif enabled and plugin_id in disabled_list:
                disabled_list.remove(plugin_id)
        else:
            update_yaml_plugin_preset(plugin_id, enabled)
            raw_enabled = plugins_cfg.get("enabled_presets")
            enabled_list: list[str] = (
                raw_enabled if isinstance(raw_enabled, list) else []
            )
            plugins_cfg["enabled_presets"] = enabled_list
            if enabled and plugin_id not in enabled_list:
                enabled_list.append(plugin_id)
            elif not enabled and plugin_id in enabled_list:
                enabled_list.remove(plugin_id)

        self.load_plugins()
        self._notify_listeners()
        logger.info(
            f"Plugin preset '{plugin_id}' set to {'enabled' if enabled else 'disabled'}."
        )

    def get_available_plugins(self) -> list[dict[str, Any]]:
        """Returns a list of all discovered plugins with metadata and enabled status."""
        return list(self.available_plugins.values())

    def _expand_vars(self, data: Any) -> Any:
        """Recursively expand environment variables in a dictionary or list."""
        if isinstance(data, dict):
            return {k: self._expand_vars(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [self._expand_vars(i) for i in data]
        elif isinstance(data, str):
            return os.path.expandvars(data)
        else:
            return data

    def _resolve_actions(
        self,
        actions: list[dict[str, Any]],
        shared_actions: dict[str, Any],
        plugin_name: str,
    ) -> list[dict[str, Any]]:
        """Resolves 'include' actions by replacing them with shared actions."""
        resolved: list[dict[str, Any]] = []
        for action in actions:
            if action.get("type") == "include":
                ref_name = action.get("name")
                if ref_name in shared_actions:
                    resolved.extend(shared_actions[ref_name])
                else:
                    logger.error(
                        f"Plugin '{plugin_name}': Shared action '{ref_name}' not found."
                    )
            else:
                resolved.append(action)
        return resolved

    def load_plugins(self) -> None:
        """Loads all YAML/JSON plugin files from built-in and user plugin directories."""
        self.intents.clear()
        self.available_plugins.clear()
        self._builtin_plugin_ids.clear()

        self._load_plugins_from_dir(
            self.plugins_dir, source="builtin", create_if_missing=True
        )

        if self.user_plugins_dir:
            try:
                same_dir = (
                    Path(self.user_plugins_dir).resolve()
                    == Path(self.plugins_dir).resolve()
                )
            except OSError:
                same_dir = self.user_plugins_dir == self.plugins_dir
            if not same_dir:
                self._load_plugins_from_dir(
                    self.user_plugins_dir, source="user", create_if_missing=False
                )

        logger.info(
            f"PluginManager initialization complete. Loaded {len(self.intents)} intents total from {len(self.available_plugins)} plugins."
        )

    def _load_plugins_from_dir(
        self,
        directory: str,
        source: Literal["builtin", "user"],
        create_if_missing: bool = False,
    ) -> None:
        """Loads plugin definitions from a single directory, allowing user overrides by plugin ID."""
        if not os.path.exists(directory):
            if create_if_missing:
                logger.warning(
                    f"Plugins directory '{directory}' not found. Creating it."
                )
                os.makedirs(directory, exist_ok=True)
            return

        plugin_files = sorted(
            glob.glob(os.path.join(directory, "*.yaml"))
            + glob.glob(os.path.join(directory, "*.yml"))
            + glob.glob(os.path.join(directory, "*.json"))
        )

        for file_path in plugin_files:
            try:
                with open(file_path, encoding="utf-8") as f:
                    plugin_data = yaml.safe_load(f)

                if not plugin_data or "commands" not in plugin_data:
                    logger.warning(f"Invalid or empty plugin file: {file_path}")
                    continue

                stem_id = Path(file_path).stem
                plugin_id = str(plugin_data.get("id") or stem_id).strip()
                plugin_name = plugin_data.get("name", plugin_id)
                plugin_desc = plugin_data.get("description", "")
                plugin_category = plugin_data.get("category", "Geral")
                plugin_version = str(plugin_data.get("version", "1.0.0"))

                if source == "builtin":
                    self._builtin_plugin_ids.add(plugin_id)

                # Drop intents previously registered by an overridden plugin with the same ID
                if plugin_id in self.available_plugins:
                    stale_intents = [
                        k
                        for k, v in self.intents.items()
                        if v.get("plugin_id") == plugin_id
                    ]
                    for stale_key in stale_intents:
                        del self.intents[stale_key]
                    logger.info(
                        f"User plugin '{plugin_id}' overriding built-in definition ({file_path})."
                    )

                is_enabled = self.is_plugin_enabled(plugin_id, source=source)

                raw_shared_actions = plugin_data.get("shared_actions", {})
                shared_actions = self._expand_vars(raw_shared_actions)
                commands = self._expand_vars(plugin_data["commands"])

                plugin_missing_env: set[str] = set()
                prepared_commands: list[
                    tuple[dict[str, Any], list[dict[str, Any]], list[str]]
                ] = []
                if isinstance(commands, list):
                    for cmd in commands:
                        if not isinstance(cmd, dict):
                            continue
                        resolved_actions = self._resolve_actions(
                            cmd.get("actions", []), shared_actions, plugin_name
                        )
                        unresolved = find_unresolved_env_vars(resolved_actions)
                        plugin_missing_env.update(unresolved)
                        prepared_commands.append((cmd, resolved_actions, unresolved))

                # Store metadata regardless of enabled status for UI management
                self.available_plugins[plugin_id] = {
                    "id": plugin_id,
                    "name": plugin_name,
                    "description": plugin_desc,
                    "category": plugin_category,
                    "version": plugin_version,
                    "file_path": file_path,
                    "source": source,
                    "is_enabled": is_enabled,
                    "missing_env": sorted(plugin_missing_env),
                    "commands_count": len(prepared_commands),
                    "commands": [
                        {
                            "intent": cmd.get("intent", ""),
                            "description": cmd.get("description", ""),
                            "phrases": cmd.get("phrases", []),
                            "risk_level": cmd.get("risk_level", "safe"),
                        }
                        for cmd, _, _ in prepared_commands
                    ],
                }

                # If disabled by user preference, skip registering intents
                if not is_enabled:
                    logger.debug(
                        f"Plugin '{plugin_id}' is disabled by user configuration. Skipping intents."
                    )
                    continue

                registered_count = 0
                for cmd, resolved_actions, unresolved in prepared_commands:
                    intent = cmd.get("intent")
                    if not intent:
                        logger.warning(f"Command without intent found in {plugin_name}")
                        continue

                    if unresolved:
                        logger.warning(
                            f"Skipping intent '{intent}' in plugin '{plugin_id}': "
                            f"unresolved environment variables {', '.join(unresolved)}."
                        )
                        continue

                    if intent in self.intents:
                        logger.warning(
                            f"Intent '{intent}' is being overwritten by plugin '{plugin_name}'"
                        )

                    self.intents[intent] = {
                        "description": cmd.get("description", ""),
                        "risk_level": cmd.get("risk_level", "safe"),
                        "phrases": cmd.get("phrases", []),
                        "actions": resolved_actions,
                        "plugin_name": plugin_name,
                        "plugin_id": plugin_id,
                    }
                    registered_count += 1

                logger.info(
                    f"Loaded {source} plugin '{plugin_name}' ({plugin_id}) with {registered_count} intents."
                )

            except Exception as e:
                logger.error(f"Failed to load plugin {file_path}: {e}")

    def get_intents(self) -> list[dict[str, Any]]:
        """Returns a list of all loaded active intent names, descriptions and phrases."""
        return [
            {
                "intent": k,
                "description": v["description"],
                "phrases": v.get("phrases", []),
                "risk_level": v["risk_level"],
                "plugin_name": v.get("plugin_name", ""),
                "plugin_id": v.get("plugin_id", ""),
                "category": self.available_plugins.get(v.get("plugin_id", ""), {}).get(
                    "category", "Geral"
                ),
            }
            for k, v in self.intents.items()
        ]

    def get_actions_for_intent(self, intent_name: str) -> list[dict[str, Any]] | None:
        """Returns the list of actions for a specific active intent."""
        if intent_name in self.intents:
            return cast(list[dict[str, Any]], self.intents[intent_name]["actions"])
        return None


# Singleton instance
plugin_manager = PluginManager()
