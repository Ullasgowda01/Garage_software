"""Standalone Tkinter GUI for SwarnaGowriBackupMigration.exe."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from backup_migration.core import (
    create_structured_backup,
    inspect_and_verify_backup,
    migrate_existing_database,
    preview_legacy_migration,
    restore_structured_backup,
)
from desktop.paths import ensure_data_layout
from version import APP_NAME, APP_VERSION


class BackupMigrationApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.layout = ensure_data_layout()
        self.title(f"{APP_NAME} — Backup & Migration Utility v{APP_VERSION}")
        self.geometry("760x560")
        self.minsize(680, 500)
        self.configure(bg="#f5f7fb")
        self._build_ui()

    def _build_ui(self) -> None:
        header = tk.Frame(self, bg="#102d63", padx=20, pady=16)
        header.pack(fill="x")
        tk.Label(
            header, text=f"{APP_NAME} — Backup & Migration Utility",
            font=("Segoe UI", 14, "bold"), fg="#ffffff", bg="#102d63",
        ).pack(anchor="w")
        tk.Label(
            header, text=f"Data folder: {self.layout['data_root']}",
            font=("Segoe UI", 9), fg="#bcd3fa", bg="#102d63",
        ).pack(anchor="w", pady=(4, 0))

        btn_frame = tk.Frame(self, bg="#f5f7fb", padx=20, pady=16)
        btn_frame.pack(fill="x")

        actions = [
            ("A. Create Backup (.sgbackup)", self._on_create_backup),
            ("B. Restore Backup", self._on_restore_backup),
            ("C. Verify & Inspect Backup", self._on_inspect_backup),
            ("D. Migrate Existing garage.db", self._on_migrate_db),
            ("E. Export Complete Data Package", self._on_export_package),
        ]
        for idx, (label, cmd) in enumerate(actions):
            btn = ttk.Button(btn_frame, text=label, command=cmd)
            btn.grid(row=idx // 2, column=idx % 2, padx=6, pady=6, sticky="ew")
        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)

        out_frame = tk.Frame(self, bg="#f5f7fb", padx=20, pady=4)
        out_frame.pack(fill="both", expand=True)
        tk.Label(out_frame, text="Operation Log & Verification Output", font=("Segoe UI", 10, "bold"), bg="#f5f7fb", fg="#1e293b").pack(anchor="w")
        self.log_box = tk.Text(out_frame, height=16, wrap="word", font=("Consolas", 9), bg="#ffffff", fg="#0f172a", relief="solid", bd=1)
        self.log_box.pack(fill="both", expand=True, pady=(6, 16))
        self._log("Ready. Select an operation above.")

    def _log(self, text: str) -> None:
        self.log_box.insert("end", f"[{datetime.now().strftime('%H:%M:%S')}] {text}\n")
        self.log_box.see("end")

    def _on_create_backup(self) -> None:
        default_name = f"swarnagowri_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sgbackup"
        dest = filedialog.asksaveasfilename(
            title="Save Structured Backup",
            initialdir=str(self.layout["backups_dir"]),
            initialfile=default_name,
            defaultextension=".sgbackup",
            filetypes=[("Swarna Gowri Backup", "*.sgbackup"), ("ZIP Archive", "*.zip")],
        )
        if not dest:
            return
        pwd = simpledialog.askstring("Optional Encryption", "Enter a backup password (optional, leave blank for none):", show="*")
        try:
            manifest = create_structured_backup(self.layout, Path(dest), password=pwd or None)
            self._log(f"Backup created: {dest}\nRecords: {json.dumps(manifest['record_counts'])}")
            messagebox.showinfo("Backup Created", f"Backup saved successfully:\n{dest}")
        except Exception as exc:
            self._log(f"ERROR creating backup: {exc}")
            messagebox.showerror("Backup Failed", str(exc))

    def _on_inspect_backup(self) -> None:
        src = filedialog.askopenfilename(
            title="Select Backup Archive to Verify",
            initialdir=str(self.layout["backups_dir"]),
            filetypes=[("Swarna Gowri Backup", "*.sgbackup *.zip")],
        )
        if not src:
            return
        pwd = simpledialog.askstring("Backup Password", "Enter archive password (leave blank if not encrypted):", show="*")
        try:
            info = inspect_and_verify_backup(Path(src), password=pwd or None)
            self._log(
                f"VERIFIED OK: {src}\nIntegrity: {info['integrity']} | Schema: v{info['schema_version']}\n"
                f"Records: {json.dumps(info['record_counts'])}\nPDFs: {len(info['invoice_files'])}"
            )
            messagebox.showinfo("Backup Verified", "Backup integrity, checksums, and schema verified successfully.")
        except Exception as exc:
            self._log(f"VERIFICATION FAILED: {exc}")
            messagebox.showerror("Verification Failed", str(exc))

    def _on_restore_backup(self) -> None:
        src = filedialog.askopenfilename(
            title="Select Backup Archive to Restore",
            initialdir=str(self.layout["backups_dir"]),
            filetypes=[("Swarna Gowri Backup", "*.sgbackup *.zip")],
        )
        if not src:
            return
        pwd = simpledialog.askstring("Backup Password", "Enter archive password (leave blank if not encrypted):", show="*")
        try:
            info = inspect_and_verify_backup(Path(src), password=pwd or None)
        except Exception as exc:
            self._log(f"Restore aborted (invalid archive): {exc}")
            messagebox.showerror("Invalid Backup", str(exc))
            return

        proceed = messagebox.askyesno(
            "Confirm Database Restore",
            f"Backup verified (Integrity: {info['integrity']}).\n"
            f"Records: {json.dumps(info['record_counts'])}\n\n"
            "A safety backup of your current database will be created first.\nProceed with restore?",
        )
        if not proceed:
            return
        try:
            res = restore_structured_backup(Path(src), self.layout, password=pwd or None, confirm=True)
            self._log(f"RESTORE COMPLETE. Safety backup: {res['safety_backup']}\nRestored counts: {json.dumps(res['record_counts'])}")
            messagebox.showinfo("Restore Complete", "Database restored successfully.")
        except Exception as exc:
            self._log(f"RESTORE FAILED: {exc}")
            messagebox.showerror("Restore Failed", str(exc))

    def _on_migrate_db(self) -> None:
        src = filedialog.askopenfilename(
            title="Select Existing garage.db to Migrate",
            filetypes=[("SQLite Database", "*.db *.sqlite3 *.sqlite")],
        )
        if not src:
            return
        try:
            preview = preview_legacy_migration(Path(src))
        except Exception as exc:
            self._log(f"Migration preview failed: {exc}")
            messagebox.showerror("Invalid Source Database", str(exc))
            return

        proceed = messagebox.askyesno(
            "Confirm Migration",
            f"Source: {preview['source_path']}\nIntegrity: {preview['integrity']}\n"
            f"Records: {json.dumps(preview['record_counts'])}\n\n"
            "Secrets/PINs will NOT be imported. A safety backup of any existing desktop DB will be created first.\nProceed?",
        )
        if not proceed:
            return
        try:
            res = migrate_existing_database(Path(src), self.layout, confirm=True)
            self._log(
                f"MIGRATION COMPLETE.\nMigrated counts: {json.dumps(res['migrated_counts'])}\n"
                f"Stock mismatches: {res['stock_mismatches']}"
            )
            messagebox.showinfo("Migration Complete", "Existing database migrated successfully.")
        except Exception as exc:
            self._log(f"MIGRATION FAILED: {exc}")
            messagebox.showerror("Migration Failed", str(exc))

    def _on_export_package(self) -> None:
        self._on_create_backup()


def main() -> int:
    app = BackupMigrationApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
