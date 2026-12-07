import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.error import URLError

from core.infra.config import config
from core.infra.logger_config import logger
from core.infra.network import build_validated_https_opener, parse_content_length
from core.shared.errors import SecurityError
from core.shared.paths import get_app_root, get_app_version

MAX_METADATA_BYTES: int = 2 * 1024 * 1024  # 2 MB cap on GitHub release metadata JSON
MAX_CHECKSUM_BYTES: int = 256 * 1024  # 256 KB cap on SHA256SUMS.txt

ALLOWED_UPDATE_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)


def _safe_non_negative_int(value: object, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = int(str(value).strip())
        return parsed if parsed >= 0 else default
    except (ValueError, TypeError):
        return default


def is_allowed_update_url(url: str) -> bool:
    """Validates that an update URL uses HTTPS and points to an allowed GitHub host."""
    if not url or not isinstance(url, str):
        return False
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        return False
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port != 443:
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_UPDATE_HOSTS


def normalize_repo(repo: str) -> str:
    """Normalizes a GitHub repo string into 'owner/repo'.

    Supports both full URL ('https://github.com/owner/repo') and shorthand ('owner/repo').
    """
    clean = repo.strip()
    for prefix in ("https://github.com/", "http://github.com/", "git@github.com:"):
        if clean.startswith(prefix):
            clean = clean[len(prefix) :]
            break
    clean = clean.removesuffix(".git").strip("/")
    return clean


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parses a version string (e.g. 'v0.2.1', '1.0.0') into a numeric tuple."""
    clean = version_str.strip().lstrip("vV")
    match = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", clean)
    if not match:
        return (0, 0, 0)
    parts = [int(p) if p is not None else 0 for p in match.groups()]
    return tuple(parts)


@dataclass
class ReleaseInfo:
    version: str
    title: str
    body: str
    html_url: str
    download_url: str
    asset_name: str
    asset_size: int
    has_update: bool
    checksum_url: str = ""


class UpdateManager:
    """Handles GitHub release querying, asset downloading, and detached binary replacement."""

    def __init__(
        self,
        current_version: str | None = None,
        repo: str | None = None,
        temp_dir: Path | str | None = None,
    ) -> None:
        self.current_version = current_version or get_app_version()
        update_cfg = config.get("updates", {})
        raw_repo = repo or update_cfg.get("github_repo", "Leturnos/python-jarvis")
        self.repo = normalize_repo(raw_repo)

        if temp_dir is not None:
            self.temp_dir = Path(temp_dir)
        else:
            self.temp_dir = Path(tempfile.gettempdir()) / "JarvisUpdate"

        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def check_for_updates(self, timeout: float = 8.0) -> ReleaseInfo | None:
        """Queries GitHub Releases API for the latest release."""
        api_url = f"https://api.github.com/repos/{self.repo}/releases/latest"
        req = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": f"Jarvis-App-Updater/{self.current_version}",
                "Accept": "application/vnd.github.v3+json",
            },
        )
        opener = build_validated_https_opener(is_allowed_update_url)
        try:
            with opener.open(req, timeout=timeout) as response:
                raw_bytes = response.read(MAX_METADATA_BYTES + 1)
            if len(raw_bytes) > MAX_METADATA_BYTES:
                raise SecurityError(
                    "Metadados de atualização excederam o limite de segurança (2 MB)."
                )
            payload = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(payload, dict):
                return None

            tag_name = str(payload.get("tag_name") or "")
            title = str(payload.get("name") or tag_name)
            body = str(payload.get("body") or "")
            html_url = str(payload.get("html_url") or "")
            raw_assets = payload.get("assets")
            assets = raw_assets if isinstance(raw_assets, list) else []

            # Locate Windows zip asset (preferring names containing 'windows') and SHA256SUMS.txt
            download_url = ""
            asset_name = ""
            asset_size = 0
            checksum_url = ""

            zip_candidates: list[tuple[bool, str, str, int]] = []
            for asset in assets:
                if not isinstance(asset, dict):
                    continue
                name = str(asset.get("name") or "")
                url = str(asset.get("browser_download_url") or "")
                if name == "SHA256SUMS.txt":
                    checksum_url = url
                    continue
                if name.lower().endswith(".zip"):
                    is_windows = "windows" in name.lower()
                    zip_candidates.append(
                        (
                            is_windows,
                            name,
                            url,
                            _safe_non_negative_int(asset.get("size")),
                        )
                    )

            if zip_candidates:
                windows_first = [c for c in zip_candidates if c[0]]
                chosen = windows_first[0] if windows_first else zip_candidates[0]
                _, asset_name, download_url, asset_size = chosen

            latest_parsed = parse_version(tag_name)
            current_parsed = parse_version(self.current_version)
            has_update = latest_parsed > current_parsed

            return ReleaseInfo(
                version=tag_name,
                title=title,
                body=body,
                html_url=html_url,
                download_url=download_url,
                asset_name=asset_name,
                asset_size=asset_size,
                has_update=has_update,
                checksum_url=checksum_url,
            )
        except (URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
            logger.warning(f"Failed to check for updates from {api_url}: {e}")
            return None

    def fetch_expected_sha256(
        self,
        checksum_url: str,
        asset_name: str,
        timeout: float = 10.0,
    ) -> str:
        """Downloads SHA256SUMS.txt from an allowed host and extracts the digest for asset_name."""
        if not is_allowed_update_url(checksum_url):
            raise SecurityError(
                "URL de checksum não confiável. Falha na verificação de integridade da atualização."
            )
        req = urllib.request.Request(
            checksum_url,
            headers={"User-Agent": f"Jarvis-App-Updater/{self.current_version}"},
        )
        opener = build_validated_https_opener(is_allowed_update_url)
        with opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if final_url and not is_allowed_update_url(final_url):
                raise SecurityError(
                    "Redirecionamento não confiável ao baixar checksum. Download descartado."
                )
            raw_bytes = resp.read(MAX_CHECKSUM_BYTES + 1)
            if len(raw_bytes) > MAX_CHECKSUM_BYTES:
                raise SecurityError(
                    "Arquivo de checksum excedeu o limite de segurança (256 KB)."
                )
            content = raw_bytes.decode("utf-8", errors="replace")

        target_name = Path(asset_name).name
        for line in content.splitlines():
            match = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
            if not match:
                continue
            digest, filename = match.group(1).lower(), match.group(2).strip()
            if filename == asset_name or Path(filename).name == target_name:
                return digest

        raise SecurityError(f"Checksum ausente para {asset_name}")

    def download_asset(
        self,
        url: str,
        dest_path: Path | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        chunk_size: int = 65536,
        timeout: float = 30.0,
    ) -> Path:
        """Downloads release asset file safely with host validation, progress reporting and atomic replace."""
        if not is_allowed_update_url(url):
            raise SecurityError(
                "URL de atualização não confiável. Download descartado."
            )

        target = dest_path or (self.temp_dir / "update_package.zip")
        temp_target = target.with_suffix(".tmp")
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"Jarvis-App-Updater/{self.current_version}"},
        )
        opener = build_validated_https_opener(is_allowed_update_url)

        try:
            with opener.open(req, timeout=timeout) as resp:
                final_url = resp.geturl()
                if final_url and not is_allowed_update_url(final_url):
                    raise SecurityError(
                        "Redirecionamento para host não confiável detectado. Download descartado."
                    )
                with open(temp_target, "wb") as out_file:
                    total_size = parse_content_length(resp.headers)
                    downloaded = 0
                    while True:
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        out_file.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback:
                            progress_callback(downloaded, total_size)
        except Exception:
            temp_target.unlink(missing_ok=True)
            raise

        if temp_target.exists():
            os.replace(temp_target, target)

        return target

    def download_and_verify(
        self,
        release: ReleaseInfo,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> Path:
        """Downloads a release archive and verifies its SHA-256 digest against SHA256SUMS.txt."""
        if not release.checksum_url:
            raise SecurityError(
                "Falha na verificação de integridade da atualização: arquivo SHA256SUMS.txt ausente."
            )
        if not is_allowed_update_url(release.download_url) or not is_allowed_update_url(
            release.checksum_url
        ):
            raise SecurityError(
                "Falha na verificação de integridade da atualização: host não confiável."
            )

        expected_digest = self.fetch_expected_sha256(
            release.checksum_url, release.asset_name
        )
        zip_path = self.download_asset(
            release.download_url, progress_callback=progress_callback
        )

        hasher = hashlib.sha256()
        with open(zip_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                hasher.update(chunk)
        actual_digest = hasher.hexdigest().lower()

        if not hmac.compare_digest(actual_digest, expected_digest):
            zip_path.unlink(missing_ok=True)
            raise SecurityError(
                "Falha na verificação de integridade da atualização. Download descartado."
            )

        return zip_path

    def extract_archive(self, zip_path: Path, extract_dir: Path | None = None) -> Path:
        """Extracts ZIP release package safely and returns the directory containing updated files."""
        target_dir = extract_dir or (self.temp_dir / "extracted")

        with zipfile.ZipFile(zip_path, "r") as zf:
            resolved_target = target_dir.resolve()
            for member in zf.infolist():
                member_path = (target_dir / member.filename).resolve()
                if not member_path.is_relative_to(resolved_target):
                    raise SecurityError(f"Zip traversal detected: {member.filename}")
            if target_dir.exists():
                shutil.rmtree(target_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
            zf.extractall(target_dir)

        # If zip packaged an inner 'Jarvis' root folder, point directly inside it
        nested_jarvis = target_dir / "Jarvis"
        if nested_jarvis.is_dir() and (nested_jarvis / "Jarvis.exe").exists():
            return nested_jarvis

        return target_dir

    def generate_batch_script(
        self,
        pid: int,
        source_dir: Path,
        dest_dir: Path,
        exe_path: Path,
    ) -> Path:
        """Generates an external batch script to wait for Jarvis exit, sync files, and restart.

        Paths are read at runtime from JARVIS_UPD_* environment variables so accented
        pt-BR names, ampersands, and parentheses never break cmd.exe parsing.
        """
        _ = (source_dir, dest_dir, exe_path)
        script_path = self.temp_dir / "updater.bat"

        # Windows batch file to sync binaries while avoiding open file locks.
        # Avoids tasklist/taskkill because WMI/RPC queries can hang indefinitely on Windows.
        # Instead, uses a short handle release pause and robocopy's native retry mechanism.
        script_content = f"""@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "LOG_FILE=!JARVIS_UPD_LOG!"
if not defined LOG_FILE set "LOG_FILE=%~dp0updater.log"

echo [%date% %time%] [Jarvis Updater] Iniciando processo de atualizacao... > "!LOG_FILE!" 2>&1
echo [%date% %time%] PID alvo: {pid} >> "!LOG_FILE!" 2>&1
if not defined JARVIS_UPD_SRC (
    echo [%date% %time%] Variavel JARVIS_UPD_SRC nao definida. Abortando. >> "!LOG_FILE!" 2>&1
    exit /b 1
)
if not defined JARVIS_UPD_DST (
    echo [%date% %time%] Variavel JARVIS_UPD_DST nao definida. Abortando. >> "!LOG_FILE!" 2>&1
    exit /b 1
)
echo [%date% %time%] Origem: !JARVIS_UPD_SRC! >> "!LOG_FILE!" 2>&1
echo [%date% %time%] Destino: !JARVIS_UPD_DST! >> "!LOG_FILE!" 2>&1
echo [%date% %time%] Executavel: !JARVIS_UPD_EXE! >> "!LOG_FILE!" 2>&1

echo [%date% %time%] Aguardando encerramento do processo e liberacao de handles... >> "!LOG_FILE!" 2>&1
ping 127.0.0.1 -n 3 >nul 2>&1

echo [%date% %time%] Copiando novos arquivos para !JARVIS_UPD_DST!... >> "!LOG_FILE!" 2>&1
robocopy "!JARVIS_UPD_SRC!" "!JARVIS_UPD_DST!" /E /XD "!JARVIS_UPD_SRC!\\data" "!JARVIS_UPD_DST!\\data" "!JARVIS_UPD_SRC!\\logs" "!JARVIS_UPD_DST!\\logs" .git /XF .env config.yaml portable.flag /R:5 /W:1 /NFL /NDL /NJS /NJH /nc /ns /np >> "!LOG_FILE!" 2>&1
set "RC=!ERRORLEVEL!"
echo [%date% %time%] Codigo de retorno do robocopy: !RC! >> "!LOG_FILE!" 2>&1

if exist "!JARVIS_UPD_SRC!\\data\\media" (
    echo [%date% %time%] Sincronizando catalogo de midia em !JARVIS_UPD_DST!\\data\\media... >> "!LOG_FILE!" 2>&1
    robocopy "!JARVIS_UPD_SRC!\\data\\media" "!JARVIS_UPD_DST!\\data\\media" /E /R:5 /W:1 /NFL /NDL /NJH /NJS /nc /ns /np >> "!LOG_FILE!" 2>&1
)

if !RC! LEQ 7 (
    echo [%date% %time%] Atualizacao concluida com sucesso! >> "!LOG_FILE!" 2>&1
    if exist "!JARVIS_UPD_SRC!" (
        rd /s /q "!JARVIS_UPD_SRC!" >nul 2>&1
    )
    if exist "%~dp0extracted" (
        rd /s /q "%~dp0extracted" >nul 2>&1
    )
    if exist "%~dp0update_package.zip" (
        del /f /q "%~dp0update_package.zip" >nul 2>&1
    )
    echo [%date% %time%] Reiniciando Jarvis em !JARVIS_UPD_EXE!... >> "!LOG_FILE!" 2>&1
    cd /d "!JARVIS_UPD_DST!"
    if exist "!JARVIS_UPD_EXE!" (
        start "" /D "!JARVIS_UPD_DST!" "!JARVIS_UPD_EXE!"
    ) else (
        echo [%date% %time%] Executavel !JARVIS_UPD_EXE! nao encontrado para iniciar. >> "!LOG_FILE!" 2>&1
    )
) else (
    echo [%date% %time%] Falha critica ao copiar arquivos pelo robocopy: erro !RC! >> "!LOG_FILE!" 2>&1
    echo [%date% %time%] Inicializacao abortada para proteger a instalacao. >> "!LOG_FILE!" 2>&1
)

exit /b 0
"""
        script_path.write_text(script_content, encoding="utf-8")
        return script_path

    def apply_update_and_restart(
        self,
        source_dir: Path,
        dest_dir: Path | None = None,
        exe_path: Path | None = None,
        exit_callback: Callable[[], None] | None = None,
    ) -> None:
        """Launches the external updater script and terminates the application."""
        target_dest = dest_dir or get_app_root()
        if exe_path:
            target_exe = exe_path
        elif getattr(sys, "frozen", False):
            target_exe = target_dest / Path(sys.executable).name
        else:
            target_exe = target_dest / "Jarvis.exe"

        current_pid = os.getpid()

        script_path = self.generate_batch_script(
            pid=current_pid,
            source_dir=source_dir,
            dest_dir=target_dest,
            exe_path=target_exe,
        )

        env = os.environ.copy()
        env["JARVIS_UPD_SRC"] = str(source_dir).rstrip("\\/")
        env["JARVIS_UPD_DST"] = str(target_dest).rstrip("\\/")
        env["JARVIS_UPD_EXE"] = str(target_exe).rstrip("\\/")
        env["JARVIS_UPD_LOG"] = str(self.temp_dir / "updater.log")

        creation_flags = 0
        if sys.platform == "win32":
            creation_flags = (
                subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            )

        comspec = os.environ.get("COMSPEC", "cmd.exe")
        subprocess.Popen(
            [comspec, "/c", script_path.name],
            cwd=str(self.temp_dir),
            creationflags=creation_flags,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )

        if exit_callback is not None:
            exit_callback()
        else:
            os._exit(0)
