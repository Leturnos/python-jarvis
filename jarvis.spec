# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification file for Jarvis AI Assistant.

Builds a portable one-folder bundle (dist/Jarvis/) with no black console window
and all essential neural net / UI runtime dependencies.
"""

import glob

block_cipher = None

from PyInstaller.utils.hooks import collect_data_files

# Base datas required at runtime
datas = [
    ('plugins/*.yaml', 'plugins'),
    ('resources/*.ico', 'resources'),
    ('resources/*.png', 'resources'),
    ('resources/*.qss', 'resources'),
    ('data/media/*.json', 'data/media'),
    ('config.yaml', '.'),
    ('pyproject.toml', '.'),
]

# Collect essential package data files to prevent FileNotFoundError in frozen binaries
package_datas = [
    'litellm',
    'openwakeword',
    'faster_whisper',
    'qdarktheme',
    'tiktoken',
    'tiktoken_ext',
    'espeakng_loader',
    'piper_onnx',
    'phonemizer',
    'language_tags',
    'tzdata',
]
for pkg in package_datas:
    pkg_datas = collect_data_files(pkg)
    if pkg == 'litellm':
        pkg_datas = [
            (src, dst)
            for src, dst in pkg_datas
            if 'litellm/proxy' not in dst.replace('\\', '/')
            and 'litellm/proxy' not in src.replace('\\', '/')
        ]
    datas += pkg_datas

# Include onnx models if present; fallback to copying the models dir if none found yet
if glob.glob('models/*.onnx'):
    datas.append(('models/*.onnx', 'models'))
else:
    datas.append(('models', 'models'))

hidden_imports = [
    'litellm',
    'litellm.litellm_core_utils',
    'litellm.llms',
    'tiktoken',
    'tiktoken_ext',
    'tiktoken_ext.openai_public',
    'faster_whisper',
    'openwakeword',
    'plyer.platforms.win.notification',
    'win32timezone',
    'qdarktheme',
    'qfluentwidgets',
    'ctranslate2',
    'onnxruntime',
    'numpy',
    'PIL',
    'keyring.backends.Windows',
    'psutil',
    'pyautogui',
    'keyboard',
    'pyaudio',
    'pyperclip',
    'pythoncom',
    'win32gui',
    'win32con',
    'win32api',
    'win32process',
    'win32com',
    'piper_onnx',
    'espeakng_loader',
    'phonemizer',
]

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Keep unittest (imported unguarded by numpy.testing via openwakeword->sklearn->scipy)
    # and litellm.proxy (imported unguarded by litellm.main); only litellm/proxy data files are filtered above.
    excludes=[
        'pytest',
        '_pytest',
        'mypy',
        'tkinter',
        'botocore',
        'boto3',
        'ruff',
        'pre_commit',
        'PyInstaller',
        'setuptools',
    ],
    noarchive=False,
)

pyz = PYZ(
    a.pure,
    a.zipped_data,
    cipher=block_cipher,
)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Jarvis',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='resources/icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Jarvis',
)
