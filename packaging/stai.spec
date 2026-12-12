# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: сборка автономного stai (local_agent.py) в один исполняемый файл.
# Windows: dist/stai.exe   Linux/macOS: dist/stai
import os
from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ENTRY = os.path.join(ROOT, "local_agent.py")

a = Analysis(
    [ENTRY],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    hiddenimports=collect_submodules("encodings"),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # email/http.cookiejar НЕ исключаем: их тянет urllib.request при импорте
    excludes=["tkinter", "unittest", "pydoc_data", "test", "lib2to3", "pdb",
              "distutils", "setuptools", "pip"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="stai",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
