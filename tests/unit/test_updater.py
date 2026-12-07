import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import pytest

from core.infra.network import build_validated_https_opener
from core.infra.updater import (
    MAX_CHECKSUM_BYTES,
    MAX_METADATA_BYTES,
    ReleaseInfo,
    UpdateManager,
    is_allowed_update_url,
    normalize_repo,
    parse_version,
)
from core.shared.errors import SecurityError


def test_normalize_repo():
    assert (
        normalize_repo("https://github.com/Leturnos/python-jarvis")
        == "Leturnos/python-jarvis"
    )
    assert (
        normalize_repo("https://github.com/Leturnos/python-jarvis.git")
        == "Leturnos/python-jarvis"
    )
    assert (
        normalize_repo("http://github.com/Leturnos/python-jarvis/")
        == "Leturnos/python-jarvis"
    )
    assert normalize_repo("Leturnos/python-jarvis") == "Leturnos/python-jarvis"
    assert normalize_repo("  Leturnos/python-jarvis  ") == "Leturnos/python-jarvis"


def test_parse_version():
    assert parse_version("0.2.1") == (0, 2, 1)
    assert parse_version("v0.2.1") == (0, 2, 1)
    assert parse_version("v1.0.0") == (1, 0, 0)
    assert parse_version("v0.10.2") == (0, 10, 2)
    assert parse_version("v0.2.1") < parse_version("v0.3.0")
    assert parse_version("v0.3.0") > parse_version("0.2.9")
    assert parse_version("invalid") == (0, 0, 0)


def _opener_returning(*responses):
    mock_opener = MagicMock()
    if len(responses) == 1:
        mock_opener.open.return_value = responses[0]
    else:
        mock_opener.open.side_effect = list(responses)
    return mock_opener


def test_check_for_updates_found():
    updater = UpdateManager(current_version="0.2.1", repo="Leturnos/python-jarvis")

    mock_response = MagicMock()
    mock_payload = {
        "tag_name": "v0.3.0",
        "name": "Jarvis 0.3.0 Release",
        "body": "Novas funcionalidades e correções.",
        "html_url": "https://github.com/Leturnos/python-jarvis/releases/tag/v0.3.0",
        "assets": [
            {
                "name": "Jarvis-v0.3.0-windows-x64.zip",
                "browser_download_url": "https://github.com/Leturnos/python-jarvis/releases/download/v0.3.0/Jarvis-v0.3.0-windows-x64.zip",
                "size": 52428800,
            }
        ],
    }
    mock_response.read.return_value = json.dumps(mock_payload).encode("utf-8")
    mock_response.__enter__.return_value = mock_response

    with patch(
        "core.infra.updater.build_validated_https_opener",
        return_value=_opener_returning(mock_response),
    ):
        info = updater.check_for_updates()

    assert info is not None
    assert info.version == "v0.3.0"
    assert info.title == "Jarvis 0.3.0 Release"
    assert info.body == "Novas funcionalidades e correções."
    assert info.has_update is True
    assert (
        info.download_url
        == "https://github.com/Leturnos/python-jarvis/releases/download/v0.3.0/Jarvis-v0.3.0-windows-x64.zip"
    )
    assert info.asset_size == 52428800


def test_check_for_updates_no_newer_version():
    updater = UpdateManager(current_version="v0.3.0", repo="Leturnos/python-jarvis")

    mock_response = MagicMock()
    mock_payload = {
        "tag_name": "v0.3.0",
        "name": "Jarvis 0.3.0 Release",
        "body": "No updates",
        "html_url": "https://github.com/Leturnos/python-jarvis/releases/tag/v0.3.0",
        "assets": [
            {
                "name": "Jarvis-v0.3.0-windows-x64.zip",
                "browser_download_url": "https://example.com/asset.zip",
                "size": 1000,
            }
        ],
    }
    mock_response.read.return_value = json.dumps(mock_payload).encode("utf-8")
    mock_response.__enter__.return_value = mock_response

    with patch(
        "core.infra.updater.build_validated_https_opener",
        return_value=_opener_returning(mock_response),
    ):
        info = updater.check_for_updates()

    assert info is not None
    assert info.version == "v0.3.0"
    assert info.has_update is False


def test_check_for_updates_network_failure():
    updater = UpdateManager(current_version="0.2.1", repo="Leturnos/python-jarvis")
    mock_opener = MagicMock()
    mock_opener.open.side_effect = URLError("Connection refused")

    with patch(
        "core.infra.updater.build_validated_https_opener",
        return_value=mock_opener,
    ):
        info = updater.check_for_updates()

    assert info is None


def test_download_update(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)

    fake_data = b"ZIP_ARCHIVE_MOCK_DATA" * 100
    mock_response = MagicMock()
    mock_response.headers = {"Content-Length": str(len(fake_data))}
    mock_response.geturl.return_value = "https://objects.githubusercontent.com/mock.zip"
    # Simulate chunks
    mock_response.read.side_effect = [fake_data[:100], fake_data[100:], b""]
    mock_response.__enter__.return_value = mock_response

    progress_records = []

    def on_progress(downloaded: int, total: int):
        progress_records.append((downloaded, total))

    with patch(
        "core.infra.updater.build_validated_https_opener",
        return_value=_opener_returning(mock_response),
    ):
        dest_zip = updater.download_asset(
            "https://github.com/Leturnos/python-jarvis/releases/download/v0.3.0/mock.zip",
            progress_callback=on_progress,
        )

    assert dest_zip.exists()
    assert dest_zip.read_bytes() == fake_data
    assert len(progress_records) > 0
    assert progress_records[-1] == (len(fake_data), len(fake_data))


def test_extract_and_prepare_update(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)

    # Create dummy zip with nested Jarvis directory
    zip_path = tmp_path / "test.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Jarvis/Jarvis.exe", "fake exe binary")
        zf.writestr("Jarvis/resources/icon.ico", "fake icon")

    extracted_dir = updater.extract_archive(zip_path)
    assert extracted_dir.exists()
    assert (extracted_dir / "Jarvis.exe").exists()
    assert (extracted_dir / "resources" / "icon.ico").exists()


def test_extract_archive_blocks_zip_slip(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    zip_path = tmp_path / "malicious.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("../../malicious.exe", "evil content")

    with pytest.raises(SecurityError, match="Zip traversal detected"):
        updater.extract_archive(zip_path)


def test_generate_updater_script(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    source_dir = tmp_path / "source"
    dest_dir = tmp_path / "app"
    exe_path = dest_dir / "Jarvis.exe"

    source_dir.mkdir()
    dest_dir.mkdir()
    exe_path.touch()

    bat_path = updater.generate_batch_script(
        pid=1234,
        source_dir=source_dir,
        dest_dir=dest_dir,
        exe_path=exe_path,
    )

    assert bat_path.exists()
    content = bat_path.read_text(encoding="utf-8")
    assert "chcp 65001 >nul" in content
    assert "PID alvo: 1234" in content
    assert "robocopy" in content
    assert str(source_dir) not in content
    assert str(dest_dir) not in content
    assert str(exe_path) not in content
    assert (
        '/XD "!JARVIS_UPD_SRC!\\data" "!JARVIS_UPD_DST!\\data" "!JARVIS_UPD_SRC!\\logs" "!JARVIS_UPD_DST!\\logs" .git'
        in content
    )
    assert 'rd /s /q "!JARVIS_UPD_SRC!"' in content


def test_generate_updater_script_hardening(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    source_dir = tmp_path / "source"
    dest_dir = tmp_path / "app"
    exe_path = dest_dir / "Jarvis.exe"

    source_dir.mkdir()
    dest_dir.mkdir()
    exe_path.touch()

    bat_path = updater.generate_batch_script(
        pid=5678,
        source_dir=source_dir,
        dest_dir=dest_dir,
        exe_path=exe_path,
    )

    content = bat_path.read_text(encoding="utf-8")
    assert "PID alvo: 5678" in content
    assert "/R:5 /W:1" in content
    assert "LOG_FILE=" in content
    assert 'start "" /D' in content
    assert "tasklist" not in content  # Avoids WMI/RPC hanging on Windows


def test_apply_update_and_restart_with_custom_exit_callback(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    source_dir = tmp_path / "extracted_dir"
    source_dir.mkdir()
    mock_exit = MagicMock()

    with patch("subprocess.Popen") as mock_popen:
        updater.apply_update_and_restart(
            source_dir=source_dir,
            dest_dir=tmp_path / "app",
            exe_path=tmp_path / "app" / "Jarvis.exe",
            exit_callback=mock_exit,
        )

        mock_popen.assert_called_once()
        cmd_args = mock_popen.call_args[0][0]
        assert "cmd" in cmd_args[0].lower()
        assert "/c" in cmd_args[1]
        assert "updater.bat" in cmd_args[2]
        kwargs = mock_popen.call_args[1]
        assert kwargs.get("creationflags") & 0x08000000  # CREATE_NO_WINDOW
        assert kwargs.get("stdin") is not None  # DEVNULL
        mock_exit.assert_called_once()


def test_apply_update_and_restart_defaults_to_os_exit(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    source_dir = tmp_path / "extracted_dir"
    source_dir.mkdir()

    with patch("subprocess.Popen") as mock_popen, patch("os._exit") as mock_exit:
        updater.apply_update_and_restart(
            source_dir=source_dir,
            dest_dir=tmp_path / "app",
            exe_path=tmp_path / "app" / "Jarvis.exe",
        )

        mock_popen.assert_called_once()
        mock_exit.assert_called_once_with(0)


def test_is_allowed_update_url():
    assert is_allowed_update_url(
        "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis-windows-x64.zip"
    )
    assert is_allowed_update_url("https://objects.githubusercontent.com/x")
    assert is_allowed_update_url("https://release-assets.githubusercontent.com/x")
    assert not is_allowed_update_url("http://github.com/x")
    assert not is_allowed_update_url("https://github.com.evil.io/x")


def test_check_for_updates_extracts_checksum_url_and_prefers_windows_zip():
    updater = UpdateManager(current_version="0.9.0", repo="Leturnos/python-jarvis")
    mock_response = MagicMock()
    mock_payload = {
        "tag_name": "v1.0.0",
        "name": "Jarvis 1.0.0",
        "body": "Release",
        "html_url": "https://github.com/Leturnos/python-jarvis/releases/tag/v1.0.0",
        "assets": [
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/SHA256SUMS.txt",
                "size": 128,
            },
            {
                "name": "source-extra.zip",
                "browser_download_url": "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/source-extra.zip",
                "size": 1024,
            },
            {
                "name": "Jarvis-windows-x64.zip",
                "browser_download_url": "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis-windows-x64.zip",
                "size": 5000,
            },
        ],
    }
    mock_response.read.return_value = json.dumps(mock_payload).encode("utf-8")
    mock_response.__enter__.return_value = mock_response

    with patch(
        "core.infra.updater.build_validated_https_opener",
        return_value=_opener_returning(mock_response),
    ):
        info = updater.check_for_updates()

    assert info is not None
    assert info.asset_name == "Jarvis-windows-x64.zip"
    assert (
        info.checksum_url
        == "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/SHA256SUMS.txt"
    )


def test_download_rejects_redirect_to_untrusted_host(tmp_path):
    resp = MagicMock()
    resp.geturl.return_value = "https://evil.example/payload.zip"
    resp.__enter__.return_value = resp
    with (
        patch(
            "core.infra.updater.build_validated_https_opener",
            return_value=_opener_returning(resp),
        ),
        pytest.raises(SecurityError),
    ):
        UpdateManager(current_version="1.0.0", temp_dir=tmp_path).download_asset(
            "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/a.zip"
        )


def test_fetch_expected_sha256_parses_sha256sum_format(tmp_path):
    digest = "a" * 64
    resp = MagicMock()
    resp.geturl.return_value = "https://objects.githubusercontent.com/SHA256SUMS.txt"
    resp.read.return_value = f"{digest}  Jarvis-windows-x64.zip\n".encode()
    resp.__enter__.return_value = resp

    updater = UpdateManager(current_version="1.0.0", temp_dir=tmp_path)
    with patch(
        "core.infra.updater.build_validated_https_opener",
        return_value=_opener_returning(resp),
    ):
        assert (
            updater.fetch_expected_sha256(
                "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/SHA256SUMS.txt",
                "Jarvis-windows-x64.zip",
            )
            == digest
        )


def test_download_and_verify_requires_checksum_asset(tmp_path):
    updater = UpdateManager(current_version="1.0.0", temp_dir=tmp_path)
    release = ReleaseInfo(
        version="v1.0.0",
        title="v1.0.0",
        body="",
        html_url="",
        download_url="https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis-windows-x64.zip",
        asset_name="Jarvis-windows-x64.zip",
        asset_size=10,
        has_update=True,
        checksum_url="",
    )
    with pytest.raises(SecurityError):
        updater.download_and_verify(release)


def test_download_and_verify_rejects_checksum_mismatch(tmp_path):
    updater = UpdateManager(current_version="1.0.0", temp_dir=tmp_path)
    payload = b"corrupted-zip-bytes"

    checksum_resp = MagicMock()
    checksum_resp.geturl.return_value = (
        "https://objects.githubusercontent.com/SHA256SUMS.txt"
    )
    checksum_resp.read.return_value = f"{'0' * 64}  Jarvis-windows-x64.zip\n".encode()
    checksum_resp.__enter__.return_value = checksum_resp

    asset_resp = MagicMock()
    asset_resp.geturl.return_value = (
        "https://release-assets.githubusercontent.com/Jarvis-windows-x64.zip"
    )
    asset_resp.headers = {"Content-Length": str(len(payload))}
    asset_resp.read.side_effect = [payload, b""]
    asset_resp.__enter__.return_value = asset_resp

    release = ReleaseInfo(
        version="v1.0.0",
        title="v1.0.0",
        body="",
        html_url="",
        download_url="https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis-windows-x64.zip",
        asset_name="Jarvis-windows-x64.zip",
        asset_size=len(payload),
        has_update=True,
        checksum_url="https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/SHA256SUMS.txt",
    )

    with (
        patch(
            "core.infra.updater.build_validated_https_opener",
            side_effect=[
                _opener_returning(checksum_resp),
                _opener_returning(asset_resp),
            ],
        ),
        pytest.raises(SecurityError, match="integridade"),
    ):
        updater.download_and_verify(release)

    assert not (tmp_path / "update_package.zip").exists()


def test_download_and_verify_accepts_matching_checksum(tmp_path):
    updater = UpdateManager(current_version="1.0.0", temp_dir=tmp_path)
    payload = b"valid-zip-bytes"
    expected = hashlib.sha256(payload).hexdigest()

    checksum_resp = MagicMock()
    checksum_resp.geturl.return_value = (
        "https://objects.githubusercontent.com/SHA256SUMS.txt"
    )
    checksum_resp.read.return_value = f"{expected}  Jarvis-windows-x64.zip\n".encode()
    checksum_resp.__enter__.return_value = checksum_resp

    asset_resp = MagicMock()
    asset_resp.geturl.return_value = (
        "https://objects.githubusercontent.com/Jarvis-windows-x64.zip"
    )
    asset_resp.headers = {"Content-Length": str(len(payload))}
    asset_resp.read.side_effect = [payload, b""]
    asset_resp.__enter__.return_value = asset_resp

    release = ReleaseInfo(
        version="v1.0.0",
        title="v1.0.0",
        body="",
        html_url="",
        download_url="https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis-windows-x64.zip",
        asset_name="Jarvis-windows-x64.zip",
        asset_size=len(payload),
        has_update=True,
        checksum_url="https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/SHA256SUMS.txt",
    )

    with patch(
        "core.infra.updater.build_validated_https_opener",
        side_effect=[
            _opener_returning(checksum_resp),
            _opener_returning(asset_resp),
        ],
    ):
        zip_path = updater.download_and_verify(release)

    assert zip_path.exists()
    assert zip_path.read_bytes() == payload


def test_generate_batch_script_uses_utf8_and_env_vars_without_path_interpolation(
    tmp_path,
):
    mgr = UpdateManager(temp_dir=tmp_path)
    src = tmp_path / "extracted"
    dst = tmp_path / "João & Programação (x86)"
    script = mgr.generate_batch_script(1234, src, dst, dst / "Jarvis.exe")
    text = script.read_text(encoding="utf-8")
    assert "chcp 65001" in text.lower()
    assert "JARVIS_UPD_SRC" in text and "JARVIS_UPD_DST" in text
    assert "JARVIS_UPD_EXE" in text and "JARVIS_UPD_LOG" in text
    assert "Programação (x86)" not in text


def test_extract_archive_cleans_stale_files_from_previous_update(tmp_path):
    mgr = UpdateManager(temp_dir=tmp_path)
    stale = tmp_path / "extracted" / "old_dll.dll"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale", encoding="utf-8")
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Jarvis/Jarvis.exe", b"new")
    out = mgr.extract_archive(zpath)
    assert not stale.exists() and (out / "Jarvis.exe").exists()


def test_validated_redirect_handler_blocks_untrusted_hop_before_connecting():
    opener = build_validated_https_opener(is_allowed_update_url)
    assert not any(isinstance(h, urllib.request.HTTPHandler) for h in opener.handlers)
    handler = next(
        h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)
    )
    req = urllib.request.Request(
        "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis.zip"
    )
    with pytest.raises(SecurityError):
        handler.redirect_request(
            req, None, 302, "Found", {}, "http://127.0.0.1:8080/internal"
        )
    with pytest.raises(SecurityError):
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://user:pass@github.com/evil"
        )
    with pytest.raises(SecurityError):
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://github.com:8443/evil"
        )


def test_validated_https_opener_blocks_invalid_initial_urls_and_excess_redirects():
    opener = build_validated_https_opener(is_allowed_update_url, max_redirects=2)
    for bad_url in (
        "http://github.com/Leturnos/python-jarvis",
        "https://user:pass@github.com/Leturnos/python-jarvis",
        "https://github.com:8443/Leturnos/python-jarvis",
        "https://evil.example.com/payload.zip",
    ):
        with pytest.raises(SecurityError):
            opener.open(bad_url)

    handler = next(
        h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)
    )
    req = urllib.request.Request(
        "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/Jarvis.zip"
    )
    req.redirect_dict = {
        "https://objects.githubusercontent.com/hop1": 1,
        "https://objects.githubusercontent.com/hop2": 1,
    }
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(
            req,
            None,
            302,
            "Found",
            {},
            "https://objects.githubusercontent.com/hop3",
        )


def test_apply_update_and_restart_passes_env_vars(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    source_dir = tmp_path / "extracted_dir"
    source_dir.mkdir()
    dest_dir = tmp_path / "João & Programação (x86)"
    exe_path = dest_dir / "Jarvis.exe"

    with patch("subprocess.Popen") as mock_popen:
        updater.apply_update_and_restart(
            source_dir=source_dir,
            dest_dir=dest_dir,
            exe_path=exe_path,
            exit_callback=MagicMock(),
        )
        env = mock_popen.call_args.kwargs["env"]
        assert env["JARVIS_UPD_SRC"] == str(source_dir)
        assert env["JARVIS_UPD_DST"] == str(dest_dir)
        assert env["JARVIS_UPD_EXE"] == str(exe_path)
        assert env["JARVIS_UPD_LOG"] == str(tmp_path / "updater.log")


def test_check_for_updates_handles_null_fields_and_caps_metadata_size(tmp_path):
    updater = UpdateManager(current_version="0.2.1", temp_dir=tmp_path)
    mock_opener = MagicMock()
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.read.return_value = json.dumps(
        {
            "tag_name": None,
            "name": None,
            "body": None,
            "html_url": None,
            "assets": None,
        }
    ).encode("utf-8")
    mock_opener.open.return_value = mock_resp

    with patch(
        "core.infra.updater.build_validated_https_opener", return_value=mock_opener
    ):
        info = updater.check_for_updates()
    assert info is not None
    assert info.version == ""
    assert info.has_update is False

    # Oversized metadata (> 2 MB) raises SecurityError
    mock_resp.read.return_value = b"{" * (MAX_METADATA_BYTES + 1)
    with (
        patch(
            "core.infra.updater.build_validated_https_opener", return_value=mock_opener
        ),
        pytest.raises(SecurityError),
    ):
        updater.check_for_updates()


def test_fetch_expected_sha256_caps_checksum_size(tmp_path):
    updater = UpdateManager(current_version="1.0.0", temp_dir=tmp_path)
    mock_opener = MagicMock()
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.geturl.return_value = (
        "https://objects.githubusercontent.com/SHA256SUMS.txt"
    )
    mock_resp.read.return_value = b"a" * (MAX_CHECKSUM_BYTES + 1)
    mock_opener.open.return_value = mock_resp

    with (
        patch(
            "core.infra.updater.build_validated_https_opener", return_value=mock_opener
        ),
        pytest.raises(SecurityError),
    ):
        updater.fetch_expected_sha256(
            "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/SHA256SUMS.txt",
            "Jarvis-windows-x64.zip",
        )


def test_download_asset_handles_empty_content_length(tmp_path):
    updater = UpdateManager(current_version="1.0.0", temp_dir=tmp_path)
    mock_opener = MagicMock()
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.geturl.return_value = "https://objects.githubusercontent.com/a.zip"
    mock_resp.headers = {"Content-Length": ""}
    mock_resp.read.side_effect = [b"data", b""]
    mock_opener.open.return_value = mock_resp

    with patch(
        "core.infra.updater.build_validated_https_opener", return_value=mock_opener
    ):
        out = updater.download_asset(
            "https://github.com/Leturnos/python-jarvis/releases/download/v1.0.0/a.zip"
        )
    assert out.read_bytes() == b"data"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cmd.exe batch execution")
def test_updater_batch_executes_with_ptbr_ampersand_and_parentheses_paths(tmp_path):
    temp_dir = tmp_path / "Temp (x86) & João"
    mgr = UpdateManager(temp_dir=temp_dir)

    src = temp_dir / "extracted" / "Jarvis"
    src.mkdir(parents=True)
    (src / "versão.txt").write_text("nova-versão", encoding="utf-8")

    dst = tmp_path / "João & Programação (x86)"
    dst.mkdir(parents=True)
    log_path = temp_dir / "updater.log"

    script = mgr.generate_batch_script(999999, src, dst, dst / "Jarvis.exe")
    env = os.environ.copy()
    env["JARVIS_UPD_SRC"] = str(src)
    env["JARVIS_UPD_DST"] = str(dst)
    env["JARVIS_UPD_EXE"] = str(dst / "Jarvis.exe")
    env["JARVIS_UPD_LOG"] = str(log_path)

    res = subprocess.run(
        [os.environ.get("COMSPEC", "cmd.exe"), "/c", script.name],
        cwd=str(temp_dir),
        env=env,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert res.returncode == 0
    assert (dst / "versão.txt").read_text(encoding="utf-8") == "nova-versão"
    assert not src.exists()
    assert not (temp_dir / "extracted").exists()
    assert log_path.exists()
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    assert "Atualizacao concluida com sucesso" in log_text
