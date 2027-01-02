# -*- mode: python ; coding: utf-8 -*-
# PyInstaller one-folder spec for SwarnaGowriAutoWorld.exe (Windows x64)
# NEVER bundle instance/ or backups/ — writable data lives in %LOCALAPPDATA%\SwarnaGowriAutoWorld

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(ROOT / "desktop" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "templates"), "templates"),
        (str(ROOT / "static"), "static"),
    ],
    hiddenimports=[
        "waitress",
        "webview",
        "webview.platforms.edgechromium",
        "keyring.backends.Windows",
        "win32ctypes",
        "win32ctypes.pywin32",
        "fpdf",
        "fpdf.enums",
        "pypdf",
        "requests",
        "segno",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["instance", "instance_dev_test", "backups", "tests", "webhook_receiver", "Images", "docs", "release", "installer"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SwarnaGowriAutoWorld",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "static" / "app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SwarnaGowriAutoWorld",
)
