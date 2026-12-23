# SWARNA GOWRI AUTO WORLD — Garage Management System

A local-first garage and spare-parts management application for one shop computer. The app runs in a web browser but stores its working database on the computer. Billing and inventory operations do not require an internet connection.

## Included features

- Dashboard with daily sales, service revenue, purchases, stock value and low-stock alerts.
- Spare-parts master list with part number, name, brand, category, unit, purchase price, selling price, current stock and minimum stock.
- Part search across part number, name, brand and category.
- Purchase entry with supplier details and multiple line items. Saving a purchase increases stock automatically.
- Spare-parts sales invoices with customer details, discount and advance. Saving a sales bill deducts stock automatically and blocks quantities that exceed available stock.
- Vehicle service invoices with customer, mobile number, vehicle number, model, kilometre reading, spare parts and labour/service charges. Parts used in service are deducted automatically.
- Customer directory and sales/service history.
- Stock movement audit trail for opening stock, purchases, sales, service usage and manual adjustments.
- Date-filtered reports for sales, purchases and services, plus a current stock-balance report.
- CSV export for inventory and date-filtered reports.
- Print-friendly invoice pages. Use the browser's Print dialog and select **Save as PDF** to create a PDF bill.
- Daily local database backup while the app is being used, plus manual backup and an optional cloud-synced folder copy.

## Requirements

- macOS or Windows computer.
- Python 3.10 or newer. Python 3.12 is supported.
- A modern browser (Chrome, Safari, Edge or Firefox).
- Internet is required only for the first dependency installation and for an external cloud-sync client to upload backups. The actual garage application works offline after setup.

## Install and run on macOS

1. Extract the ZIP to a permanent folder, for example `Documents/SwarnaGowriGarage`.
2. Install Python 3.10+ if it is not already installed. During installation, make sure the Python launcher/command is available.
3. Double-click `setup_mac.command` once. It creates a private `.venv` folder and installs Flask.
4. Double-click `start_mac.command` whenever the shop needs the software.
5. The app opens at `http://127.0.0.1:5000`. Keep the Terminal window opened by the launcher running while using the software. Press `Ctrl+C` in that window to stop it.

If macOS blocks a `.command` file, right-click it and choose **Open**. If needed, approve it under **System Settings → Privacy & Security**.

## Install and run on Windows

1. Extract the ZIP to a permanent folder.
2. Install Python 3.10+ from python.org and enable the option to add Python to PATH (or install the Python launcher).
3. Double-click `setup_windows.bat` once.
4. Double-click `start_windows.bat` to launch the app in the browser.
5. Keep the black command window open while using the software. Close it with `Ctrl+C` or the window close button when finished.

## First-time setup in the app

1. Open **Shop & Backup Settings** and verify the business name, address and contact numbers printed on invoices.
2. Open **Spare Parts & Stock → Add spare part** and enter the shop's existing spare-parts catalogue. Enter the current physical quantity as the opening stock.
3. Set a minimum stock level for each part to enable low-stock alerts.
4. Start recording supplier deliveries under **Purchase Entry**. The application adds received quantities to inventory.
5. Use **Sales Billing** for counter sales and **Service Billing** for vehicle repair/service work.

The app starts with an empty inventory. It does not invent or preload product quantities, supplier balances or customer transactions.

## Automatic stock rules

- Opening stock is recorded when a new part is created with a quantity above zero.
- A saved purchase increases the selected part quantities and records a `PURCHASE` stock movement.
- A saved sales bill reduces the selected part quantities and records a `SALE` movement.
- A saved service bill reduces quantities of spare parts used and records a `SERVICE` movement. Labour charges do not change stock.
- Editing a part's current quantity creates a manual `ADJUSTMENT` movement.
- The system checks stock availability again on the server when saving a sales or service bill. A bill that would make stock negative is rejected.

## Backups: local + cloud-synced copy

### Local backup

The live database is stored at `instance/garage.db`. Snapshot backups are stored in the `backups` folder. The app creates one automatic snapshot per calendar day on the first page request that day. It also provides **Create backup now** in Settings. Up to 45 recent local snapshots are retained automatically.

Automatic backup occurs while the application is running and being used; it is not an operating-system background service. Keep the application open during shop hours.

### Cloud backup without an app subscription

The software can copy each new snapshot into a folder that is synchronized by a cloud-drive desktop client. This does not require the garage app to store cloud credentials.

1. Install and sign in to Google Drive for desktop (or another file-sync client) on the shop computer.
2. In the synced drive, create a folder such as `SwarnaGowriBackups`.
3. Find the folder's full local path on the computer.
   - On macOS, Google Drive folders are commonly under `~/Library/CloudStorage/`. The exact path depends on the account and Drive configuration.
   - On Windows, use the actual Google Drive drive letter or synced folder path shown in File Explorer.
4. In the app, open **Shop & Backup Settings** and paste that full path into **Cloud backup folder**. Save settings.
5. Create a backup manually to test the setup. Confirm that a `.sqlite3` file appears in the chosen folder and that the cloud client has synchronized it.

If the internet is disconnected, local backups continue to work. The cloud client can synchronize files when internet access returns. The cloud-synced folder is a backup copy, not a live multi-computer database. Your cloud account's available storage quota still applies.

**Important:** A backup contains customer names, phone numbers, vehicle details and business transactions. Protect access to the computer and cloud account. Periodically verify that backups exist and that the cloud client is synchronized.

## Invoice printing

Open a saved invoice from the Sales or Service list and click **Print / Save PDF**. In the browser print dialog, choose the local printer or **Save as PDF**. The invoice layout uses the blue-and-white visual style in the supplied reference image.

## Reports

- Daily/monthly/date-range sales and service reports.
- Purchase report by selected date range.
- Current stock balance and stock valuation at recorded purchase prices.
- CSV files can be opened in Excel or compatible spreadsheet software.

The report's stock balance is current stock at the time the report is viewed; it is not a historical stock snapshot for the selected date range.

## Data location and moving to another computer

The SQLite database and backups are inside the project folder. To move the system, stop the app first, copy the entire project folder including `instance/garage.db`, and then run setup on the new computer. Do not move or copy the live database while the application is writing to it. Keep a separate backup before migration.

This edition is configured for one computer and binds only to `127.0.0.1`; it is not exposed to other computers on the network.

## Important scope notes

- GST/tax fields, e-invoicing, barcode scanning, supplier payment ledgers, user roles and multi-computer synchronization are not included in this first version because the supplied requirements and invoice references did not specify their rules.
- The displayed invoice totals use the entered part rates, service charges, discount and advance. GST is not calculated automatically. Confirm applicable tax rules and invoice requirements with the shop's accountant before using these bills as GST tax invoices.
- Saved invoices and stock movements are retained as an audit history. This version does not provide invoice deletion or editing that could silently rewrite inventory history.
- The invoice number prefixes are `SAL-YYYY-####` for sales, and `INV-YYYY-####` with `JOB-YYYY-####` job cards for services. Purchase references use `PUR-YYYY-####`.

## Troubleshooting

- **Browser says site can't be reached:** Confirm the launcher command window is still open. Restart with the start script.
- **Port 5000 is busy:** Close the other local app using port 5000, or start with a different port. On macOS/Linux: `PORT=5001 .venv/bin/python app.py`; on Windows set `PORT=5001` in the command window before running the Python app.
- **Setup cannot download Flask:** Confirm internet is available during the one-time setup and rerun the setup script.
- **Cloud backup did not appear:** Check the exact folder path, permissions and whether the cloud-sync client is signed in. Local backup files remain in the project's `backups` folder.
- **Restore from a local backup:** Stop the application. Make a safety copy of the current `instance/garage.db`. Copy the chosen `garage_backup_*.sqlite3` file into `instance/` and rename it to `garage.db`. Then restart the app. Do not attempt a restore while the application is running.

## Project structure

```text
swarna_gowri_garage/
├── app.py
├── requirements.txt
├── setup_mac.command
├── start_mac.command
├── setup_windows.bat
├── start_windows.bat
├── templates/          # HTML pages and invoice layout
├── static/             # Offline-first CSS and JavaScript
├── instance/           # Local SQLite database (created at runtime)
├── backups/            # Local backup snapshots
└── tests/               # Basic application tests
```

## Version 1 usability update

This update deliberately keeps the original Version 1 blue-and-white application interface. It does not apply the rejected Version 2 redesign.

Recent usability changes:
- Removed the "LOCAL COMPUTER APP" label, the "Local mode" badge, and technical storage-status strips from regular working screens.
- Replaced the old multi-brand logo strip on Sales Billing and Service Billing forms with a motorcycle workshop photograph. The printed invoice remains intentionally clean and printer-friendly.
- Quantity and stock fields now use whole-number increments (step 1), and the server rejects fractional quantities. Price fields retain two-decimal precision.
- Added input limits and validation for customer names, supplier names, mobile numbers, part names and codes, vehicle registration numbers, vehicle models, odometer readings, stock quantities, and rupee amounts.
- Vehicle registration is required for service bills and is checked against common Indian registration formats (including Bharat-series format).
- Purchase Entry now lets staff create a new spare part directly from the part selector or the **New spare part** button. The new catalogue item is selected in the purchase row; its quantity is added to stock only when the purchase itself is saved.

## Updating an existing shop computer

1. First create a fresh backup from **Shop & Backup Settings**.
2. Stop the currently running application.
3. Extract this project into a temporary folder.
4. Copy the updated `app.py`, `templates/`, and `static/` folders into the existing project folder, replacing the old copies.
5. Keep the existing `.venv/`, `instance/garage.db`, and `backups/` folders. Do not replace or delete the database folder.
6. Start the app again and hard-refresh Chrome (`Cmd + Shift + R`).

The ZIP contains the program files and does not contain your shop's live database. The old `brand-background.webp` asset has been replaced by `workshop-bay.webp`.

## Input rules

- Indian mobile numbers: 10 digits starting with 6–9; `+91` may be entered as a prefix.
- Vehicle registration: common Indian number-plate formats, e.g. `KA16EX4663`.
- Last kilometre reading: whole number from 0 to 999999.
- Spare-part and stock quantities: whole numbers from 0 to 999999.
- Prices, discounts and advances: non-negative rupee amounts with up to 2 decimal places.
- Name fields reject numeric-only or unsupported-character entries. Catalogue labels permit letters, numbers and common punctuation because part names and supplier names may include model codes.
