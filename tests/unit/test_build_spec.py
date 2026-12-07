import ast
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
SPEC_FILE = ROOT_DIR / "jarvis.spec"
BUILD_SCRIPT = ROOT_DIR / "scripts" / "build_exe.py"


def test_spec_file_exists_and_is_valid_ast():
    assert SPEC_FILE.exists(), f"jarvis.spec does not exist at {SPEC_FILE}"
    content = SPEC_FILE.read_text(encoding="utf-8")
    tree = ast.parse(content, filename="jarvis.spec")
    assert isinstance(tree, ast.Module)


def test_spec_file_configuration():
    assert SPEC_FILE.exists()
    content = SPEC_FILE.read_text(encoding="utf-8")

    # Verify essential strings and flags in spec
    assert "console=False" in content, "Spec must specify console=False"
    assert "upx=False" in content, (
        "Spec must disable UPX (upx=False) to avoid DLL corruption"
    )
    assert "name='Jarvis'" in content or 'name="Jarvis"' in content, (
        "Spec must name the output 'Jarvis'"
    )

    # Verify datas inclusions
    assert "models" in content, "Spec must include models in datas"
    assert "plugins" in content, "Spec must include plugins in datas"
    assert "resources" in content, "Spec must include resources in datas"
    assert "config.yaml" in content, "Spec must include config.yaml in datas"
    assert "collect_data_files" in content, "Spec must collect data files"
    assert "litellm" in content, "Spec must include litellm datas"

    # Verify essential hiddenimports
    essential_hidden_imports = [
        "litellm",
        "litellm.litellm_core_utils",
        "litellm.llms",
        "tiktoken",
        "tiktoken_ext",
        "tiktoken_ext.openai_public",
        "faster_whisper",
        "openwakeword",
        "plyer.platforms.win.notification",
        "win32timezone",
        "qdarktheme",
        "qfluentwidgets",
        "ctranslate2",
        "onnxruntime",
        "numpy",
        "PIL",
        "keyring.backends.Windows",
        "psutil",
        "pyautogui",
    ]
    for imp in essential_hidden_imports:
        assert imp in content, f"Spec missing required hiddenimport: {imp}"


def test_build_script_exists_and_is_valid_ast():
    assert BUILD_SCRIPT.exists(), (
        f"scripts/build_exe.py does not exist at {BUILD_SCRIPT}"
    )
    content = BUILD_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(content, filename="scripts/build_exe.py")
    assert isinstance(tree, ast.Module)

    # Verify required functions are defined in AST
    defined_funcs = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "verify_prerequisites" in defined_funcs
    assert "ensure_default_wakeword_model" in defined_funcs
    assert "copy_user_facing_assets" in defined_funcs
    assert "generate_icon_if_needed" in defined_funcs
    assert "build_bundle" in defined_funcs
    assert "main" in defined_funcs


def test_copy_user_facing_assets(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import copy_user_facing_assets

        fake_dist = tmp_path / "dist" / "Jarvis"
        fake_dist.mkdir(parents=True)

        copy_user_facing_assets(fake_dist)

        assert (fake_dist / "config.yaml").exists()
        assert (fake_dist / "models").exists()
        assert (fake_dist / "plugins").exists()
        assert (fake_dist / "resources").exists()
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_ensure_default_wakeword_model(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import ensure_default_wakeword_model

        fake_models_dir = tmp_path / "models"
        fake_models_dir.mkdir()

        # When directory is empty, it should auto-copy the default hey_jarvis model
        result = ensure_default_wakeword_model(fake_models_dir)
        assert result is not None
        assert result.exists()
        assert "hey_jarvis" in result.name.lower()
        assert result.stat().st_size > 0

        # When called again, it should return the existing model
        result_again = ensure_default_wakeword_model(fake_models_dir)
        assert result_again == result
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_verify_prerequisites_missing_models(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import verify_prerequisites

        fake_models_dir = tmp_path / "models"
        fake_models_dir.mkdir()
        fake_icon = tmp_path / "resources" / "icon.ico"
        fake_icon.parent.mkdir(parents=True)
        fake_icon.write_bytes(b"dummy")

        with (
            patch("scripts.build_exe.MODELS_DIR", fake_models_dir),
            patch("scripts.build_exe.ICON_FILE", fake_icon),
            patch("scripts.build_exe.ensure_default_wakeword_model", return_value=None),
        ):
            # No .onnx files and ensure_default_wakeword_model returns None
            assert verify_prerequisites() is False
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_verify_prerequisites_success(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import verify_prerequisites

        fake_models_dir = tmp_path / "models"
        fake_models_dir.mkdir()
        (fake_models_dir / "hey_jarvis.onnx").write_bytes(b"dummy model")
        fake_spec = tmp_path / "jarvis.spec"
        fake_spec.write_text("spec content", encoding="utf-8")

        with (
            patch("scripts.build_exe.MODELS_DIR", fake_models_dir),
            patch("scripts.build_exe.SPEC_FILE", fake_spec),
        ):
            assert verify_prerequisites() is True
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_generate_icon_if_needed(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import generate_icon_if_needed

        target_icon = tmp_path / "resources" / "test_icon.ico"
        assert not target_icon.exists()

        result_path = generate_icon_if_needed(target_icon)
        assert target_icon.exists()
        assert result_path == target_icon
        assert target_icon.stat().st_size > 0

        # Calling again should return existing icon
        cached_result = generate_icon_if_needed(target_icon)
        assert cached_result == target_icon
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_directory_size_and_formatting(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import format_bytes, get_directory_size

        sub_dir = tmp_path / "test_dir"
        sub_dir.mkdir()
        f1 = sub_dir / "file1.bin"
        f1.write_bytes(b"a" * 1024)
        f2 = sub_dir / "file2.bin"
        f2.write_bytes(b"b" * 2048)

        total = get_directory_size(sub_dir)
        assert total == 3072

        formatted = format_bytes(total)
        assert "3.00 KB" in formatted
        assert "MB" in format_bytes(1024 * 1024 * 5)
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_build_bundle_invokes_subprocess():
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import build_bundle

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            success = build_bundle()
            assert success is True
            assert mock_run.called
            args, kwargs = mock_run.call_args
            cmd = args[0]
            assert "--noconfirm" in cmd
            assert "--clean" in cmd
            assert "jarvis.spec" in " ".join(cmd)
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_main_execution_flow(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import main

        fake_exe = tmp_path / "dist" / "Jarvis" / "Jarvis.exe"
        fake_exe.parent.mkdir(parents=True)
        fake_exe.write_bytes(b"exe")
        fake_zip = tmp_path / "Jarvis.zip"
        fake_zip.write_bytes(b"zip-payload")

        with (
            patch("scripts.build_exe.verify_prerequisites", return_value=True),
            patch(
                "scripts.build_exe.generate_icon_if_needed",
                return_value=tmp_path / "icon.ico",
            ),
            patch("scripts.build_exe.build_bundle", return_value=True),
            patch("scripts.build_exe.EXE_FILE", fake_exe),
            patch("scripts.build_exe.DIST_DIR", fake_exe.parent),
            patch("scripts.build_exe.print_report") as mock_report,
            patch(
                "scripts.build_exe.create_release_zip",
                return_value=fake_zip,
            ) as mock_zip,
        ):
            ret = main()
            assert ret == 0
            mock_report.assert_called_once()
            mock_zip.assert_called_once()
            assert (tmp_path / "SHA256SUMS.txt").exists()
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_main_execution_flow_no_zip(tmp_path):
    sys.path.insert(0, str(ROOT_DIR))
    try:
        from scripts.build_exe import main

        fake_exe = tmp_path / "dist" / "Jarvis" / "Jarvis.exe"
        fake_exe.parent.mkdir(parents=True)
        fake_exe.write_bytes(b"exe")

        with (
            patch("scripts.build_exe.verify_prerequisites", return_value=True),
            patch(
                "scripts.build_exe.generate_icon_if_needed",
                return_value=tmp_path / "icon.ico",
            ),
            patch("scripts.build_exe.build_bundle", return_value=True),
            patch("scripts.build_exe.EXE_FILE", fake_exe),
            patch("scripts.build_exe.DIST_DIR", fake_exe.parent),
            patch("scripts.build_exe.print_report") as mock_report,
            patch("scripts.build_exe.create_release_zip") as mock_zip,
            patch("sys.argv", ["build_exe.py", "--no-zip"]),
        ):
            ret = main()
            assert ret == 0
            mock_report.assert_called_once()
            mock_zip.assert_not_called()
    finally:
        if str(ROOT_DIR) in sys.path:
            sys.path.remove(str(ROOT_DIR))


def test_create_release_zip_packages_cleanly(tmp_path):
    import zipfile

    from scripts.create_release_zip import create_release_zip

    fake_dist = tmp_path / "dist"
    fake_jarvis = fake_dist / "Jarvis"
    fake_jarvis.mkdir(parents=True)

    # Valid files (including nested package data inside _internal)
    (fake_jarvis / "Jarvis.exe").write_bytes(b"binary")
    (fake_jarvis / "config.yaml").write_text("model: test", encoding="utf-8")
    nested_pkg_data = fake_jarvis / "_internal" / "language_tags" / "data" / "json"
    nested_pkg_data.mkdir(parents=True)
    (nested_pkg_data / "index.json").write_text("{}", encoding="utf-8")

    # Excluded files and root runtime directories
    (fake_jarvis / ".env").write_text("KEY=SECRET", encoding="utf-8")
    (fake_jarvis / "test.log").write_text("log content", encoding="utf-8")
    (fake_jarvis / "test.pyc").write_bytes(b"bytecode")
    logs_dir = fake_jarvis / "logs"
    logs_dir.mkdir()
    (logs_dir / "app.log").write_text("nested log", encoding="utf-8")
    runtime_data_dir = fake_jarvis / "data"
    runtime_data_dir.mkdir()
    (runtime_data_dir / "history.db").write_bytes(b"sqlite")

    zip_file = create_release_zip(dist_dir=fake_dist)

    assert zip_file.exists()
    assert zip_file.name.startswith("Jarvis-")
    assert zip_file.name.endswith("-windows-x64.zip")

    with zipfile.ZipFile(zip_file, "r") as zf:
        namelist = zf.namelist()
        assert "Jarvis/Jarvis.exe" in namelist
        assert "Jarvis/config.yaml" in namelist
        assert "Jarvis/_internal/language_tags/data/json/index.json" in namelist
        assert not any(".env" in name for name in namelist)
        assert not any(".log" in name for name in namelist)
        assert not any(".pyc" in name for name in namelist)
        assert not any(name.startswith("Jarvis/logs/") for name in namelist)
        assert not any(name.startswith("Jarvis/data/") for name in namelist)


def test_create_release_zip_includes_media_catalog(tmp_path):
    import zipfile

    from scripts.create_release_zip import create_release_zip

    jd = tmp_path / "Jarvis"
    (jd / "data" / "media").mkdir(parents=True)
    (jd / "data" / "media" / "playlists.json").write_text("{}", encoding="utf-8")
    (jd / "data" / "history.db").write_text("x", encoding="utf-8")
    (jd / "Jarvis.exe").write_text("x", encoding="utf-8")

    names = zipfile.ZipFile(create_release_zip("v1.0.0", dist_dir=tmp_path)).namelist()
    assert "Jarvis/data/media/playlists.json" in names
    assert not any(n.endswith("history.db") for n in names)


def test_write_checksums_matches_hashlib(tmp_path):
    import hashlib

    from scripts.create_release_zip import write_checksums

    f = tmp_path / "Jarvis-windows-x64.zip"
    f.write_bytes(b"abc")
    checksum_file = write_checksums([f])
    assert checksum_file == tmp_path / "SHA256SUMS.txt"
    line = checksum_file.read_text("utf-8").strip()
    assert line == f"{hashlib.sha256(b'abc').hexdigest()}  Jarvis-windows-x64.zip"


def test_jarvis_spec_uses_allowlisted_resources_and_excludes_test_tools():
    spec_text = SPEC_FILE.read_text(encoding="utf-8")
    assert "('resources/*', 'resources')" not in spec_text
    assert "('resources/*.ico', 'resources')" in spec_text
    assert "('resources/*.png', 'resources')" in spec_text
    assert "('resources/*.qss', 'resources')" in spec_text
    assert "('plugins/*.yaml', 'plugins')" in spec_text

    tree = ast.parse(spec_text, filename="jarvis.spec")
    analysis_excludes: list[str] | None = None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Analysis"
        ):
            for kw in node.keywords:
                if kw.arg == "excludes":
                    analysis_excludes = ast.literal_eval(kw.value)
                    break

    assert analysis_excludes is not None
    expected_safe_excludes = {
        "pytest",
        "_pytest",
        "mypy",
        "tkinter",
        "botocore",
        "boto3",
        "ruff",
        "pre_commit",
        "PyInstaller",
        "setuptools",
    }
    assert expected_safe_excludes.issubset(set(analysis_excludes))
    assert "unittest" not in analysis_excludes
    assert "litellm.proxy" not in analysis_excludes

    assert "'litellm.providers'" not in spec_text
    assert "'pyqtdarktheme'" not in spec_text
    assert "litellm/proxy" in spec_text
    assert "except Exception:\n        pass" not in spec_text


def test_build_exe_copy_user_facing_assets_allowlists_resources_and_plugins(tmp_path):
    from scripts import build_exe

    fake_root = tmp_path / "repo"
    (fake_root / "resources").mkdir(parents=True)
    (fake_root / "plugins").mkdir(parents=True)
    (fake_root / "data" / "media").mkdir(parents=True)
    (fake_root / "models").mkdir(parents=True)
    (fake_root / "config.yaml").write_text("x: 1", encoding="utf-8")
    (fake_root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (fake_root / "models" / "hey_jarvis.onnx").write_bytes(b"onnx")
    (fake_root / "plugins" / "devtools.yaml").write_text(
        "id: devtools", encoding="utf-8"
    )
    (fake_root / "plugins" / "ignored.txt").write_text("nope", encoding="utf-8")
    (fake_root / "resources" / "icon.ico").write_bytes(b"ico")
    (fake_root / "resources" / "play.png").write_bytes(b"png")
    (fake_root / "resources" / "styles.qss").write_text("QWidget {}", encoding="utf-8")
    (fake_root / "resources" / "Jarvis.lnk").write_bytes(b"shortcut-leak")
    (fake_root / "resources" / "launcher.vbs").write_text("WScript", encoding="utf-8")
    (fake_root / "data" / "media" / "playlists.json").write_text("{}", encoding="utf-8")

    fake_dist = tmp_path / "dist" / "Jarvis"
    fake_dist.mkdir(parents=True)

    with (
        patch.object(build_exe, "ROOT_DIR", fake_root),
        patch.object(build_exe, "MODELS_DIR", fake_root / "models"),
    ):
        build_exe.copy_user_facing_assets(fake_dist)

    assert (fake_dist / "plugins" / "devtools.yaml").exists()
    assert not (fake_dist / "plugins" / "ignored.txt").exists()
    assert (fake_dist / "resources" / "icon.ico").exists()
    assert (fake_dist / "resources" / "play.png").exists()
    assert (fake_dist / "resources" / "styles.qss").exists()
    assert not (fake_dist / "resources" / "Jarvis.lnk").exists()
    assert not (fake_dist / "resources" / "launcher.vbs").exists()


def test_generate_icon_fallback_writes_valid_70_byte_ico(tmp_path):
    import builtins
    import io
    import struct

    from PIL import Image

    from scripts.build_exe import generate_icon_if_needed

    target = tmp_path / "fallback.ico"
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "PIL":
            raise ImportError("no PIL")
        return real_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=fake_import):
        generate_icon_if_needed(target)

    raw = target.read_bytes()
    assert len(raw) == 70
    reserved, img_type, count = struct.unpack_from("<HHH", raw, 0)
    assert (reserved, img_type, count) == (0, 1, 1)
    bytes_in_res, offset = struct.unpack_from("<II", raw, 14)
    assert bytes_in_res == 48
    assert offset == 22
    with Image.open(io.BytesIO(raw)) as img:
        assert img.format == "ICO"
        assert img.size == (1, 1)


def test_create_release_zip_excludes_lnk_vbs_portable_flag_and_custom_plugins(tmp_path):
    import zipfile

    from scripts.create_release_zip import create_release_zip

    jarvis_dir = tmp_path / "Jarvis"
    (jarvis_dir / "resources").mkdir(parents=True)
    (jarvis_dir / "custom_plugins").mkdir(parents=True)
    (jarvis_dir / "Jarvis.exe").write_bytes(b"exe")
    (jarvis_dir / "resources" / "icon.ico").write_bytes(b"ico")
    (jarvis_dir / "resources" / "Jarvis.lnk").write_bytes(b"leak")
    (jarvis_dir / "resources" / "launcher.vbs").write_bytes(b"vbs")
    (jarvis_dir / "portable.flag").write_text("", encoding="utf-8")
    (jarvis_dir / "custom_plugins" / "mine.yaml").write_text("id: x", encoding="utf-8")
    zip_path = create_release_zip(version="v1.0.0", dist_dir=tmp_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    assert any(n.endswith("icon.ico") for n in names)
    assert not any(
        n.endswith((".lnk", ".vbs", "portable.flag", "mine.yaml")) for n in names
    )


def test_create_release_zip_ignores_versioned_cli_flag_when_imported(tmp_path):
    from scripts.create_release_zip import create_release_zip

    jarvis_dir = tmp_path / "Jarvis"
    jarvis_dir.mkdir(parents=True)
    (jarvis_dir / "Jarvis.exe").write_bytes(b"exe")

    with patch("sys.argv", ["pytest", "--versioned"]):
        unversioned_zip = create_release_zip(version="v1.0.0", dist_dir=tmp_path)
        assert unversioned_zip.name == "Jarvis-windows-x64.zip"

        versioned_zip = create_release_zip(
            version="v1.0.0", dist_dir=tmp_path, versioned_name=True
        )
        assert versioned_zip.name == "Jarvis-v1.0.0-windows-x64.zip"


def test_release_workflow_passes_ref_name_via_env_not_inline_powershell():
    import yaml

    wf_path = ROOT_DIR / ".github" / "workflows" / "release.yml"
    wf_text = wf_path.read_text(encoding="utf-8")
    assert "check_version_tag.py ${{ github.ref_name }}" not in wf_text
    assert "RELEASE_TAG" in wf_text
    assert '"$env:RELEASE_TAG"' in wf_text
    assert "prerelease: ${{ contains(github.ref_name, '-') }}" in wf_text

    wf = yaml.safe_load(wf_text)
    assert "permissions" not in wf
    assert wf["jobs"]["build-and-release"]["permissions"] == {"contents": "write"}
