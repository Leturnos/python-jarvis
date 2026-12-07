import glob
import hashlib
import os
import re
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from core.execution.execution_plan import RiskLevel
from core.infra.config import config, update_yaml_plugin_preset
from core.infra.logger_config import logger
from core.shared.paths import get_app_root, get_user_plugins_dir

_UNRESOLVED_ENV_VAR_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")
_ENV_VAR_EXPAND_RE = re.compile(
    r"\$\{([A-Za-z0-9_]+)\}|%([A-Za-z0-9_]+)%|\$([A-Za-z_][A-Za-z0-9_]*)"
)
_SECRET_ENV_SUFFIXES = ("_API_KEY", "_SECRET", "_TOKEN", "_PASSWORD")
VALID_PLUGIN_ACTION_TYPES = frozenset(
    {
        "system_open",
        "system_exec",
        "keyboard_shortcut",
        "wait",
        "type_and_enter",
        "open_app",
        "command",
        "hotkey",
        "write",
        "navigate",
        "focus_window",
    }
)
VALID_PLUGIN_RISK_LEVELS = frozenset(level.value for level in RiskLevel)
_YAML_ID_FALLBACK_RE = re.compile(
    r'^\s*id\s*:\s*["\']?([A-Za-z0-9_-]+)["\']?', re.MULTILINE
)
USER_PLUGINS_README_FILENAME = "LEIA-ME.txt"
USER_PLUGINS_README_CONTENT = """\
========================================================================
JARVIS AI — PASTA DE PLUGINS DO USUÁRIO
========================================================================

Os arquivos .yaml (ou .yml / .json) salvos nesta pasta são carregados
automaticamente pelo Jarvis e SOBREVIVEM A TODAS AS ATUALIZAÇÕES.

------------------------------------------------------------------------
1. COMO PERSONALIZAR UM PLUGIN OFICIAL
------------------------------------------------------------------------
- Na aba "Plugins" do Jarvis, clique em "Personalizar" no card desejado.
- O Jarvis copia o YAML oficial para esta pasta e abre o arquivo para
  edição.
- Assim que você editar, salvar e clicar em "Recarregar", seu arquivo
  passa a sobrescrever o plugin oficial automaticamente.
- Se houver algum erro de sintaxe ou estrutura no arquivo editado, o
  Jarvis mantém o plugin oficial funcionando como fallback e avisa no
  card para você corrigir.
- Para voltar ao plugin oficial original, clique em "Restaurar padrão"
  no card do plugin (ou apague o arquivo personalizado desta pasta e
  clique em "Recarregar").

------------------------------------------------------------------------
2. COMO CRIAR UM NOVO PLUGIN DO ZERO
------------------------------------------------------------------------
Crie um arquivo com extensão .yaml nesta pasta (ex: meu_plugin.yaml)
seguindo a estrutura abaixo. Novos plugins criados aqui já entram
ativos por padrão.

Exemplo (meu_plugin.yaml):

id: "meu_plugin"
name: "Meus Comandos"
description: "Atalhos personalizados do meu dia a dia"
category: "Geral"
version: "1.0.0"

commands:
  - intent: "abrir_meu_site"
    phrases:
      - "abrir meu site"
      - "ir para meu site"
    description: "Abre meu portal favorito no navegador"
    risk_level: "safe"
    actions:
      - type: "system_open"
        target: "https://example.com"

  - intent: "atalho_exemplo"
    phrases:
      - "rodar atalho exemplo"
    description: "Executa um atalho de teclado"
    risk_level: "safe"
    actions:
      - type: "keyboard_shortcut"
        keys: ["ctrl", "shift", "p"]

Dica: você pode referenciar variáveis do arquivo .env usando ${NOME_VAR}.

------------------------------------------------------------------------
3. COMO APLICAR AS ALTERAÇÕES
------------------------------------------------------------------------
Depois de criar ou salvar um arquivo .yaml, volte para a aba "Plugins"
do Jarvis e clique no botão "Recarregar" (ícone de sincronizar).

(Este arquivo LEIA-ME.txt é ignorado pelo carregador de plugins.)
"""


def _file_content_hash(path: Path) -> str:
    """Computes a line-ending-normalized SHA-256 digest of a plugin file."""
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def ensure_user_plugins_readme(user_dir: str | Path) -> Path:
    """Creates LEIA-ME.txt inside the user plugins directory if missing (never overwrites)."""
    target_dir = Path(user_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    readme_path = target_dir / USER_PLUGINS_README_FILENAME
    if not readme_path.exists():
        readme_path.write_text(USER_PLUGINS_README_CONTENT, encoding="utf-8")
    return readme_path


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
        self._builtin_plugins_meta: dict[str, dict[str, str]] = {}
        self.plugin_load_errors: list[dict[str, Any]] = []
        self._change_listeners: list[Callable[[], None]] = []
        self._lock = threading.RLock()
        self.load_plugins()

    def register_change_listener(self, callback: Callable[[], None]) -> None:
        """Registers a callback function to be called when plugins are enabled or disabled."""
        with self._lock:
            self._change_listeners.append(callback)

    def _notify_listeners(self) -> None:
        """Notifies all registered listeners about plugin configuration changes."""
        with self._lock:
            listeners = list(self._change_listeners)
        for cb in listeners:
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
        with self._lock:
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
        with self._lock:
            plugins_cfg = config.setdefault("plugins", {})
            is_user_only = (
                self.available_plugins.get(plugin_id, {}).get("source") == "user"
                and plugin_id not in self._builtin_plugin_ids
            )

            if is_user_only:
                update_yaml_plugin_preset(
                    plugin_id, enabled, list_key="disabled_presets"
                )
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
        with self._lock:
            return [dict(meta) for meta in self.available_plugins.values()]

    def _expand_vars(self, data: Any) -> Any:
        """Recursively expand non-secret, non-empty environment variables in data."""
        if isinstance(data, dict):
            return {k: self._expand_vars(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self._expand_vars(i) for i in data]
        if isinstance(data, str):

            def _replace(match: re.Match[str]) -> str:
                var_name = match.group(1) or match.group(2) or match.group(3)
                if var_name.upper().endswith(_SECRET_ENV_SUFFIXES):
                    logger.warning(
                        f"Refusing to expand secret environment variable '{var_name}' in plugin."
                    )
                    return match.group(0)
                val = os.environ.get(var_name)
                if val is None or not val.strip():
                    return match.group(0)
                return val

            return _ENV_VAR_EXPAND_RE.sub(_replace, data)
        return data

    def _resolve_actions(
        self,
        actions: list[dict[str, Any]],
        shared_actions: dict[str, Any],
        plugin_name: str,
    ) -> list[dict[str, Any]]:
        """Resolves 'include' actions and validates all action types."""
        resolved: list[dict[str, Any]] = []
        for action in actions:
            if not isinstance(action, dict):
                raise ValueError(
                    f"Plugin '{plugin_name}': Each action must be a YAML mapping."
                )
            raw_type = action.get("type")
            if not isinstance(raw_type, str) or not raw_type.strip():
                raise ValueError(
                    f"Plugin '{plugin_name}': Every action must define a non-empty 'type'."
                )
            action_type = raw_type.strip()
            if action_type == "include":
                ref_name = action.get("name")
                if not isinstance(ref_name, str) or ref_name not in shared_actions:
                    raise ValueError(
                        f"Plugin '{plugin_name}': Shared action '{ref_name}' not found."
                    )
                included = shared_actions[ref_name]
                if not isinstance(included, list) or not included:
                    raise ValueError(
                        f"Plugin '{plugin_name}': Shared action '{ref_name}' must be a non-empty list."
                    )
                for sub_action in included:
                    if (
                        not isinstance(sub_action, dict)
                        or not isinstance(sub_action.get("type"), str)
                        or not sub_action["type"].strip()
                    ):
                        raise ValueError(
                            f"Plugin '{plugin_name}': Invalid action inside shared action '{ref_name}'."
                        )
                    sub_type = sub_action["type"].strip()
                    if sub_type not in VALID_PLUGIN_ACTION_TYPES:
                        raise ValueError(
                            f"Plugin '{plugin_name}': Unknown action type '{sub_type}' in shared action '{ref_name}'."
                        )
                    resolved.append(sub_action)
            elif action_type not in VALID_PLUGIN_ACTION_TYPES:
                raise ValueError(
                    f"Plugin '{plugin_name}': Unknown action type '{action_type}'."
                )
            else:
                resolved.append(action)
        return resolved

    def _seed_user_plugins_readme_if_empty(self, directory: str) -> None:
        """Seeds LEIA-ME.txt in an empty existing user plugins directory."""
        user_path = Path(directory)
        if not user_path.exists():
            return
        if (user_path / USER_PLUGINS_README_FILENAME).exists():
            return
        has_plugins = bool(
            glob.glob(os.path.join(directory, "*.yaml"))
            or glob.glob(os.path.join(directory, "*.yml"))
            or glob.glob(os.path.join(directory, "*.json"))
        )
        if not has_plugins:
            try:
                ensure_user_plugins_readme(user_path)
            except OSError as e:
                logger.warning(f"Could not create user plugins readme: {e}")

    def customize_plugin(self, plugin_id: str) -> Path:
        """Copies a built-in plugin YAML to the user plugins directory for editing,
        or returns the existing user plugin path without overwriting user edits.
        """
        should_notify = False
        with self._lock:
            if plugin_id not in self.available_plugins:
                raise KeyError(f"Plugin '{plugin_id}' not found.")

            plugin_meta = self.available_plugins[plugin_id]

            # If a broken user override exists for this built-in plugin, open it for fixing
            override_error_file = plugin_meta.get("override_error_file")
            if override_error_file:
                broken_path = Path(override_error_file).resolve()
                if broken_path.exists():
                    return broken_path

            source_file = Path(plugin_meta["file_path"]).resolve()

            if plugin_meta.get("source") == "user":
                if not source_file.exists():
                    raise FileNotFoundError(
                        f"User plugin file not found: {source_file}"
                    )
                return source_file

            if not self.user_plugins_dir:
                raise ValueError("User plugins directory is not configured.")

            user_dir = Path(self.user_plugins_dir).resolve()
            if user_dir == Path(self.plugins_dir).resolve():
                raise ValueError(
                    "User plugins directory must be distinct from built-in plugins directory."
                )

            user_dir.mkdir(parents=True, exist_ok=True)
            filename = source_file.name
            if not filename or filename in {".", ".."}:
                raise ValueError(f"Invalid source plugin filename: {source_file}")

            target_path = (user_dir / filename).resolve()
            if target_path.parent != user_dir:
                raise ValueError(
                    f"Resolved target path escapes user plugins directory: {target_path}"
                )

            owned_by_other = any(
                other_id != plugin_id
                and Path(other_meta["file_path"]).resolve() == target_path
                for other_id, other_meta in self.available_plugins.items()
            )
            if target_path.exists() and owned_by_other:
                safe_id = (
                    re.sub(r"[^A-Za-z0-9_-]", "_", plugin_id).strip("_") or "plugin"
                )
                suffix = source_file.suffix or ".yaml"
                target_path = (user_dir / f"{safe_id}_custom{suffix}").resolve()
                if target_path.parent != user_dir:
                    raise ValueError(
                        f"Resolved target path escapes user plugins directory: {target_path}"
                    )

            if not target_path.exists():
                if not source_file.exists():
                    raise FileNotFoundError(
                        f"Source plugin file not found: {source_file}"
                    )
                shutil.copy2(source_file, target_path)
                logger.info(
                    f"Copied built-in plugin '{plugin_id}' to user plugins directory: {target_path}"
                )

            try:
                ensure_user_plugins_readme(user_dir)
            except OSError as e:
                logger.warning(f"Could not create user plugins readme: {e}")

            self.load_plugins()
            should_notify = True

        if should_notify:
            self._notify_listeners()
        return target_path

    def restore_default_plugin(self, plugin_id: str) -> bool:
        """Removes the user's custom override for a built-in plugin and reloads defaults."""
        removed = False
        with self._lock:
            if plugin_id not in self.available_plugins:
                raise KeyError(f"Plugin '{plugin_id}' not found.")
            if plugin_id not in self._builtin_plugin_ids:
                raise ValueError(
                    f"Plugin '{plugin_id}' has no built-in default to restore."
                )
            if not self.user_plugins_dir:
                raise ValueError("User plugins directory is not configured.")

            user_dir = Path(self.user_plugins_dir).resolve()
            plugin_meta = self.available_plugins[plugin_id]

            candidate_paths: list[Path] = []
            if plugin_meta.get("source") == "user" and plugin_meta.get("file_path"):
                candidate_paths.append(Path(plugin_meta["file_path"]).resolve())
            if plugin_meta.get("override_error_file"):
                candidate_paths.append(
                    Path(plugin_meta["override_error_file"]).resolve()
                )

            seen: set[Path] = set()
            for candidate in candidate_paths:
                if candidate in seen:
                    continue
                seen.add(candidate)
                if candidate.parent != user_dir:
                    raise ValueError(
                        f"Refusing to remove file outside user plugins directory: {candidate}"
                    )
                if candidate.exists():
                    candidate.unlink()
                    removed = True
                    logger.info(
                        f"Removed custom override for built-in plugin '{plugin_id}': {candidate}"
                    )

            if removed:
                self.load_plugins()

        if removed:
            self._notify_listeners()
        return removed

    def load_plugins(self) -> None:
        """Loads all YAML/JSON plugin files from built-in and user plugin directories."""
        with self._lock:
            self.intents.clear()
            self.available_plugins.clear()
            self._builtin_plugin_ids.clear()
            self._builtin_plugins_meta.clear()
            self.plugin_load_errors.clear()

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
                    self._seed_user_plugins_readme_if_empty(self.user_plugins_dir)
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
            inferred_id = Path(file_path).stem
            raw_text = ""
            try:
                with open(file_path, encoding="utf-8") as f:
                    raw_text = f.read()

                plugin_data = yaml.safe_load(raw_text)
                if not isinstance(plugin_data, dict) or "commands" not in plugin_data:
                    raise ValueError("Arquivo vazio ou sem seção 'commands'.")

                raw_id = plugin_data.get("id")
                if raw_id is not None and not isinstance(raw_id, str | int):
                    raise ValueError("Campo 'id' deve ser texto.")
                plugin_id = str(raw_id or inferred_id).strip()
                if not plugin_id:
                    raise ValueError("Campo 'id' não pode ser vazio.")
                inferred_id = plugin_id

                plugin_name = str(plugin_data.get("name") or plugin_id)
                plugin_desc = str(plugin_data.get("description") or "")
                plugin_category = str(plugin_data.get("category") or "Geral")
                plugin_version = str(plugin_data.get("version", "1.0.0"))

                raw_shared_actions = plugin_data.get("shared_actions")
                if raw_shared_actions is None:
                    raw_shared_actions = {}
                elif not isinstance(raw_shared_actions, dict):
                    raise ValueError(
                        "Seção 'shared_actions' deve ser um mapeamento YAML."
                    )

                raw_commands = plugin_data.get("commands")
                if not isinstance(raw_commands, list) or not raw_commands:
                    raise ValueError(
                        "Seção 'commands' deve ser uma lista com ao menos um comando."
                    )

                shared_actions = self._expand_vars(raw_shared_actions)
                commands = self._expand_vars(raw_commands)

                plugin_missing_env: set[str] = set()
                prepared_commands: list[
                    tuple[dict[str, Any], list[dict[str, Any]], list[str]]
                ] = []
                for idx, cmd in enumerate(commands):
                    if not isinstance(cmd, dict):
                        raise ValueError(
                            f"Comando #{idx + 1} deve ser um mapeamento YAML."
                        )
                    intent = cmd.get("intent")
                    if not isinstance(intent, str) or not intent.strip():
                        raise ValueError(
                            f"Comando #{idx + 1} deve definir um 'intent' não vazio."
                        )
                    phrases = cmd.get("phrases", [])
                    if phrases is None:
                        phrases = []
                    if not isinstance(phrases, list) or not all(
                        isinstance(p, str) for p in phrases
                    ):
                        raise ValueError(
                            f"Campo 'phrases' do comando '{intent}' deve ser uma lista de textos."
                        )
                    if "risk_level" in cmd:
                        raw_risk = cmd["risk_level"]
                        if not isinstance(raw_risk, str):
                            raise ValueError(
                                f"Campo 'risk_level' do comando '{intent}' deve ser texto."
                            )
                        norm_risk = raw_risk.strip().lower()
                        if norm_risk not in VALID_PLUGIN_RISK_LEVELS:
                            raise ValueError(
                                f"Campo 'risk_level' inválido no comando '{intent}': '{raw_risk}'."
                            )
                    else:
                        norm_risk = "safe"
                    cmd["risk_level"] = norm_risk

                    raw_actions = cmd.get("actions")
                    if not isinstance(raw_actions, list) or not raw_actions:
                        raise ValueError(
                            f"Comando '{intent}' deve definir uma lista não vazia em 'actions'."
                        )

                    resolved_actions = self._resolve_actions(
                        raw_actions, shared_actions, plugin_name
                    )
                    if not resolved_actions:
                        raise ValueError(
                            f"Comando '{intent}' não possui ações válidas após resolução."
                        )
                    unresolved = find_unresolved_env_vars(resolved_actions)
                    plugin_missing_env.update(unresolved)
                    prepared_commands.append((cmd, resolved_actions, unresolved))

                # Validation passed! Now compare content hash before applying user override.
                file_hash = _file_content_hash(Path(file_path))
                if (
                    source == "user"
                    and plugin_id in self._builtin_plugins_meta
                    and file_hash
                    == self._builtin_plugins_meta[plugin_id]["content_hash"]
                ):
                    logger.debug(
                        f"User plugin copy '{plugin_id}' ({file_path}) matches built-in hash; keeping built-in definition."
                    )
                    continue

                if source == "builtin":
                    self._builtin_plugin_ids.add(plugin_id)
                    self._builtin_plugins_meta[plugin_id] = {
                        "file_path": str(Path(file_path).resolve()),
                        "content_hash": file_hash,
                    }

                # Atomically drop stale intents only after the replacement plugin is 100% validated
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
                has_builtin = plugin_id in self._builtin_plugin_ids

                # Store metadata regardless of enabled status for UI management
                self.available_plugins[plugin_id] = {
                    "id": plugin_id,
                    "name": plugin_name,
                    "description": plugin_desc,
                    "category": plugin_category,
                    "version": plugin_version,
                    "file_path": file_path,
                    "source": source,
                    "is_customized": source == "user",
                    "has_builtin": has_builtin,
                    "can_restore_default": source == "user" and has_builtin,
                    "override_error": None,
                    "override_error_file": None,
                    "is_enabled": is_enabled,
                    "missing_env": sorted(plugin_missing_env),
                    "commands_count": len(prepared_commands),
                    "commands": [
                        {
                            "intent": cmd.get("intent", ""),
                            "description": cmd.get("description", ""),
                            "phrases": cmd.get("phrases") or [],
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
                    intent = str(cmd["intent"]).strip()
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
                        "phrases": cmd.get("phrases") or [],
                        "actions": resolved_actions,
                        "plugin_name": plugin_name,
                        "plugin_id": plugin_id,
                    }
                    registered_count += 1

                logger.info(
                    f"Loaded {source} plugin '{plugin_name}' ({plugin_id}) with {registered_count} intents."
                )

            except Exception as e:
                if raw_text and inferred_id == Path(file_path).stem:
                    id_match = _YAML_ID_FALLBACK_RE.search(raw_text)
                    if id_match:
                        inferred_id = id_match.group(1).strip()

                fallback_to_builtin = (
                    source == "user" and inferred_id in self._builtin_plugin_ids
                )
                resolved_path = str(Path(file_path).resolve())
                self.plugin_load_errors.append(
                    {
                        "file_path": resolved_path,
                        "file_name": Path(file_path).name,
                        "plugin_id": inferred_id,
                        "source": source,
                        "error": str(e),
                        "fallback_to_builtin": fallback_to_builtin,
                    }
                )
                if fallback_to_builtin and inferred_id in self.available_plugins:
                    self.available_plugins[inferred_id]["override_error"] = str(e)
                    self.available_plugins[inferred_id]["override_error_file"] = (
                        resolved_path
                    )
                    self.available_plugins[inferred_id]["can_restore_default"] = True
                    logger.warning(
                        f"User override '{file_path}' failed ({e}); keeping built-in plugin '{inferred_id}' as fallback."
                    )
                else:
                    logger.error(f"Failed to load plugin {file_path}: {e}")

    def get_intents(self) -> list[dict[str, Any]]:
        """Returns a list of all loaded active intent names, descriptions and phrases."""
        with self._lock:
            return [
                {
                    "intent": k,
                    "description": v["description"],
                    "phrases": v.get("phrases", []),
                    "risk_level": v["risk_level"],
                    "plugin_name": v.get("plugin_name", ""),
                    "plugin_id": v.get("plugin_id", ""),
                    "category": self.available_plugins.get(
                        v.get("plugin_id", ""), {}
                    ).get("category", "Geral"),
                }
                for k, v in self.intents.items()
            ]

    def get_actions_for_intent(self, intent_name: str) -> list[dict[str, Any]] | None:
        """Returns the list of actions for a specific active intent."""
        with self._lock:
            if intent_name in self.intents:
                return list(
                    cast(list[dict[str, Any]], self.intents[intent_name]["actions"])
                )
            return None


# Singleton instance
plugin_manager = PluginManager()
