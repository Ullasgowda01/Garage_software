"""User-friendly Tkinter GUI for SwarnaGowriBackupMigration.exe."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from backup_migration.core import (
    create_structured_backup,
    default_backup_path,
    get_database_diagnostics,
    inspect_and_verify_backup,
    migrate_existing_database,
    preview_legacy_migration,
    restore_structured_backup,
)
from desktop.paths import ensure_data_layout, get_downloads_dir, get_resource_root
from version import APP_NAME, APP_VERSION


def _open_folder_in_explorer(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(folder))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(folder)])


def _fmt_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


class BackupMigrationApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.layout = ensure_data_layout()
        self.title(f"{APP_NAME} — Backup & Migration Utility v{APP_VERSION}")
        self.geometry("820x680")
        self.minsize(720, 580)
        self.configure(bg="#f4f6fb")
        ico = get_resource_root() / "static" / "app_icon.ico"
        if os.name == "nt" and ico.exists():
            try:
                self.iconbitmap(str(ico))
            except Exception:
                pass
        self._build_ui()
        self.refresh_diagnostics()

    def _build_ui(self) -> None:
        header = tk.Frame(self, bg="#102d63", padx=22, pady=16)
        header.pack(fill="x")
        tk.Label(
            header, text=f"{APP_NAME} — Backup & Migration Utility",
            font=("Segoe UI", 14, "bold"), fg="#ffffff", bg="#102d63",
        ).pack(anchor="w")
        tk.Label(
            header, text="Protect, verify, restore, or transfer your local garage database. Migration is not required for a new installation.",
            font=("Segoe UI", 9), fg="#c7dafc", bg="#102d63",
        ).pack(anchor="w", pady=(4, 0))

        # Database Diagnostics Card
        diag_outer = tk.Frame(self, bg="#ffffff", highlightbackground="#dce5f2", highlightthickness=1, padx=16, pady=12)
        diag_outer.pack(fill="x", padx=20, pady=(14, 10))

        top_row = tk.Frame(diag_outer, bg="#ffffff")
        top_row.pack(fill="x")
        tk.Label(top_row, text="Database Diagnostics", font=("Segoe UI", 11, "bold"), fg="#172943", bg="#ffffff").pack(side="left")
        self.status_badge = tk.Label(top_row, text="Checking...", font=("Segoe UI", 9, "bold"), padx=10, pady=3)
        self.status_badge.pack(side="right")

        self.diag_vars = {
            "data_root": tk.StringVar(),
            "db_path": tk.StringVar(),
            "exists": tk.StringVar(),
            "size_mod": tk.StringVar(),
            "integrity": tk.StringVar(),
        }
        rows = [
            ("Application data folder:", "data_root"),
            ("Expected database path:", "db_path"),
            ("Database exists:", "exists"),
            ("Size & last modified:", "size_mod"),
            ("Database integrity:", "integrity"),
        ]
        grid = tk.Frame(diag_outer, bg="#ffffff")
        grid.pack(fill="x", pady=(8, 4))
        for idx, (lbl, key) in enumerate(rows):
            tk.Label(grid, text=lbl, font=("Segoe UI", 9, "bold"), fg="#52617a", bg="#ffffff", width=22, anchor="w").grid(row=idx, column=0, sticky="w", pady=1)
            tk.Label(grid, textvariable=self.diag_vars[key], font=("Segoe UI", 9), fg="#1e293b", bg="#ffffff", anchor="w").grid(row=idx, column=1, sticky="w", pady=1)

        self.missing_banner = tk.Frame(diag_outer, bg="#eff6ff", highlightbackground="#bfdbfe", highlightthickness=1, padx=12, pady=10)
        tk.Label(
            self.missing_banner,
            text="No garage database has been initialized yet. Please open SWARNA GOWRI AUTO WORLD and complete the first-time setup. You do not need to perform migration for a new installation.",
            font=("Segoe UI", 9), fg="#1e40af", bg="#eff6ff", wraplength=720, justify="left",
        ).pack(anchor="w")
        banner_btns = tk.Frame(self.missing_banner, bg="#eff6ff")
        banner_btns.pack(anchor="w", pady=(8, 0))
        ttk.Button(banner_btns, text="Open Main Application", command=self._open_main_app).pack(side="left", padx=(0, 8))
        ttk.Button(banner_btns, text="Locate Existing Database", command=self._on_migrate_db).pack(side="left", padx=(0, 8))
        ttk.Button(banner_btns, text="Refresh Status", command=self.refresh_diagnostics).pack(side="left")

        # Four Clearly Explained Action Cards
        cards_frame = tk.Frame(self, bg="#f4f6fb", padx=20, pady=4)
        cards_frame.pack(fill="x")
        actions = [
            ("A. Create Backup", "Save a protected copy of your shop data.", self._on_create_backup),
            ("B. Restore Backup", "Recover your shop data from a previous backup.", self._on_restore_backup),
            ("C. Verify Backup", "Check whether a backup file is complete and healthy.", self._on_inspect_backup),
            ("D. Migrate Existing Data", "Import data from an older version of the garage application or another computer.", self._on_migrate_db),
        ]
        for idx, (title, desc, cmd) in enumerate(actions):
            card = tk.Frame(cards_frame, bg="#ffffff", highlightbackground="#dce5f2", highlightthickness=1, padx=14, pady=12)
            card.grid(row=idx // 2, column=idx % 2, padx=6, pady=6, sticky="nsew")
            tk.Label(card, text=title, font=("Segoe UI", 10, "bold"), fg="#174da5", bg="#ffffff").pack(anchor="w")
            tk.Label(card, text=desc, font=("Segoe UI", 9), fg="#475569", bg="#ffffff", wraplength=330, justify="left").pack(anchor="w", pady=(3, 8))
            ttk.Button(card, text=title, command=cmd).pack(anchor="w")
        cards_frame.columnconfigure(0, weight=1)
        cards_frame.columnconfigure(1, weight=1)

        # Bottom utility bar
        bottom_bar = tk.Frame(self, bg="#f4f6fb", padx=20, pady=4)
        bottom_bar.pack(fill="x")
        ttk.Button(bottom_bar, text="Open Backup Folder", command=lambda: _open_folder_in_explorer(self.layout["backups_root"])).pack(side="left")
        ttk.Button(bottom_bar, text="Refresh Diagnostics", command=self.refresh_diagnostics).pack(side="right")

        # Friendly Status Log
        out_frame = tk.Frame(self, bg="#f4f6fb", padx=20, pady=6)
        out_frame.pack(fill="both", expand=True)
        tk.Label(out_frame, text="Activity Summary", font=("Segoe UI", 9, "bold"), bg="#f4f6fb", fg="#334155").pack(anchor="w")
        self.log_box = tk.Text(out_frame, height=8, wrap="word", font=("Segoe UI", 9), bg="#ffffff", fg="#0f172a", relief="solid", bd=1)
        self.log_box.pack(fill="both", expand=True, pady=(4, 12))

    def _log(self, text: str) -> None:
        self.log_box.insert("end", f"• {text}\n")
        self.log_box.see("end")

    def refresh_diagnostics(self) -> None:
        diag = get_database_diagnostics(self.layout)
        self.diag_vars["data_root"].set(diag["data_root"])
        self.diag_vars["db_path"].set(diag["db_path"])
        self.diag_vars["exists"].set("Yes" if diag["exists"] else "No")
        self.diag_vars["size_mod"].set(
            f"{_fmt_bytes(diag['size_bytes'])} · Modified {diag['last_modified']}" if diag["exists"] else "—"
        )
        self.diag_vars["integrity"].set(diag["integrity"])

        status = diag["status"]
        self.status_badge.configure(text=f"Database status: {status}")
        if status == "Initialized":
            self.status_badge.configure(bg="#dcfce7", fg="#166534")
            self.missing_banner.pack_forget()
        elif status == "Not initialized":
            self.status_badge.configure(bg="#eff6ff", fg="#1d4ed8")
            self.missing_banner.pack(fill="x", pady=(8, 2))
        else:
            self.status_badge.configure(bg="#fee2e2", fg="#991b1b")
            self.missing_banner.pack_forget()

    def _open_main_app(self) -> None:
        exe_dir = Path(sys.executable).resolve().parent
        candidate = exe_dir / "SwarnaGowriAutoWorld.exe"
        if candidate.is_file():
            subprocess.Popen([str(candidate)])
            self._log("Opened SWARNA GOWRI AUTO WORLD.")
            return
        if os.name == "nt":
            messagebox.showinfo(
                "Open Main Application",
                "Please open SWARNA GOWRI AUTO WORLD from your Start Menu or Desktop shortcut and complete the first-time setup.",
            )
        else:
            messagebox.showinfo(
                "Open Main Application",
                "Please open SWARNA GOWRI AUTO WORLD to initialize the database.",
            )

    def _on_create_backup(self) -> None:
        diag = get_database_diagnostics(self.layout)
        if diag["status"] != "Initialized":
            messagebox.showwarning(
                "Database Not Ready",
                "No garage database has been initialized yet. Please open SWARNA GOWRI AUTO WORLD and complete the first-time setup.",
            )
            return

        pwd = simpledialog.askstring(
            "Optional Password Protection",
            "Enter a password to encrypt this backup (optional — leave blank for standard backup):",
            show="*",
            parent=self,
        )
        if pwd is None:
            return
        try:
            dest = default_backup_path(self.layout)
            manifest = create_structured_backup(self.layout, dest, password=pwd or None)
            self._log(f"Backup created successfully: {dest}")
            self._show_backup_success_dialog(manifest)
        except Exception:
            self._log("Backup could not be completed. Please ensure the database is healthy.")
            messagebox.showerror("Backup Failed", "Could not create the backup archive. Please check that the database is accessible.")

    def _show_backup_success_dialog(self, manifest: dict) -> None:
        win = tk.Toplevel(self)
        win.title("Backup Created Successfully")
        win.geometry("560x340")
        win.configure(bg="#ffffff")
        win.transient(self)
        win.grab_set()

        tk.Label(win, text="Backup created successfully.", font=("Segoe UI", 13, "bold"), fg="#15803d", bg="#ffffff").pack(anchor="w", padx=20, pady=(18, 10))
        details = [
            ("Backup filename:", manifest["archive_filename"]),
            ("File size:", _fmt_bytes(manifest["archive_size_bytes"])),
            ("Creation date:", manifest["created_at"]),
            ("Full file location:", manifest["archive_path"]),
            ("Records backed up:", str(manifest["total_records"])),
            ("Database integrity:", manifest["integrity_result"]),
        ]
        body = tk.Frame(win, bg="#ffffff", padx=20)
        body.pack(fill="both", expand=True)
        for i, (k, v) in enumerate(details):
            tk.Label(body, text=k, font=("Segoe UI", 9, "bold"), fg="#475569", bg="#ffffff", anchor="w").grid(row=i, column=0, sticky="nw", pady=3, padx=(0, 10))
            tk.Label(body, text=v, font=("Segoe UI", 9), fg="#0f172a", bg="#ffffff", anchor="w", wraplength=350, justify="left").grid(row=i, column=1, sticky="w", pady=3)

        btns = tk.Frame(win, bg="#ffffff", padx=20, pady=16)
        btns.pack(fill="x")
        archive_path = Path(manifest["archive_path"])

        def _save_copy():
            chosen = filedialog.asksaveasfilename(
                parent=win,
                title="Save a Copy Elsewhere",
                initialdir=str(get_downloads_dir()),
                initialfile=archive_path.name,
                defaultextension=".sgbackup",
                filetypes=[("Swarna Gowri Backup", "*.sgbackup")],
            )
            if chosen:
                shutil.copy2(archive_path, chosen)
                messagebox.showinfo("Copy Saved", f"Backup copy saved to:\n{chosen}", parent=win)

        ttk.Button(btns, text="Open Backup Folder", command=lambda: _open_folder_in_explorer(archive_path.parent)).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Save a Copy Elsewhere", command=_save_copy).pack(side="left")
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")

    def _on_inspect_backup(self) -> None:
        src = filedialog.askopenfilename(
            parent=self,
            title="Select Backup File to Verify",
            initialdir=str(self.layout["backups_root"]),
            filetypes=[("Swarna Gowri Backup", "*.sgbackup")],
        )
        if not src:
            return
        pwd = simpledialog.askstring("Backup Password", "Enter archive password (leave blank if not encrypted):", show="*", parent=self)
        if pwd is None:
            return
        try:
            info = inspect_and_verify_backup(Path(src), password=pwd or None)
            counts = info["record_counts"]
            summary = (
                f"Backup is complete and healthy.\n\n"
                f"SQLite integrity: {info['integrity']}\n"
                f"Schema version: v{info['schema_version']}\n"
                f"Customers: {counts.get('customers', 0)} | Parts: {counts.get('parts', 0)}\n"
                f"Sales: {counts.get('sales', 0)} | Services: {counts.get('services', 0)} | Purchases: {counts.get('purchases', 0)}\n"
                f"Invoice PDFs included: {len(info['invoice_files'])}"
            )
            self._log(f"Verified backup OK: {Path(src).name}")
            messagebox.showinfo("Backup Verified", summary, parent=self)
        except Exception:
            self._log(f"Verification failed for {Path(src).name}.")
            messagebox.showerror("Verification Failed", "This backup file is damaged, incomplete, or the password is incorrect.", parent=self)

    def _on_restore_backup(self) -> None:
        proceed_intro = messagebox.askokcancel(
            "Restore Backup",
            "Restoring a backup replaces your current shop database with the selected backup.\n\n"
            "• Please close SWARNA GOWRI AUTO WORLD first.\n"
            "• An automatic safety backup of your current database will be created before restoring.\n\n"
            "Click OK to choose a .sgbackup file.",
            parent=self,
        )
        if not proceed_intro:
            return

        src = filedialog.askopenfilename(
            parent=self,
            title="Select .sgbackup File to Restore",
            initialdir=str(self.layout["backups_root"]),
            filetypes=[("Swarna Gowri Backup", "*.sgbackup")],
        )
        if not src:
            return
        pwd = simpledialog.askstring("Backup Password", "Enter archive password (leave blank if not encrypted):", show="*", parent=self)
        if pwd is None:
            return

        try:
            incoming = inspect_and_verify_backup(Path(src), password=pwd or None)
        except Exception:
            self._log("Restore cancelled: selected backup failed verification.")
            messagebox.showerror("Invalid Backup", "The selected backup file is invalid, damaged, or the password is incorrect. Your current database was not changed.", parent=self)
            return

        cur_diag = get_database_diagnostics(self.layout)
        cur_c = cur_diag.get("record_counts") or {}
        inc_c = incoming["record_counts"]
        confirm = messagebox.askyesno(
            "Confirm Restore",
            f"Backup verified (Integrity: {incoming['integrity']}).\n\n"
            f"Current database → Customers: {cur_c.get('customers', 0)}, Sales: {cur_c.get('sales', 0)}, Services: {cur_c.get('services', 0)}, Parts: {cur_c.get('parts', 0)}\n"
            f"Incoming backup  → Customers: {inc_c.get('customers', 0)}, Sales: {inc_c.get('sales', 0)}, Services: {inc_c.get('services', 0)}, Parts: {inc_c.get('parts', 0)}\n\n"
            "A safety backup of your current database will be created automatically.\nDo you want to restore this backup now?",
            parent=self,
        )
        if not confirm:
            return
        try:
            res = restore_structured_backup(Path(src), self.layout, password=pwd or None, confirm=True)
            self.refresh_diagnostics()
            self._log(f"Backup restored successfully. Safety backup: {res['safety_backup']}")
            messagebox.showinfo(
                "Restore Complete",
                f"Shop database restored successfully.\n\nStock mismatches: {len(res['stock_mismatches'])}\nSafety backup: {res['safety_backup'] or 'None'}",
                parent=self,
            )
        except RuntimeError as exc:
            self._log(str(exc))
            messagebox.showwarning("Close Main Application", str(exc), parent=self)
        except Exception:
            self._log("Restore failed. Previous database was preserved.")
            messagebox.showerror("Restore Failed", "Restore could not be completed. Your previous database was preserved.", parent=self)

    def _on_migrate_db(self) -> None:
        intro = messagebox.askokcancel(
            "Migrate Existing Data",
            "Use this feature only when importing an existing garage database from an older installation or another computer.\n\n"
            "You do not need migration for a fresh installation.\n\n"
            "Click OK to locate an existing garage.db file.",
            parent=self,
        )
        if not intro:
            return

        src = filedialog.askopenfilename(
            parent=self,
            title="Locate Existing garage.db",
            filetypes=[("SQLite Database", "*.db *.sqlite3 *.sqlite")],
        )
        if not src:
            return
        try:
            preview = preview_legacy_migration(Path(src))
        except Exception:
            self._log("Selected file is not a valid garage database.")
            messagebox.showerror("Invalid Database", "The selected file is not a healthy SWARNA GOWRI AUTO WORLD database.", parent=self)
            return

        c = preview["record_counts"]
        confirm = messagebox.askyesno(
            "Confirm Data Migration",
            f"Found valid database (Integrity: {preview['integrity']}):\n\n"
            f"• Customers: {c.get('customers', 0)}\n"
            f"• Parts: {c.get('parts', 0)}\n"
            f"• Purchases: {c.get('purchases', 0)}\n"
            f"• Sales: {c.get('sales', 0)}\n"
            f"• Services: {c.get('services', 0)}\n"
            f"• Stock movements: {c.get('stock_movements', 0)}\n"
            f"• Invoice revisions: {c.get('invoice_revisions', 0)}\n\n"
            "WhatsApp tokens and Owner PINs are never imported for security.\n"
            "Proceed with migration?",
            parent=self,
        )
        if not confirm:
            return
        try:
            res = migrate_existing_database(Path(src), self.layout, confirm=True)
            self.refresh_diagnostics()
            self._log("Existing database migrated successfully.")
            messagebox.showinfo(
                "Migration Complete",
                f"Data imported successfully.\nStock mismatches: {len(res['stock_mismatches'])}",
                parent=self,
            )
        except RuntimeError as exc:
            self._log(str(exc))
            messagebox.showwarning("Close Main Application", str(exc), parent=self)
        except Exception:
            self._log("Migration failed. Existing database was preserved.")
            messagebox.showerror("Migration Failed", "Could not complete migration. Your existing database was preserved.", parent=self)


def main() -> int:
    app = BackupMigrationApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
