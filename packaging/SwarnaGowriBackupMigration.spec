# -*- mode: python ; coding: utf-8 -*-
# PyInstaller standalone spec for SwarnaGowriBackupMigration.exe (Windows x64)

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(ROOT / "backup_migration" / "gui.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / "static" / "app_icon.ico"), "static")],
    hiddenimports=["pyzipper", "Cryptodome", "tkinter", "tkinter.filedialog", "tkinter.messagebox", "tkinter.simpledialog", "tkinter.ttk"],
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
    a.binaries,
    a.datas,
    [],
    name="SwarnaGowriBackupMigration",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "static" / "app_icon.ico"),
)
