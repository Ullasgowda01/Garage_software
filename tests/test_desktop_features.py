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
from desktop import instance_manager, launcher, paths, server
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

    def test_database_diagnostics_shared_path_and_corrupt_detection(self):
        # 1. Missing DB reports 'Not initialized' without creating an empty DB
        empty_root = self.root / "FreshInstall"
        fresh_layout = paths.ensure_data_layout(empty_root, create_dirs=False)
        diag_missing = bm_core.get_database_diagnostics(fresh_layout)
        self.assertEqual(diag_missing["status"], "Not initialized")
        self.assertFalse(diag_missing["exists"])
        self.assertFalse(fresh_layout["db_path"].exists())

        # 2. Corrupt DB reports 'Database integrity error'
        fresh_layout["db_dir"].mkdir(parents=True, exist_ok=True)
        fresh_layout["db_path"].write_bytes(b"corrupted bytes" * 20)
        diag_bad = bm_core.get_database_diagnostics(fresh_layout)
        self.assertEqual(diag_bad["status"], "Database integrity error")

        # 3. Main app and utility resolve identical DB_PATH and see saved customer
        self.assertEqual(garage.DB_PATH, self.layout["db_path"])
        with garage.db_conn() as conn:
            conn.execute(
                "INSERT INTO parts(part_no,name,qty,min_qty,purchase_price,sale_price,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                ("SP99", "Cable", 5, 1, 50, 90, "2026-12-27 00:00:00", "2026-12-27 00:00:00"),
            )
            pid = conn.execute("SELECT id FROM parts WHERE part_no='SP99'").fetchone()[0]
        self.client.post("/sales/new", data={
            "customer_name": "Tharun Kumar", "customer_phone": "9888877766",
            "sale_date": "2026-12-27", "part_id": str(pid), "qty": "1", "rate": "90",
        })
        diag_ok = bm_core.get_database_diagnostics(self.layout)
        self.assertEqual(diag_ok["status"], "Initialized")
        self.assertEqual(diag_ok["integrity"], "ok")
        self.assertEqual(diag_ok["record_counts"]["customers"], 1)
        self.assertEqual(diag_ok["record_counts"]["sales"], 1)

        # 4. Default backup filename & location
        def_path = bm_core.default_backup_path(self.layout)
        self.assertEqual(def_path.parent, self.layout["backups_root"])
        self.assertTrue(def_path.name.startswith("SwarnaGowri_Backup_"))
        self.assertTrue(def_path.name.endswith(".sgbackup"))

    def test_desktop_bridge_save_as_csv_pdf_and_cancel(self):
        # Seed a part, sale, and service
        with garage.db_conn() as conn:
            conn.execute(
                "INSERT INTO parts(part_no,name,qty,min_qty,purchase_price,sale_price,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                ("DL01", "Filter", 10, 2, 100, 150, "2026-12-27 00:00:00", "2026-12-27 00:00:00"),
            )
            pid = conn.execute("SELECT id FROM parts WHERE part_no='DL01'").fetchone()[0]
        self.client.post("/sales/new", data={
            "customer_name": "Buyer", "customer_phone": "9888811122",
            "sale_date": "2026-12-27", "part_id": str(pid), "qty": "1", "rate": "150",
        })
        self.client.post("/services/new", data={
            "customer_name": "Rider", "customer_phone": "9888811133",
            "vehicle_no": "KA16EX1111", "vehicle_model": "Shine", "last_km": "5000",
            "service_date": "2026-12-27", "labour_name": "Wash", "labour_amount": "100",
        })
        with garage.db_conn() as conn:
            sale_id = conn.execute("SELECT id FROM sales LIMIT 1").fetchone()[0]
            svc_id = conn.execute("SELECT id FROM services LIMIT 1").fetchone()[0]

        srv = server.LocalWaitressServer(garage.app, port=0)
        srv.start()
        try:
            self.assertTrue(srv.wait_until_healthy(timeout_seconds=10.0))
            import logging
            bridge = launcher.DesktopBridge(srv.base_url, self.layout["exports_dir"], logging.getLogger("test"))
            fake_window = MagicMock()
            bridge.attach_window(fake_window)

            # 1. Save Stock CSV
            stock_dest = self.root / "SwarnaGowri_Stock_Report.csv"
            fake_window.create_file_dialog.return_value = [str(stock_dest)]
            res_csv = bridge.save_export("/export/stock.csv", "SwarnaGowri_Stock_Report.csv", "csv")
            self.assertTrue(res_csv["ok"])
            self.assertTrue(stock_dest.is_file())
            self.assertIn("DL01", stock_dest.read_text(encoding="utf-8-sig"))

            # 2. Save Reports CSV
            rep_dest = self.root / "SwarnaGowri_Reports.csv"
            fake_window.create_file_dialog.return_value = [str(rep_dest)]
            res_rep = bridge.save_export("/export/reports.csv?from=2026-12-01&to=2026-12-31", "SwarnaGowri_Reports.csv", "csv")
            self.assertTrue(res_rep["ok"])
            self.assertIn("Buyer", rep_dest.read_text(encoding="utf-8-sig"))

            # 3. Save Sales & Service PDFs
            sale_pdf = self.root / "SAL.pdf"
            fake_window.create_file_dialog.return_value = [str(sale_pdf)]
            self.assertTrue(bridge.save_export(f"/sales/{sale_id}/pdf", "SAL.pdf", "pdf")["ok"])
            self.assertTrue(sale_pdf.read_bytes().startswith(b"%PDF-"))

            svc_pdf = self.root / "SVC.pdf"
            fake_window.create_file_dialog.return_value = [str(svc_pdf)]
            self.assertTrue(bridge.save_export(f"/services/{svc_id}/pdf", "SVC.pdf", "pdf")["ok"])
            self.assertTrue(svc_pdf.read_bytes().startswith(b"%PDF-"))

            # 4. Cancel Save As -> cancelled=True, ok=False
            fake_window.create_file_dialog.return_value = None
            res_cancel = bridge.save_export("/export/stock.csv", "Cancel.csv", "csv")
            self.assertFalse(res_cancel["ok"])
            self.assertTrue(res_cancel["cancelled"])

            # 5. Reject external/invalid URL paths
            res_bad = bridge.save_export("//evil.example/a", "evil.csv", "csv")
            self.assertFalse(res_bad["ok"])
        finally:
            srv.stop()

    def test_help_guide_page_loads(self):
        resp = self.client.get("/help")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Getting Started &amp; Data Protection", resp.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
