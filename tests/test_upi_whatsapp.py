"""Tests for UPI Payment Settings, Dynamic/Static UPI QR, Manual & Cloud API PDF+QR WhatsApp Sharing."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

import app as garage
import secrets_store
import upi_service
from desktop import paths


class UpiAndWhatsAppSharingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp_dir.name)
        cls.data_dir = cls.root / "SwarnaGowriAutoWorld"
        os.environ["SWARNA_GOWRI_DATA_DIR"] = str(cls.data_dir)
        cls.layout = paths.ensure_data_layout(cls.data_dir)

        garage.INSTANCE_DIR = cls.layout["data_root"]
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
            for tbl in [
                "whatsapp_deliveries", "invoice_revisions", "stock_movements",
                "service_items", "services", "sale_items", "sales",
                "purchase_items", "purchases", "customers", "parts",
            ]:
                conn.execute(f"DELETE FROM {tbl}")
            conn.execute("UPDATE settings SET value='0' WHERE key IN ('upi_enabled', 'whatsapp_auto_send')")
            conn.execute("UPDATE settings SET value='' WHERE key IN ('upi_id', 'upi_payee_name', 'upi_business_display_name', 'upi_static_qr_filename')")
        for f in self.layout["exports_dir"].glob("*"):
            if f.is_file():
                f.unlink()
        for f in self.layout["data_root"].glob("upi_static_qr*"):
            f.unlink()

    def _seed_part_and_upi_sale(self, total_rate="5000", advance="1000", payment_mode="UPI", phone="9888877766", consent="1"):
        self.client.post("/parts/new", data={
            "part_no": "UPI01", "name": "Clutch Assembly", "brand": "Honda", "category": "Engine",
            "unit": "pcs", "purchase_price": "3000", "sale_price": total_rate, "qty": "10", "min_qty": "2",
        })
        with garage.db_conn() as conn:
            pid = conn.execute("SELECT id FROM parts WHERE part_no='UPI01'").fetchone()[0]
        self.client.post("/sales/new", data={
            "customer_name": "Kiran Rao", "customer_phone": phone,
            "sale_date": "2026-12-27", "payment_mode": payment_mode,
            "discount": "0", "advance": advance,
            "part_id": str(pid), "qty": "1", "rate": total_rate,
            **({"whatsapp_consent": "1"} if consent == "1" else {}),
        })
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone(), pid

    def test_1_to_4_manual_sharing_without_api_generates_pdf_and_dynamic_upi_qr(self):
        # Configure Owner UPI
        resp_upi = self.client.post("/settings/upi", data={
            "action": "save", "upi_enabled": "1",
            "upi_id": "swarnagowri@okaxis", "upi_payee_name": "Suprith MS",
            "upi_business_display_name": "SWARNA GOWRI AUTO WORLD",
        }, follow_redirects=True)
        self.assertEqual(resp_upi.status_code, 200)
        self.assertIn("UPI Payment Settings saved locally", resp_upi.get_data(as_text=True))

        # Bill 5000, Advance 1000 => Outstanding 4000
        sale, _ = self._seed_part_and_upi_sale(total_rate="5000", advance="1000", payment_mode="UPI", phone="9888877766")

        prep = self.client.post(f"/sales/{sale['id']}/whatsapp/prepare-manual", json={"include_balance_due": True})
        self.assertEqual(prep.status_code, 200)
        data = prep.get_json()
        self.assertTrue(data["ok"])
        self.assertIn("https://wa.me/919888877766?text=", data["wa_url"])
        self.assertIn("Balance Due: ₹4,000.00", unquote(data["wa_url"]))
        self.assertTrue(Path(data["pdf_path"]).is_file())
        self.assertTrue(Path(data["pdf_path"]).read_bytes().startswith(b"%PDF-"))
        self.assertTrue(data["has_qr"])
        qr_path = Path(data["qr_path"])
        self.assertTrue(qr_path.is_file())
        self.assertTrue(qr_path.read_bytes().startswith(b"\x89PNG"))
        self.assertIn("attach the invoice PDF and UPI payment QR image", data["instruction"])

        # Verify URI amount = 4000.00 and QR generation never marks invoice as Paid
        uri = upi_service.build_upi_payment_uri(
            upi_id="swarnagowri@okaxis", payee_name="SWARNA GOWRI AUTO WORLD",
            amount=4000.0, invoice_no=sale["invoice_no"],
        )
        self.assertIn("am=4000.00", uri)
        self.assertIn("cu=INR", uri)
        with garage.db_conn() as conn:
            st = conn.execute("SELECT payment_status FROM sales WHERE id=?", (sale["id"],)).fetchone()[0]
            self.assertEqual(st, "Unpaid")

    def test_5_zero_balance_does_not_generate_payment_qr(self):
        self.client.post("/settings/upi", data={
            "action": "save", "upi_enabled": "1",
            "upi_id": "swarnagowri@okaxis", "upi_payee_name": "Suprith MS",
        })
        sale, _ = self._seed_part_and_upi_sale(total_rate="2000", advance="2000", payment_mode="UPI")
        prep = self.client.post(f"/sales/{sale['id']}/whatsapp/prepare-manual", json={}).get_json()
        self.assertTrue(prep["ok"])
        self.assertFalse(prep["has_qr"])
        self.assertEqual(self.client.get(f"/sales/{sale['id']}/qr").status_code, 404)

    def test_6_static_qr_fallback_when_no_vpa_set(self):
        # Minimal valid PNG bytes
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
        self.client.post("/settings/upi", data={
            "action": "save", "upi_enabled": "1", "upi_id": "",
            "upi_static_qr": (io.BytesIO(png_bytes), "static.png"),
        }, content_type="multipart/form-data")
        sale, _ = self._seed_part_and_upi_sale(total_rate="1500", advance="0", payment_mode="UPI")
        prep = self.client.post(f"/sales/{sale['id']}/whatsapp/prepare-manual", json={}).get_json()
        self.assertTrue(prep["has_qr"])
        self.assertIn("Customer must verify or enter the payment amount", prep["qr_note"])

    def test_7_and_8_cloud_api_sends_pdf_document_and_upi_qr_image(self):
        self.client.post("/settings/upi", data={
            "action": "save", "upi_enabled": "1", "upi_id": "swarnagowri@okaxis",
        })
        secrets_store.set_secret("WHATSAPP_ACCESS_TOKEN", "owner-token-123")
        secrets_store.set_secret("WHATSAPP_PHONE_NUMBER_ID", "9988776655")

        sale, _ = self._seed_part_and_upi_sale(total_rate="5000", advance="1000", payment_mode="UPI", consent="1")

        pdf_up = MagicMock(ok=True, status_code=200); pdf_up.json.return_value = {"id": "media_pdf_1"}
        pdf_msg = MagicMock(ok=True, status_code=200); pdf_msg.json.return_value = {"messages": [{"id": "wamid.PDF1"}]}
        qr_up = MagicMock(ok=True, status_code=200); qr_up.json.return_value = {"id": "media_qr_1"}
        qr_msg = MagicMock(ok=True, status_code=200); qr_msg.json.return_value = {"messages": [{"id": "wamid.QR1"}]}

        with patch("whatsapp_service.requests.post", side_effect=[pdf_up, pdf_msg, qr_up, qr_msg]) as mpost:
            resp = self.client.post(f"/sales/{sale['id']}/whatsapp/send", data={
                "message_text": "Hello Kiran,\n\nInvoice ready.",
                "whatsapp_consent": "1",
            }, follow_redirects=True)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(mpost.call_count, 4)
            self.assertEqual(mpost.call_args_list[1].kwargs["json"]["type"], "document")
            self.assertEqual(mpost.call_args_list[1].kwargs["json"]["document"]["id"], "media_pdf_1")
            self.assertEqual(mpost.call_args_list[3].kwargs["json"]["type"], "image")
            self.assertEqual(mpost.call_args_list[3].kwargs["json"]["image"]["id"], "media_qr_1")

        with garage.db_conn() as conn:
            rows = conn.execute("SELECT attachment_type, status, wa_message_id FROM whatsapp_deliveries ORDER BY id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(dict(rows[0]), {"attachment_type": "document", "status": "Accepted by WhatsApp", "wa_message_id": "wamid.PDF1"})
            self.assertEqual(dict(rows[1]), {"attachment_type": "image", "status": "Accepted by WhatsApp", "wa_message_id": "wamid.QR1"})
            # Never auto-mark Delivered/Read or Paid
            self.assertEqual(conn.execute("SELECT payment_status FROM sales WHERE id=?", (sale["id"],)).fetchone()[0], "Unpaid")

    def test_9_and_10_independent_pdf_and_qr_failure_handling(self):
        self.client.post("/settings/upi", data={
            "action": "save", "upi_enabled": "1", "upi_id": "swarnagowri@okaxis",
        })
        secrets_store.set_secret("WHATSAPP_ACCESS_TOKEN", "owner-token-123")
        secrets_store.set_secret("WHATSAPP_PHONE_NUMBER_ID", "9988776655")
        sale, _ = self._seed_part_and_upi_sale(total_rate="3000", advance="0", payment_mode="UPI", consent="1")

        # Case A: PDF upload fails, QR upload succeeds
        fail_pdf = MagicMock(ok=False, status_code=500); fail_pdf.json.return_value = {"error": {"message": "PDF upload timeout"}}
        qr_up = MagicMock(ok=True, status_code=200); qr_up.json.return_value = {"id": "media_qr_ok"}
        qr_msg = MagicMock(ok=True, status_code=200); qr_msg.json.return_value = {"messages": [{"id": "wamid.QROK"}]}

        with patch("whatsapp_service.requests.post", side_effect=[fail_pdf, qr_up, qr_msg]):
            res = garage.attempt_whatsapp_delivery("sales", sale["id"])
            self.assertFalse(res["ok"])
            self.assertEqual(res["doc_result"]["status"], "Failed")
            self.assertEqual(res["qr_result"]["status"], "Accepted by WhatsApp")

        # Case B: PDF succeeds, QR fails on a new sale
        sale2, _ = self._seed_part_and_upi_sale(total_rate="2500", advance="0", payment_mode="UPI", phone="9888877755", consent="1")
        pdf_up = MagicMock(ok=True, status_code=200); pdf_up.json.return_value = {"id": "media_pdf_ok"}
        pdf_msg = MagicMock(ok=True, status_code=200); pdf_msg.json.return_value = {"messages": [{"id": "wamid.PDFOK"}]}
        fail_qr = MagicMock(ok=False, status_code=500); fail_qr.json.return_value = {"error": {"message": "QR upload error"}}

        with patch("whatsapp_service.requests.post", side_effect=[pdf_up, pdf_msg, fail_qr]):
            res2 = garage.attempt_whatsapp_delivery("sales", sale2["id"])
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["doc_result"]["status"], "Accepted by WhatsApp")
            self.assertEqual(res2["qr_result"]["status"], "Failed")

    def test_11_to_14_edited_invoice_latest_revision_duplicate_and_consent(self):
        self.client.post("/settings/upi", data={
            "action": "save", "upi_enabled": "1", "upi_id": "swarnagowri@okaxis",
        })
        secrets_store.set_secret("WHATSAPP_ACCESS_TOKEN", "owner-token-123")
        secrets_store.set_secret("WHATSAPP_PHONE_NUMBER_ID", "9988776655")

        # Consent missing -> blocked cleanly
        sale_nc, pid = self._seed_part_and_upi_sale(total_rate="1000", advance="0", payment_mode="UPI", consent="0")
        resp_nc = self.client.post(f"/sales/{sale_nc['id']}/whatsapp/send", data={"message_text": "Hi"}, follow_redirects=True)
        self.assertIn("confirm customer consent", resp_nc.get_data(as_text=True))

        # Edit invoice to qty 2 (total 2000) -> latest PDF & QR reflect rev1
        self.client.post(f"/sales/{sale_nc['id']}/edit", data={
            "customer_name": "Kiran Rao", "customer_phone": "9888877766",
            "sale_date": "2026-12-27", "payment_mode": "UPI", "discount": "0", "advance": "0",
            "part_id": str(pid), "qty": "2", "rate": "1000",
        })
        prep = self.client.post(f"/sales/{sale_nc['id']}/whatsapp/prepare-manual", json={}).get_json()
        self.assertIn("_rev1.pdf", prep["pdf_filename"])
        self.assertIn("_rev1.png", prep["qr_filename"])

        # Send via Cloud API + test duplicate guard
        m1 = MagicMock(ok=True, status_code=200); m1.json.return_value = {"id": "m1"}
        m2 = MagicMock(ok=True, status_code=200); m2.json.return_value = {"messages": [{"id": "w1"}]}
        m3 = MagicMock(ok=True, status_code=200); m3.json.return_value = {"id": "m3"}
        m4 = MagicMock(ok=True, status_code=200); m4.json.return_value = {"messages": [{"id": "w2"}]}
        with patch("whatsapp_service.requests.post", side_effect=[m1, m2, m3, m4]):
            r1 = garage.attempt_whatsapp_delivery("sales", sale_nc["id"])
            self.assertTrue(r1["ok"])
            r2 = garage.attempt_whatsapp_delivery("sales", sale_nc["id"])
            self.assertTrue(r2.get("duplicate_blocked"))


if __name__ == "__main__":
    unittest.main()
