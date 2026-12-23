"""
Optional Owner-Hosted WhatsApp Webhook Receiver (Mode B).
Receives Meta Delivery/Read/Failed callbacks over HTTPS and lets the desktop app pull status updates.
Never stores customer names, invoices, or WhatsApp access tokens.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, jsonify, request

DB_FILE = Path(os.environ.get("WEBHOOK_DB_PATH", "webhook_statuses.db"))
VERIFY_TOKEN = os.environ.get("WHATSAPP_WEBHOOK_VERIFY_TOKEN", "").strip()
APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "").strip()
SYNC_TOKEN = os.environ.get("WEBHOOK_SYNC_TOKEN", "").strip()

STATUS_RANK = {"sent": 1, "delivered": 2, "read": 3, "failed": 0}

app = Flask(__name__)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_receiver_db() -> None:
    with _conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS delivery_statuses (
                wa_message_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                error_message TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )


def _verify_sig(raw_body: bytes, header: str) -> bool:
    if not APP_SECRET:
        return True
    if not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(APP_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip())


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/webhooks/whatsapp")
def verify_webhook():
    mode = request.args.get("hub.mode", "")
    token = request.args.get("hub.verify_token", "")
    challenge = request.args.get("hub.challenge", "")
    if mode == "subscribe" and VERIFY_TOKEN and hmac.compare_digest(VERIFY_TOKEN, token):
        return Response(challenge, status=200, mimetype="text/plain")
    return Response("Forbidden", status=403, mimetype="text/plain")


@app.post("/webhooks/whatsapp")
def receive_webhook():
    raw_body = request.get_data()
    if not _verify_sig(raw_body, request.headers.get("X-Hub-Signature-256", "")):
        return jsonify({"error": "Invalid signature"}), 403
    payload = request.get_json(silent=True) or {}
    now_s = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    processed = 0
    with _conn() as conn:
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                for st in value.get("statuses") or []:
                    msg_id = str(st.get("id") or "").strip()
                    raw_status = str(st.get("status") or "").strip().lower()
                    if not msg_id or raw_status not in STATUS_RANK:
                        continue
                    existing = conn.execute(
                        "SELECT status FROM delivery_statuses WHERE wa_message_id=?", (msg_id,)
                    ).fetchone()
                    if existing:
                        cur_status = existing["status"]
                        if raw_status != "failed" and STATUS_RANK[raw_status] <= STATUS_RANK.get(cur_status, 0):
                            continue
                        if raw_status == "failed" and cur_status in ("delivered", "read"):
                            continue
                    err_text = ""
                    if raw_status == "failed":
                        errs = st.get("errors") or []
                        if errs and isinstance(errs[0], dict):
                            err_text = str(errs[0].get("title") or errs[0].get("message") or "Delivery failed")
                    conn.execute(
                        """
                        INSERT INTO delivery_statuses(wa_message_id, status, error_message, updated_at)
                        VALUES(?,?,?,?)
                        ON CONFLICT(wa_message_id) DO UPDATE SET
                            status=excluded.status,
                            error_message=CASE WHEN excluded.error_message='' THEN delivery_statuses.error_message ELSE excluded.error_message END,
                            updated_at=excluded.updated_at
                        """,
                        (msg_id, raw_status, err_text, now_s),
                    )
                    processed += 1
    return jsonify({"ok": True, "processed": processed}), 200


@app.get("/statuses")
def list_statuses():
    if SYNC_TOKEN:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip(), SYNC_TOKEN):
            return jsonify({"error": "Unauthorized"}), 401
    with _conn() as conn:
        rows = conn.execute(
            "SELECT wa_message_id, status, error_message, updated_at FROM delivery_statuses ORDER BY updated_at DESC LIMIT 500"
        ).fetchall()
    return jsonify({"statuses": [dict(r) for r in rows]}), 200


init_receiver_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), debug=False)
