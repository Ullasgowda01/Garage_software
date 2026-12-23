"""Tests for Windows desktop architecture, setup wizard, PIN, keyring, backup/migration utility, and Mode B webhook."""
import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import app as garage
import owner_auth
import secrets_store
from backup_migration import core as bm_core
from desktop import instance_manager, paths, server
from version import SCHEMA_VERSION
from webhook_receiver import app as wh_receiver


class DesktopArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp_dir.name)
        cls.data_dir = cls.root / "SwarnaGowriAutoWorld"
        os.environ["SWARNA_GOWRI_DATA_DIR"] = str(cls.data_dir)
        cls.layout = paths.ensure_data_layout(cls.data_dir)

        garage.DB_PATH = cls.layout["db_path"]
        garage.BACKUP_DIR = cls.layout["backups_dir"]
        garage.PDF_DIR = cls.layout["invoices_dir"]
        garage.EXPORTS_DIR = cls.layout["exports_dir"]
        garage.LOGS_DIR = cls.layout["logs_dir"]
        garage.init_db()
        secrets_store.enable_test_memory_vault(True)
        cls.client = garage.app.test_client()

    @classmethod
    def tearDownClass(cls):
        secrets_store.enable_test_memory_vault(False)
        os.environ.pop("SWARNA_GOWRI_DATA_DIR", None)
        cls.temp_dir.cleanup()

    def setUp(self):
        secrets_store.clear_all_whatsapp_secrets()
        with garage.db_conn() as conn:
            for tbl in ["whatsapp_deliveries", "invoice_revisions", "stock_movements", "service_items", "services",
                        "sale_items", "sales", "purchase_items", "purchases", "customers", "parts"]:
                conn.execute(f"DELETE FROM {tbl}")
            conn.execute("UPDATE settings SET value='' WHERE key IN ('owner_pin_hash', 'owner_recovery_hash', 'whatsapp_webhook_receiver_url', 'whatsapp_webhook_sync_token')")
            conn.execute("UPDATE settings SET value='1' WHERE key='setup_completed'")

    def test_paths_and_schema_version(self):
        for key in ("db_dir", "backups_dir", "invoices_dir", "sales_invoices_dir", "service_invoices_dir", "exports_dir", "logs_dir"):
            self.assertTrue(self.layout[key].is_dir(), f"Missing {key}")
        with garage.db_conn() as conn:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(ver, SCHEMA_VERSION)

    def test_single_instance_guard_blocks_duplicate(self):
        g1 = instance_manager.SingleInstanceGuard(lock_dir=self.layout["logs_dir"])
        g2 = instance_manager.SingleInstanceGuard(lock_dir=self.layout["logs_dir"])
        self.assertTrue(g1.acquire())
        self.assertFalse(g2.acquire())
        g1.release()
        self.assertTrue(g2.acquire())
        g2.release()

    def test_waitress_server_binds_loopback_and_serves_health(self):
        srv = server.LocalWaitressServer(garage.app, port=0)
        self.assertTrue(srv.base_url.startswith("http://127.0.0.1:"))
        srv.start()
        try:
            self.assertTrue(srv.wait_until_healthy(timeout_seconds=10.0))
        finally:
            srv.stop()

    def test_setup_wizard_pin_unlock_and_offline_recovery(self):
        with garage.db_conn() as conn:
            conn.execute("UPDATE settings SET value='0' WHERE key='setup_completed'")
        garage.app.config["TESTING"] = False
        try:
            # Dashboard redirects to /setup when setup_completed == 0
            r = self.client.get("/")
            self.assertEqual(r.status_code, 302)
            self.assertIn("/setup", r.location)

            r_post = self.client.post("/setup", data={
                "owner_pin": "4321",
                "owner_pin_confirm": "4321",
                "shop_name": "SWARNA GOWRI AUTO WORLD",
                "owner_name": "Suprith MS",
                "primary_phone": "9740705685",
                "shop_address": "Belagur",
                "business_type": "Multi Brand Dealer",
                "invoice_footer_note": "Thank you",
            })
            self.assertEqual(r_post.status_code, 200)
            html = r_post.get_data(as_text=True)
            self.assertIn("OFFLINE PIN RECOVERY CODE", html)

            # Extract recovery code
            import re
            m = re.search(r"<strong>([A-F0-9-]+)</strong>", html)
            self.assertIsNotNone(m)
            rec_code = m.group(1)

            # Lock owner settings -> /settings redirects to /owner/unlock
            self.client.post("/owner/lock")
            locked = self.client.get("/settings")
            self.assertEqual(locked.status_code, 302)
            self.assertIn("/owner/unlock", locked.location)

            # Recover PIN offline
            rec_resp = self.client.post("/owner/recover", data={
                "recovery_code": rec_code,
                "new_pin": "5678",
                "confirm_pin": "5678",
            }, follow_redirects=True)
            self.assertIn("Owner PIN reset successfully", rec_resp.get_data(as_text=True))
            self.assertTrue(owner_auth.verify_pin("5678", garage.get_setting("owner_pin_hash", "")))
        finally:
            garage.app.config["TESTING"] = True

    def test_whatsapp_automation_page_and_secret_isolation(self):
        resp = self.client.post("/settings/whatsapp", data={
            "action": "save_all",
            "whatsapp_access_token": "SECRET-OWNER-TOKEN-999",
            "whatsapp_phone_number_id": "1122334455",
            "whatsapp_api_version": "v21.0",
            "whatsapp_auto_send": "1",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Saved in Credential Manager", html)
        self.assertNotIn("SECRET-OWNER-TOKEN-999", html)

        # Ensure token is NOT in SQLite
        with garage.db_conn() as conn:
            all_settings = json.dumps([dict(r) for r in conn.execute("SELECT * FROM settings").fetchall()])
            self.assertNotIn("SECRET-OWNER-TOKEN-999", all_settings)

        # Test connection (mocked)
        ok_get = MagicMock(ok=True, status_code=200)
        ok_get.json.return_value = {"id": "1122334455", "display_phone_number": "+91 99999 00000", "verified_name": "Swarna Gowri"}
        with patch("whatsapp_service.requests.get", return_value=ok_get):
            t_resp = self.client.post("/settings/whatsapp/test", follow_redirects=True)
            self.assertIn("API connection verified", t_resp.get_data(as_text=True))

        # Remove credentials
        self.client.post("/settings/whatsapp", data={"action": "remove_credentials"})
        self.assertEqual(secrets_store.get_secret("WHATSAPP_ACCESS_TOKEN"), "")

    def test_structured_backup_verify_restore_and_migration(self):
        # Seed sample data + sensitive PIN hash
        with garage.db_conn() as conn:
            conn.execute("UPDATE settings SET value=? WHERE key='owner_pin_hash'", (owner_auth.hash_pin("1234"),))
            conn.execute(
                "INSERT INTO parts(part_no,name,qty,min_qty,purchase_price,sale_price,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                ("BM01", "Spark Plug", 10, 2, 80, 120, "2026-12-24 00:00:00", "2026-12-24 00:00:00"),
            )
            part_id = conn.execute("SELECT id FROM parts WHERE part_no='BM01'").fetchone()[0]
            conn.execute(
                "INSERT INTO stock_movements(movement_date,part_id,movement_type,reference_no,qty_change,qty_before,qty_after,note) VALUES(?,?,?,?,?,?,?,?)",
                ("2026-12-24", part_id, "OPENING", "OPENING", 10, 0, 10, "Opening"),
            )

        archive_path = self.root / "test_backup.sgbackup"
        manifest = bm_core.create_structured_backup(self.layout, archive_path, password="ShopPassword123")
        self.assertEqual(manifest["record_counts"]["parts"], 1)

        info = bm_core.inspect_and_verify_backup(archive_path, password="ShopPassword123")
        self.assertTrue(info["valid"])
        self.assertEqual(info["integrity"], "ok")

        # Verify PIN hash was scrubbed from the backup DB
        with tempfile.TemporaryDirectory() as ext_s:
            with bm_core._open_zip_read(archive_path, password="ShopPassword123") as zf:
                zf.extractall(ext_s)
            bconn = sqlite3.connect(Path(ext_s) / "database" / "garage.db")
            pin_rows = bconn.execute("SELECT value FROM settings WHERE key='owner_pin_hash'").fetchall()
            bconn.close()
            self.assertEqual(pin_rows, [])

        # Restore into a fresh temp layout
        target_root = self.root / "RestoredTarget"
        target_layout = paths.ensure_data_layout(target_root)
        res = bm_core.restore_structured_backup(archive_path, target_layout, password="ShopPassword123", confirm=True)
        self.assertTrue(res["restored"])
        self.assertEqual(res["record_counts"]["parts"], 1)

        # Migrate legacy DB into another fresh target
        mig_root = self.root / "MigratedTarget"
        mig_layout = paths.ensure_data_layout(mig_root)
        mig_res = bm_core.migrate_existing_database(self.layout["db_path"], mig_layout, confirm=True)
        self.assertTrue(mig_res["migrated"])
        self.assertEqual(mig_res["migrated_counts"]["parts"], 1)
        self.assertEqual(mig_res["stock_mismatches"], [])

    def test_optional_mode_b_webhook_receiver_and_sync(self):
        wh_receiver.DB_FILE = self.root / "wh_receiver.db"
        wh_receiver.VERIFY_TOKEN = "wh-verify-123"
        wh_receiver.APP_SECRET = "wh-secret-456"
        wh_receiver.SYNC_TOKEN = "sync-tok-789"
        wh_receiver.init_receiver_db()
        wh_client = wh_receiver.app.test_client()

        # Seed a desktop delivery awaiting confirmation
        with garage.db_conn() as conn:
            conn.execute(
                "INSERT INTO whatsapp_deliveries(entity_type,entity_id,invoice_no,recipient_phone,wa_message_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                ("sales", 1, "SAL-2026-0001", "+919888888888", "wamid.MODEB1", "Accepted by WhatsApp", "2026-12-24 00:00:00", "2026-12-24 00:00:00"),
            )

        body = json.dumps({
            "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.MODEB1", "status": "delivered"}]}}]}]
        }).encode()
        sig = "sha256=" + hmac.new(b"wh-secret-456", body, hashlib.sha256).hexdigest()
        self.assertEqual(wh_client.post("/webhooks/whatsapp", data=body, content_type="application/json", headers={"X-Hub-Signature-256": "sha256=bad"}).status_code, 403)
        self.assertEqual(wh_client.post("/webhooks/whatsapp", data=body, content_type="application/json", headers={"X-Hub-Signature-256": sig}).status_code, 200)

        # Pull statuses into desktop app via mocked requests.get
        statuses_payload = wh_client.get("/statuses", headers={"Authorization": "Bearer sync-tok-789"}).get_json()
        garage.set_setting("whatsapp_webhook_receiver_url", "https://owner-webhook.example")
        garage.set_setting("whatsapp_webhook_sync_token", "sync-tok-789")
        mock_resp = MagicMock(ok=True, status_code=200)
        mock_resp.json.return_value = statuses_payload
        with patch("requests.get", return_value=mock_resp):
            sync_r = self.client.post("/api/whatsapp/sync-webhook-statuses", follow_redirects=True)
            self.assertIn("Synced 1 delivery status update", sync_r.get_data(as_text=True))
        with garage.db_conn() as conn:
            st = conn.execute("SELECT status FROM whatsapp_deliveries WHERE wa_message_id='wamid.MODEB1'").fetchone()[0]
            self.assertEqual(st, "Delivered")


if __name__ == "__main__":
    unittest.main()
