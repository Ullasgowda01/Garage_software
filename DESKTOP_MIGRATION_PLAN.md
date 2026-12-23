# SWARNA GOWRI AUTO WORLD — Desktop Migration Plan

## 1. Existing Application Architecture
- **Backend:** Flask (`app.py`), modularized helpers:
  - `invoice_pdf.py` — A4 blue-and-white PDF invoice generation (`fpdf2`)
  - `whatsapp_service.py` — Indian mobile normalization, `wa.me` click-to-chat fallback, and Meta WhatsApp Business Cloud API (`requests`)
  - `revision_formatter.py` — Human-readable invoice edit history & legacy revision formatting
- **Frontend:** Server-rendered Jinja2 templates (`templates/*.html`) with Version 1 blue-and-white CSS (`static/style.css`) and vanilla JS (`static/app.js`).
- **Database:** Local SQLite (`instance/garage.db`) with `PRAGMA foreign_keys = ON` and `PRAGMA busy_timeout = 15000`.

## 2. Existing Database Schema (Verified)
- `settings` (`key`, `value`)
- `parts` (`id`, `part_no`, `name`, `brand`, `category`, `unit`, `purchase_price`, `sale_price`, `qty`, `min_qty`, `created_at`, `updated_at`)
- `customers` (`id`, `name`, `phone`, `address`, `whatsapp_consent`, `created_at`, `updated_at`)
- `purchases` (`id`, `purchase_no`, `purchase_date`, `supplier_name`, `supplier_phone`, `supplier_invoice_no`, `subtotal`, `notes`, `created_at`, `updated_at`)
- `purchase_items` (`id`, `purchase_id`, `part_id`, `part_no_snapshot`, `part_name_snapshot`, `qty`, `rate`, `amount`)
- `sales` (`id`, `invoice_no`, `sale_date`, `customer_id`, `customer_name`, `customer_phone`, `customer_address`, `subtotal`, `discount`, `advance`, `total`, `payment_mode`, `notes`, `created_at`, `updated_at`)
- `sale_items` (`id`, `sale_id`, `part_id`, `part_no_snapshot`, `part_name_snapshot`, `qty`, `rate`, `amount`)
- `services` (`id`, `invoice_no`, `job_card_no`, `service_date`, `customer_id`, `customer_name`, `customer_phone`, `vehicle_no`, `vehicle_model`, `last_km`, `parts_cost`, `service_cost`, `discount`, `advance`, `total`, `payment_mode`, `notes`, `created_at`, `updated_at`)
- `service_items` (`id`, `service_id`, `item_type`, `part_id`, `item_name`, `qty`, `rate`, `amount`)
- `stock_movements` (`id`, `movement_date`, `part_id`, `movement_type`, `reference_no`, `qty_change`, `qty_before`, `qty_after`, `note`)
- `invoice_revisions` (`id`, `entity_type`, `entity_id`, `invoice_no`, `revision_no`, `edited_at`, `changed_fields`, `previous_values`, `new_values`, `previous_total`, `updated_total`)
- `whatsapp_deliveries` (`id`, `entity_type`, `entity_id`, `invoice_no`, `recipient_phone`, `message_text`, `include_balance_due`, `use_template`, `template_name`, `media_id`, `wa_message_id`, `status`, `error_message`, `pdf_revision_no`, `created_at`, `updated_at`)

## 3. Existing Routes
- Dashboard & Health: `/`, `/health`
- Inventory: `/parts`, `/parts/new`, `/parts/<id>/edit`, `/api/parts/quick-create`, `/export/stock.csv`
- Purchases: `/purchases`, `/purchases/new`, `/purchases/<id>/edit`
- Sales: `/sales`, `/sales/new`, `/sales/<id>/edit`, `/sales/<id>/invoice`, `/sales/<id>/pdf`, `/sales/<id>/whatsapp/send`
- Services: `/services`, `/services/new`, `/services/<id>/edit`, `/services/<id>/invoice`, `/services/<id>/pdf`, `/services/<id>/whatsapp/send`
- Customers: `/customers`, `/customers/<id>`
- Reports & Movements: `/reports`, `/export/reports.csv`, `/stock/movements`
- Settings, Backups & Webhooks: `/settings`, `/backup/create`, `/backup/download/<filename>`, `/backup/restore`, `/webhooks/whatsapp`, `/whatsapp/deliveries/<id>/retry`

## 4. Current Dependency Versions & Test Baseline
- Python `3.10.11`, Flask `3.1.2`, fpdf2 `2.8.5`, requests `2.32.5`, pypdf `6.21.1`
- Baseline test run (`python3 -m unittest discover -s tests -v`): **29/29 passed**
- Pre-desktop backups created in `backups/`:
  - `garage_backup_pre_desktop_20261224_022449.sqlite3`
  - `source_backup_pre_desktop_20261224_022449.tar.gz`

## 5. Required Modifications
1. **Path Separation:** Split bundled read-only resources (`sys._MEIPASS` when frozen) from writable user data (`%LOCALAPPDATA%\SwarnaGowriAutoWorld\` on Windows).
2. **WSGI & Native Window:** Serve Flask via Waitress bound strictly to `127.0.0.1:<free_port>`, wrapped in PyWebView (Edge WebView2 on Windows) with a Windows named mutex single-instance guard.
3. **Schema Versioning:** Add `PRAGMA user_version` migration tracking without ever resetting existing data.
4. **First-Time Setup & Owner PIN:** Add first-run wizard (welcome, owner PIN hash + recovery code, shop details, invoice preferences, optional WhatsApp) and owner-PIN protection for sensitive settings.
5. **Owner-Managed WhatsApp & Secret Storage:** Store WhatsApp credentials in Windows Credential Manager (`keyring` with `WinVaultKeyring`), never in SQLite/backups/HTML/logs; add dedicated `Settings → WhatsApp Automation` page and Mode A (local-only statuses) vs Mode B (optional separate public webhook receiver package).
6. **Standalone Backup & Migration Utility:** Separate `SwarnaGowriBackupMigration.exe` supporting structured `.sgbackup` (ZIP + `manifest.json` + SHA-256 checksums + optional password encryption), integrity verification, safe restore, and migration from existing `garage.db`.
7. **Windows Packaging:** PyInstaller one-folder specs (`SwarnaGowriAutoWorld.spec`, `SwarnaGowriBackupMigration.spec`), NSIS installer (`installer/SwarnaGowriAutoWorld.nsi`) with WebView2 offline bootstrapper/check, and reproducible GitHub Actions Windows CI workflow.

## 6. Migration Risks & Mitigations
- **PyInstaller resource resolution:** Flask `template_folder` and `static_folder` must resolve via `desktop/paths.py` (`sys._MEIPASS` when frozen).
- **Database overwritten on upgrade:** Installer writes to `%LOCALAPPDATA%\Programs\SwarnaGowriAutoWorld`; database lives in `%LOCALAPPDATA%\SwarnaGowriAutoWorld\database\garage.db` and is never bundled in the installer.
- **False WhatsApp delivery claims:** Without a public HTTPS webhook receiver, local mode only reports up to `Accepted by WhatsApp` / `Awaiting delivery confirmation`.
- **Cross-platform build constraint:** Development host is macOS; Windows `.exe` binaries and NSIS installer must be built on a real Windows x64 machine or Windows CI runner.
