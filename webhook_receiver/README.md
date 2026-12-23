# Optional Mode B — Public WhatsApp Webhook Receiver

Deploy this small service **only if** you want genuine `Delivered` / `Read` / `Failed` status tracking from Meta WhatsApp Cloud API.

Without this service (Mode A), the desktop app works normally and accurately reports `Accepted by WhatsApp` / `Awaiting delivery confirmation`.

## Environment Variables
- `WHATSAPP_WEBHOOK_VERIFY_TOKEN`: Same verify token configured in Meta App Dashboard.
- `WHATSAPP_APP_SECRET`: Meta App Secret for `X-Hub-Signature-256` HMAC-SHA256 verification.
- `WEBHOOK_SYNC_TOKEN`: Bearer token used by your desktop app when clicking **Sync Webhook Statuses**.
- `WEBHOOK_DB_PATH`: Path to SQLite status store (default `webhook_statuses.db`).

## Run
```bash
pip install -r requirements.txt
gunicorn -w 2 -b 0.0.0.0:8080 app:app
```
Point Meta's webhook callback URL to `https://<your-domain>/webhooks/whatsapp` and enter `https://<your-domain>` in **Settings → WhatsApp Automation → Optional Mode B Webhook Receiver URL**.
