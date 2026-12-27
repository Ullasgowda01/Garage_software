"""Small integration tests. Run with: python -m unittest discover -s tests"""
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

from pypdf import PdfReader

import app as garage
import whatsapp_service as wa_svc


class GarageWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        root = Path(cls.temp_dir.name)
        garage.DB_PATH = root / "test_garage.db"
        garage.BACKUP_DIR = root / "backups"
        garage.PDF_DIR = root / "invoices"
        garage.BACKUP_DIR.mkdir(exist_ok=True)
        garage.PDF_DIR.mkdir(exist_ok=True)
        garage.init_db()
        garage.app.config.update(TESTING=True)
        cls.client = garage.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def setUp(self):
        with garage.db_conn() as conn:
            for table in ["whatsapp_deliveries", "invoice_revisions", "stock_movements", "service_items", "services", "sale_items", "sales",
                          "purchase_items", "purchases", "customers", "parts"]:
                conn.execute(f"DELETE FROM {table}")
            conn.execute("UPDATE settings SET value='' WHERE key='last_auto_backup_date'")
            conn.execute("UPDATE settings SET value='0' WHERE key IN ('whatsapp_auto_send', 'whatsapp_include_balance_default')")
            conn.execute("UPDATE settings SET value='' WHERE key='whatsapp_template_name'")
        for f in garage.BACKUP_DIR.glob("*.sqlite3"):
            f.unlink()
        for f in garage.PDF_DIR.glob("*.pdf"):
            f.unlink()

    def add_part(self):
        response = self.client.post("/parts/new", data={
            "part_no": "OIL001", "name": "ENGINE OIL", "brand": "Honda",
            "category": "Engine", "unit": "bottle", "purchase_price": "300",
            "sale_price": "400", "qty": "5", "min_qty": "2",
        })
        self.assertEqual(response.status_code, 302)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM parts WHERE part_no='OIL001'").fetchone()

    def test_purchase_sales_and_service_update_stock(self):
        part = self.add_part()
        self.client.post("/purchases/new", data={
            "supplier_name": "Test Supplier", "supplier_phone": "9000000000",
            "supplier_invoice_no": "SUP-1", "purchase_date": "2026-12-21",
            "part_id": str(part["id"]), "qty": "10", "rate": "310",
        })
        with garage.db_conn() as conn:
            self.assertAlmostEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 15)

        response = self.client.post("/sales/new", data={
            "customer_name": "Test Customer", "customer_phone": "9888888888",
            "sale_date": "2026-12-21", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "2", "rate": "400",
        })
        self.assertEqual(response.status_code, 302)
        with garage.db_conn() as conn:
            self.assertAlmostEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 13)

        response = self.client.post("/services/new", data={
            "customer_name": "Test Customer", "customer_phone": "9888888888",
            "vehicle_no": "KA16EX4663", "vehicle_model": "SP SHINE 125", "last_km": "12000",
            "service_date": "2026-12-21", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_part_id": str(part["id"]), "part_qty": "1", "part_rate": "400",
            "labour_name": "OIL CHANGE", "labour_amount": "100",
        })
        self.assertEqual(response.status_code, 302)
        with garage.db_conn() as conn:
            self.assertAlmostEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 12)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0], 4)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM services").fetchone()[0], 1)

    def test_sale_cannot_make_stock_negative(self):
        part = self.add_part()
        self.client.post("/sales/new", data={
            "customer_name": "Test Customer", "sale_date": "2026-12-21",
            "part_id": str(part["id"]), "qty": "6", "rate": "400",
        })
        with garage.db_conn() as conn:
            self.assertAlmostEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 5)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)

    def test_dashboard_and_reports_load(self):
        self.add_part()
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/reports").status_code, 200)
        self.assertEqual(self.client.get("/stock/movements").status_code, 200)


    def test_fractional_quantity_is_rejected(self):
        part = self.add_part()
        response = self.client.post("/sales/new", data={
            "customer_name": "Test Customer", "customer_phone": "9888888888",
            "sale_date": "2026-12-21", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "1.5", "rate": "400",
        })
        self.assertEqual(response.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 5)

    def test_invalid_mobile_is_rejected(self):
        part = self.add_part()
        response = self.client.post("/sales/new", data={
            "customer_name": "Test Customer", "customer_phone": "12345",
            "sale_date": "2026-12-21", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "1", "rate": "400",
        })
        self.assertEqual(response.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)

    def test_invalid_vehicle_registration_is_rejected(self):
        response = self.client.post("/services/new", data={
            "customer_name": "Test Customer", "customer_phone": "9888888888",
            "vehicle_no": "12345", "vehicle_model": "SP SHINE 125", "last_km": "12000",
            "service_date": "2026-12-21", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "labour_name": "OIL CHANGE", "labour_amount": "100",
        })
        self.assertEqual(response.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM services").fetchone()[0], 0)

    def test_quick_add_part_can_be_received_in_same_purchase(self):
        response = self.client.post("/api/parts/quick-create", json={
            "part_no": "BRK001", "name": "Brake Shoe", "brand": "Honda",
            "category": "Brake", "unit": "pcs", "purchase_price": "120.00", "sale_price": "180.00",
        })
        self.assertEqual(response.status_code, 201)
        created = response.get_json()
        self.assertEqual(created["qty"], 0)
        response = self.client.post("/purchases/new", data={
            "supplier_name": "Test Supplier", "supplier_phone": "9000000000",
            "supplier_invoice_no": "SUP-2", "purchase_date": "2026-12-21",
            "part_id": str(created["id"]), "qty": "4", "rate": "120.00",
        })
        self.assertEqual(response.status_code, 302)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (created["id"],)).fetchone()[0], 4)

    def test_backup_file_is_created(self):
        self.add_part()
        backup = garage.make_backup()
        self.assertTrue(backup.exists())
        self.assertGreater(backup.stat().st_size, 0)

    def _extract_pdf_text(self, pdf_bytes: bytes) -> str:
        tmp = garage.PDF_DIR / "_test_read.pdf"
        tmp.write_bytes(pdf_bytes)
        reader = PdfReader(str(tmp))
        return "\n".join(page.extract_text() or "" for page in reader.pages)

    def test_1_whatsapp_sharing_and_pdf_download(self):
        part = self.add_part()
        resp = self.client.post("/services/new", data={
            "customer_name": "Ramesh Kumar", "customer_phone": "9888888888",
            "vehicle_no": "KA16EX4663", "vehicle_model": "SP SHINE 125", "last_km": "12500",
            "service_date": "2026-12-23", "payment_mode": "Cash", "discount": "50", "advance": "100",
            "part_part_id": str(part["id"]), "part_qty": "1", "part_rate": "400",
            "labour_name": "OIL CHANGE", "labour_amount": "150",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Share on WhatsApp", html)
        self.assertIn("Send Invoice PDF", html)
        self.assertIn("data-wa-manual-prepare", html)
        self.assertNotIn("WhatsApp Sent", html)

        with garage.db_conn() as conn:
            svc = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIn(svc["invoice_no"], html)
        self.assertIn("500.00", html)
        self.assertNotIn("&#x20;", html)
        self.assertNotIn("\\nHello", html)

        manual_resp = self.client.post(f"/services/{svc['id']}/whatsapp/prepare-manual", json={})
        self.assertEqual(manual_resp.status_code, 200)
        manual_data = manual_resp.get_json()
        self.assertTrue(manual_data["ok"])
        self.assertIn("https://wa.me/919888888888?text=", manual_data["wa_url"])
        decoded_wa = unquote(manual_data["wa_url"])
        self.assertIn(svc["invoice_no"], decoded_wa)
        self.assertIn("500.00", decoded_wa)
        self.assertTrue(Path(manual_data["pdf_path"]).exists())

        pdf_resp = self.client.get(f"/services/{svc['id']}/pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp.mimetype, "application/pdf")
        self.assertTrue(pdf_resp.data.startswith(b"%PDF-"))
        pdf_text = self._extract_pdf_text(pdf_resp.data)
        self.assertIn(svc["invoice_no"], pdf_text)
        self.assertIn("Ramesh Kumar", pdf_text)
        self.assertIn("KA16EX4663", pdf_text)
        pdf_resp.close()

    def test_2_sales_invoice_edit_updates_stock_once_and_regenerates_pdf(self):
        part = self.add_part()  # qty = 5
        self.client.post("/sales/new", data={
            "customer_name": "Suresh", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "2", "rate": "400",
        })
        with garage.db_conn() as conn:
            sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 3)

        resp = self.client.post(f"/sales/{sale['id']}/edit", data={
            "customer_name": "Suresh", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "UPI", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "3", "rate": "400",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Invoice updated successfully", resp.get_data(as_text=True))

        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 2)
            updated_sale = conn.execute("SELECT * FROM sales WHERE id=?", (sale["id"],)).fetchone()
            self.assertEqual(updated_sale["invoice_no"], sale["invoice_no"])
            self.assertEqual(updated_sale["total"], 1200.0)

        pdf_resp = self.client.get(f"/sales/{sale['id']}/pdf")
        pdf_text = self._extract_pdf_text(pdf_resp.data)
        self.assertIn("1,200.00", pdf_text)
        self.assertIn("3", pdf_text)
        pdf_resp.close()

    def test_3_service_invoice_edit_updates_vehicle_parts_labour_and_discount(self):
        part = self.add_part()  # qty = 5
        self.client.post("/services/new", data={
            "customer_name": "Mahesh", "customer_phone": "9777777777",
            "vehicle_no": "KA16EX4663", "vehicle_model": "SP SHINE 125", "last_km": "10000",
            "service_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_part_id": str(part["id"]), "part_qty": "1", "part_rate": "400",
            "labour_name": "GENERAL SERVICE", "labour_amount": "200",
        })
        with garage.db_conn() as conn:
            svc = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 4)

        resp = self.client.post(f"/services/{svc['id']}/edit", data={
            "customer_name": "Mahesh", "customer_phone": "9777777777",
            "vehicle_no": "KA16AB9999", "vehicle_model": "ACTIVA 6G", "last_km": "10500",
            "service_date": "2026-12-23", "payment_mode": "Cash", "discount": "100", "advance": "200",
            "part_part_id": str(part["id"]), "part_qty": "2", "part_rate": "400",
            "labour_name": "FULL SERVICE", "labour_amount": "350",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 3)
            updated = conn.execute("SELECT * FROM services WHERE id=?", (svc["id"],)).fetchone()
            self.assertEqual(updated["invoice_no"], svc["invoice_no"])
            self.assertEqual(updated["job_card_no"], svc["job_card_no"])
            self.assertEqual(updated["vehicle_no"], "KA16AB9999")
            self.assertEqual(updated["parts_cost"], 800.0)
            self.assertEqual(updated["service_cost"], 350.0)
            self.assertEqual(updated["total"], 1050.0)

    def test_4_purchase_edit_adjusts_stock_by_difference(self):
        part = self.add_part()  # qty = 5
        self.client.post("/purchases/new", data={
            "supplier_name": "Apex Spares", "supplier_phone": "9000000000",
            "supplier_invoice_no": "INV-100", "purchase_date": "2026-12-23",
            "part_id": str(part["id"]), "qty": "10", "rate": "300",
        })
        with garage.db_conn() as conn:
            pur = conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 15)

        resp = self.client.post(f"/purchases/{pur['id']}/edit", data={
            "supplier_name": "Apex Spares", "supplier_phone": "9000000000",
            "supplier_invoice_no": "INV-100-REV", "purchase_date": "2026-12-23",
            "part_id": str(part["id"]), "qty": "15", "rate": "320",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 20)
            updated_pur = conn.execute("SELECT * FROM purchases WHERE id=?", (pur["id"],)).fetchone()
            self.assertEqual(updated_pur["purchase_no"], pur["purchase_no"])
            self.assertEqual(updated_pur["supplier_invoice_no"], "INV-100-REV")
            self.assertEqual(updated_pur["subtotal"], 4800.0)

    def test_5_edit_history_records_multiple_revisions(self):
        part = self.add_part()  # qty = 5
        self.client.post("/sales/new", data={
            "customer_name": "Kiran", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "1", "rate": "400",
        })
        with garage.db_conn() as conn:
            sale_id = conn.execute("SELECT id FROM sales ORDER BY id DESC LIMIT 1").fetchone()[0]

        self.client.post(f"/sales/{sale_id}/edit", data={
            "customer_name": "Kiran", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "UPI", "discount": "20", "advance": "0",
            "part_id": str(part["id"]), "qty": "2", "rate": "400",
        })
        resp = self.client.post(f"/sales/{sale_id}/edit", data={
            "customer_name": "Kiran Kumar", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "Card", "discount": "50", "advance": "100",
            "part_id": str(part["id"]), "qty": "2", "rate": "400",
        }, follow_redirects=True)
        html = resp.get_data(as_text=True)
        self.assertIn("REVISION 1", html)
        self.assertIn("REVISION 2", html)
        self.assertNotIn("items_or_amounts", html)
        with garage.db_conn() as conn:
            revs = conn.execute("SELECT * FROM invoice_revisions WHERE entity_type='sales' AND entity_id=? ORDER BY revision_no", (sale_id,)).fetchall()
            self.assertEqual(len(revs), 2)
            self.assertEqual(revs[0]["previous_total"], 400.0)
            self.assertEqual(revs[0]["updated_total"], 780.0)
            self.assertEqual(revs[1]["previous_total"], 780.0)
            self.assertEqual(revs[1]["updated_total"], 750.0)

    def test_7_whatsapp_message_formatting_and_balance_due_toggle(self):
        bill = {
            "customer_name": "ullas",
            "customer_phone": "9888888888",
            "invoice_no": "INV-2026-0002",
            "service_date": "2026-12-23",
            "vehicle_no": "KA12B1234",
            "total": 1700.0,
            "advance": 1000.0,
        }
        msg_default = wa_svc.build_whatsapp_message("service", bill, "SWARNA GOWRI AUTO WORLD")
        self.assertIn("Hello Ullas,\n\nThank you for choosing SWARNA GOWRI AUTO WORLD!", msg_default)
        self.assertIn("Date: 23 December 2026", msg_default)
        self.assertIn("Vehicle Number: KA12B1234", msg_default)
        self.assertIn("Invoice Total: ₹1,700.00", msg_default)
        self.assertNotIn("Balance Due", msg_default)
        self.assertNotIn("\\", msg_default)
        self.assertNotIn("&#x20;", msg_default)

        msg_with_bal = wa_svc.build_whatsapp_message(
            "service", bill, "SWARNA GOWRI AUTO WORLD", include_balance_due=True
        )
        self.assertIn("Balance Due: ₹700.00", msg_with_bal)

    def test_8_whatsapp_cloud_api_upload_send_webhook_and_retry(self):
        part = self.add_part()
        self.client.post("/services/new", data={
            "customer_name": "Ullas", "customer_phone": "9888888888",
            "vehicle_no": "KA12B1234", "vehicle_model": "ACTIVA 6G", "last_km": "5000",
            "service_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "1000",
            "part_part_id": str(part["id"]), "part_qty": "2", "part_rate": "600",
            "labour_name": "SERVICE", "labour_amount": "500",
            "whatsapp_consent": "1",
        })
        with garage.db_conn() as conn:
            svc = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()

        env = {
            "WHATSAPP_ACCESS_TOKEN": "test-secret-token",
            "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
            "WHATSAPP_WEBHOOK_VERIFY_TOKEN": "verify-abc",
            "WHATSAPP_APP_SECRET": "app-secret-xyz",
        }
        # First attempt fails so we can test Retry
        fail_resp = MagicMock(ok=False, status_code=500)
        fail_resp.json.return_value = {"error": {"message": "Temporary outage", "code": 2}}

        with patch.dict(os.environ, env, clear=False), patch("whatsapp_service.requests.post", return_value=fail_resp):
            resp = self.client.post(f"/services/{svc['id']}/whatsapp/send", data={
                "message_text": "Hello Ullas,\n\nInvoice ready.",
                "whatsapp_consent": "1",
            }, follow_redirects=True)
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn("Failed", html)
            self.assertIn("Retry", html)
            self.assertNotIn("test-secret-token", html)

        with garage.db_conn() as conn:
            failed_delivery = conn.execute("SELECT * FROM whatsapp_deliveries ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(failed_delivery["status"], "Failed")

        # Now retry succeeds: upload returns media_id, messages returns wa_message_id
        media_resp = MagicMock(ok=True, status_code=200)
        media_resp.json.return_value = {"id": "media_999"}
        msg_resp = MagicMock(ok=True, status_code=200)
        msg_resp.json.return_value = {"messages": [{"id": "wamid.TEST123"}]}

        with patch.dict(os.environ, env, clear=False), patch("whatsapp_service.requests.post", side_effect=[media_resp, msg_resp]) as mock_post:
            resp = self.client.post(f"/whatsapp/deliveries/{failed_delivery['id']}/retry", follow_redirects=True)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(mock_post.call_count, 2)
            # First call uploads PDF media
            self.assertIn("/media", mock_post.call_args_list[0].args[0])
            self.assertIn("file", mock_post.call_args_list[0].kwargs["files"])
            # Second call sends document referencing media_id
            sent_json = mock_post.call_args_list[1].kwargs["json"]
            self.assertEqual(sent_json["type"], "document")
            self.assertEqual(sent_json["document"]["id"], "media_999")
            self.assertEqual(sent_json["to"], "919888888888")

        # Webhook verification & status update (Sent -> Delivered -> Read)
        with patch.dict(os.environ, env, clear=False):
            verify = self.client.get("/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=verify-abc&hub.challenge=CHAL123")
            self.assertEqual(verify.status_code, 200)
            self.assertEqual(verify.get_data(as_text=True), "CHAL123")

            bad_verify = self.client.get("/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=CHAL123")
            self.assertEqual(bad_verify.status_code, 403)

            body = json.dumps({
                "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.TEST123", "status": "delivered"}]}}]}]
            }).encode("utf-8")
            sig = "sha256=" + hmac.new(b"app-secret-xyz", body, hashlib.sha256).hexdigest()
            wh_resp = self.client.post("/webhooks/whatsapp", data=body, content_type="application/json", headers={"X-Hub-Signature-256": sig})
            self.assertEqual(wh_resp.status_code, 200)
            with garage.db_conn() as conn:
                row = conn.execute("SELECT status FROM whatsapp_deliveries WHERE wa_message_id='wamid.TEST123'").fetchone()
                self.assertEqual(row["status"], "Delivered")

    def test_9_empty_revision_not_created_and_legacy_records_render_cleanly(self):
        part = self.add_part()
        self.client.post("/services/new", data={
            "customer_name": "Ullas", "customer_phone": "9888888888",
            "vehicle_no": "KA12B1234", "vehicle_model": "ACTIVA 6G", "last_km": "1000",
            "service_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_part_id": str(part["id"]), "part_qty": "1", "part_rate": "400",
            "labour_name": "OIL CHANGE", "labour_amount": "100",
        })
        with garage.db_conn() as conn:
            svc_id = conn.execute("SELECT id FROM services ORDER BY id DESC LIMIT 1").fetchone()[0]
            inv_no = conn.execute("SELECT invoice_no FROM services WHERE id=?", (svc_id,)).fetchone()[0]

        # Submit identical data — should NOT create a revision!
        resp = self.client.post(f"/services/{svc_id}/edit", data={
            "customer_name": "Ullas", "customer_phone": "9888888888",
            "vehicle_no": "KA12B1234", "vehicle_model": "ACTIVA 6G", "last_km": "1000",
            "service_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_part_id": str(part["id"]), "part_qty": "1", "part_rate": "400",
            "labour_name": "OIL CHANGE", "labour_amount": "100",
        }, follow_redirects=True)
        self.assertIn("No changes detected", resp.get_data(as_text=True))
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM invoice_revisions").fetchone()[0], 0)
            # Insert a legacy empty row AND a legacy string-formatted row (like production DB)
            conn.execute(
                "INSERT INTO invoice_revisions(entity_type,entity_id,invoice_no,revision_no,edited_at,changed_fields,previous_values,new_values,previous_total,updated_total) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("service", svc_id, inv_no, 1, "2026-12-23 21:49:22", '["items_or_amounts"]', '{"total": 500.0}', '{"total": 500.0}', 500.0, 500.0),
            )
            conn.execute(
                "INSERT INTO invoice_revisions(entity_type,entity_id,invoice_no,revision_no,edited_at,changed_fields,previous_values,new_values,previous_total,updated_total) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("service", svc_id, inv_no, 2, "2026-12-23 21:54:09", '["parts", "total"]', '{"parts": "engine x1@1000.0", "total": 1200.0}', '{"parts": "engine x1@1000.0, engine x1@1000.0", "total": 2200.0}', 1200.0, 2200.0),
            )

        page_html = self.client.get(f"/services/{svc_id}/invoice").get_data(as_text=True)
        self.assertNotIn("items_or_amounts", page_html)
        self.assertIn("REVISION 2", page_html)
        self.assertIn("2 units", page_html)
        self.assertIn("₹1,000.00", page_html)
        self.assertNotIn("engine x1@1000.0", page_html)
        # Ensure original DB rows were preserved
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM invoice_revisions").fetchone()[0], 2)

    def test_10_settings_shows_whatsapp_status_without_leaking_secrets(self):
        with patch.dict(os.environ, {"WHATSAPP_ACCESS_TOKEN": "SUPER-SECRET-VALUE"}, clear=False):
            resp = self.client.get("/settings")
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn("WhatsApp Business Cloud API", html)
            self.assertIn("WHATSAPP_ACCESS_TOKEN", html)
            self.assertNotIn("SUPER-SECRET-VALUE", html)

    def test_6_invalid_edit_rolls_back_all_changes_and_preserves_stock(self):
        part = self.add_part()  # qty = 5
        self.client.post("/sales/new", data={
            "customer_name": "Ravi", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "2", "rate": "400",
        })
        with garage.db_conn() as conn:
            sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 3)

        # Try to edit qty to 10 (exceeds total available 3 + 2 = 5)
        resp = self.client.post(f"/sales/{sale['id']}/edit", data={
            "customer_name": "Ravi Updated", "customer_phone": "9888888888",
            "sale_date": "2026-12-23", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(part["id"]), "qty": "10", "rate": "400",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Changes could not be saved. No stock changes were applied.", resp.get_data(as_text=True))
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (part["id"],)).fetchone()[0], 3)
            unchanged = conn.execute("SELECT * FROM sales WHERE id=?", (sale["id"],)).fetchone()
            self.assertEqual(unchanged["customer_name"], "Ravi")
            self.assertEqual(unchanged["total"], 800.0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM invoice_revisions").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
