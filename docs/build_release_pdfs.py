"""Generate release PDF guides for SWARNA GOWRI AUTO WORLD."""
from __future__ import annotations

import sys
from pathlib import Path
from fpdf import FPDF
from fpdf.enums import XPos, YPos

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from version import APP_NAME, APP_VERSION, MIN_WINDOWS_SUPPORT

RELEASE_DIR = ROOT / "release" / "windows"


def _write_guide(filename: str, title: str, sections: list[tuple[str, list[str]]]) -> Path:
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    out = RELEASE_DIR / filename
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.add_page()

    blue = (23, 77, 165)
    dark = (23, 41, 67)
    muted = (90, 105, 125)

    pdf.set_fill_color(*blue)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(186, 11, f"  {APP_NAME} - {title}", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.cell(186, 6, f"Version {APP_VERSION} | Supported OS: {MIN_WINDOWS_SUPPORT}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(3)

    for heading, lines in sections:
        pdf.set_text_color(*blue)
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(186, 7, heading, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*dark)
        pdf.set_font("Helvetica", "", 9.5)
        for line in lines:
            pdf.multi_cell(186, 5.2, line)
        pdf.ln(3)

    pdf.output(str(out))
    return out


def build_all() -> list[Path]:
    guides = [
        (
            "Installation_Guide.pdf",
            "Windows Installation Guide",
            [
                ("1. System Requirements", [
                    f"- Operating System: {MIN_WINDOWS_SUPPORT}.",
                    "- No Python installation, terminal commands, or web browser setup required.",
                    "- Works completely offline for billing, inventory, purchases, reports, and PDF printing.",
                ]),
                ("2. Installing the Application", [
                    "1. Double-click SwarnaGowriAutoWorld_Setup.exe.",
                    "2. Follow the installation wizard (installs per-user under %LOCALAPPDATA%\\Programs\\SwarnaGowriAutoWorld).",
                    "3. Microsoft Edge WebView2 Runtime is verified/installed automatically if needed.",
                    "4. Launch SWARNA GOWRI AUTO WORLD from the Start Menu or Desktop shortcut.",
                ]),
                ("3. First-Time Owner Setup", [
                    "- On first launch, create your 4-8 digit Owner PIN and save the offline recovery code.",
                    "- Enter your shop name, address, contact numbers, and invoice footer.",
                    "- WhatsApp configuration is optional and can be completed later.",
                ]),
                ("4. Where Your Data Lives", [
                    "- All business records stay privately on your computer under %LOCALAPPDATA%\\SwarnaGowriAutoWorld\\.",
                    "- Upgrading or uninstalling preserves your database unless you explicitly choose to delete it.",
                ]),
            ],
        ),
        (
            "WhatsApp_Configuration_Guide.pdf",
            "WhatsApp Automation Guide",
            [
                ("1. Owner-Controlled Credentials", [
                    "- Open Settings -> WhatsApp Automation (protected by your Owner PIN).",
                    "- Enter your own Meta WhatsApp Business Access Token and Phone Number ID.",
                    "- Credentials are stored in Windows Credential Manager, never in SQLite or backups.",
                ]),
                ("2. Testing & Sending", [
                    "- Click Test API Connection to verify your token and phone number ID.",
                    "- Use Send Test PDF with a consenting test number to verify PDF delivery.",
                    "- Manual Share (attach PDF) remains available offline/without API credentials.",
                ]),
                ("3. Delivery Status Modes", [
                    "- Mode A (Local only): Reports Accepted by WhatsApp / Awaiting delivery confirmation.",
                    "- Mode B (Optional public webhook receiver): Deploy webhook_receiver/ over HTTPS to receive genuine Delivered / Read / Failed callbacks.",
                ]),
            ],
        ),
        (
            "Backup_Restore_Guide.pdf",
            "Backup, Restore & Migration Guide",
            [
                ("1. Automatic & Manual Backups", [
                    "- Daily automatic SQLite snapshots are saved in %LOCALAPPDATA%\\SwarnaGowriAutoWorld\\backups\\daily\\.",
                    "- You can also create, download, or restore backups from Shop & Backup Settings.",
                ]),
                ("2. Standalone Backup & Migration Utility", [
                    "- Run SwarnaGowriBackupMigration.exe from the Start Menu.",
                    "- Close the main application before restoring or migrating.",
                    "- Structured .sgbackup archives include manifest.json, SHA-256 checksums, and optional password encryption.",
                    "- Backups never contain your Owner PIN or WhatsApp access tokens.",
                ]),
                ("3. Migrating from an Existing Garage Database", [
                    "- Choose 'D. Migrate Existing garage.db' in SwarnaGowriBackupMigration.exe.",
                    "- Preview record counts before confirming; all customers, parts, bills, stock movements, and revision histories are preserved.",
                ]),
            ],
        ),
        (
            "Release_Notes.pdf",
            f"Release Notes (v{APP_VERSION})",
            [
                (f"Version {APP_VERSION} - Initial Windows Desktop Release", [
                    "- Native Windows desktop window powered by PyWebView (Edge WebView2) and Waitress (127.0.0.1 only).",
                    "- Single-instance Windows mutex prevents duplicate launches.",
                    "- Per-user writable data directory under %LOCALAPPDATA%\\SwarnaGowriAutoWorld\\.",
                    "- First-time Owner Setup Wizard with salted PIN hash and offline recovery code.",
                    "- Dedicated Settings -> WhatsApp Automation page backed by Windows Credential Manager.",
                    "- Standalone SwarnaGowriBackupMigration.exe with .sgbackup checksums, encryption, and legacy DB migration.",
                ]),
            ],
        ),
    ]
    return [_write_guide(fn, title, secs) for fn, title, secs in guides]


if __name__ == "__main__":
    for p in build_all():
        print("Generated:", p)
