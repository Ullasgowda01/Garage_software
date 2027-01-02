import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pypdf import PdfReader

import app as garage_app
from secrets_store import clear_all_whatsapp_secrets, enable_test_memory_vault, set_secret


class GstPdfAndWhatsAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_db = garage_app.DB_PATH
        self.orig_pdf = garage_app.PDF_DIR
        self.orig_bkp = garage_app.BACKUP_DIR

        garage_app.DB_PATH = self.root / "garage.db"
        garage_app.PDF_DIR = self.root / "invoices"
        garage_app.BACKUP_DIR = self.root / "backups"
        garage_app.PDF_DIR.mkdir(parents=True, exist_ok=True)
        garage_app.BACKUP_DIR.mkdir(parents=True, exist_ok=True)

        enable_test_memory_vault(True)
        clear_all_whatsapp_secrets()
        garage_app.app.testing = True
        garage_app.init_db()
        self.client = garage_app.app.test_client()

        with garage_app.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_name','SWARNA GOWRI AUTO WORLD')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_address','Chitradurga, Karnataka')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('primary_phone','9845000001')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registered','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registration_type','Regular')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gstin','29ABCDE1234F1Z5')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_state','Karnataka')")
            conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('OIL-18','Engine Oil 1L','ltr',250,400,10,2,'spare_part',18,'27101980','Taxable','Configured','2027-01-01','2027-01-01')"
            )
            self.part_taxable = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('EXM-00','Exempt Manual','pcs',50,100,10,1,'spare_part',0,'49011010','Exempt','Configured','2027-01-01','2027-01-01')"
            )
            self.part_exempt = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO customers(name,phone,address,gstin,whatsapp_consent,created_at,updated_at) "
                "VALUES('Sri Sai Motors','9876543210','Bengaluru','29ZZZZZ9999Z1Z9',1,'2027-01-01','2027-01-01')"
            )

    def tearDown(self) -> None:
        clear_all_whatsapp_secrets()
        enable_test_memory_vault(False)
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        garage_app.app.testing = False
        self.tmp.cleanup()

    def _pdf_text(self, path: Path) -> str:
        with path.open("rb") as fh:
            reader = PdfReader(fh)
            return "\n".join((page.extract_text() or "") for page in reader.pages)

    def test_01_gst_sales_and_service_pdfs_and_customer_gstin_autofill(self) -> None:
        # Customer lookup API returns saved customer GSTIN
        lu = self.client.get("/api/customers/lookup?phone=9876543210").get_json()
        self.assertTrue(lu["found"])
        self.assertEqual(lu["gstin"], "29ZZZZZ9999Z1Z9")

        # Create Sales GST Tax Invoice leaving customer_gstin blank -> auto-populated from customer record
        r_sale = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Sri Sai Motors",
                "customer_phone": "9876543210",
                "sale_date": "2027-01-02",
                "payment_mode": "UPI",
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "gst_price_basis": "exclusive",
                "part_id": str(self.part_taxable),
                "qty": "2",
                "rate": "400",
            },
        )
        self.assertEqual(r_sale.status_code, 302)
        with garage_app.db_conn() as conn:
            sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(sale["seller_gstin"], "29ABCDE1234F1Z5")
        self.assertEqual(sale["customer_gstin"], "29ZZZZZ9999Z1Z9")
        self.assertEqual(sale["supply_type"], "B2B")

        # Download Sales GST PDF and verify layout content
        pdf_resp = self.client.get(f"/sales/{sale['id']}/pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        pdf_resp.close()
        sale_pdf = garage_app.PDF_DIR / f"sales_{sale['invoice_no']}.pdf"
        txt = self._pdf_text(sale_pdf)
        self.assertIn("TAX INVOICE", txt)
        self.assertIn("29ABCDE1234F1Z5", txt)
        self.assertIn("29ZZZZZ9999Z1Z9", txt)
        self.assertIn("27101980", txt)
        self.assertIn("CGST", txt)
        self.assertIn("SGST", txt)
        self.assertIn("GST Rate Summary", txt)
        self.assertIn("Amount in Words:", txt)
        self.assertIn("Authorised Signatory", txt)

        # Create Service GST Tax Invoice for a B2C walk-in (no customer GSTIN -> never copy seller GSTIN)
        r_srv = self.client.post(
            "/services/new",
            data={
                "customer_name": "Ramesh Walkin",
                "customer_phone": "9988776655",
                "vehicle_no": "KA16EX4663",
                "vehicle_model": "Splendor Plus",
                "last_km": "15000",
                "service_date": "2027-01-02",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Tamil Nadu",
                "part_part_id": str(self.part_taxable),
                "part_qty": "1",
                "part_rate": "400",
                "labour_name": "Full Service",
                "labour_amount": "500",
                "labour_gst_rate": "18",
            },
        )
        self.assertEqual(r_srv.status_code, 302)
        with garage_app.db_conn() as conn:
            srv = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(srv["seller_gstin"], "29ABCDE1234F1Z5")
        self.assertEqual(srv["customer_gstin"], "")

        srv_pdf_resp = self.client.get(f"/services/{srv['id']}/pdf")
        self.assertEqual(srv_pdf_resp.status_code, 200)
        srv_pdf_resp.close()
        srv_pdf = garage_app.PDF_DIR / f"service_{srv['invoice_no']}.pdf"
        stxt = self._pdf_text(srv_pdf)
        self.assertIn("TAX INVOICE", stxt)
        self.assertIn("IGST", stxt)
        self.assertNotIn("Customer GSTIN:", stxt)
        self.assertIn("Authorised Signatory", stxt)

        # Historical snapshot protection: changing shop GSTIN later must not alter saved bill snapshot
        with garage_app.db_conn() as conn:
            conn.execute("UPDATE settings SET value='29NEWTEST9999Z1Z1' WHERE key='gstin'")
            old_sale = conn.execute("SELECT seller_gstin FROM sales WHERE id=?", (sale["id"],)).fetchone()
        self.assertEqual(old_sale["seller_gstin"], "29ABCDE1234F1Z5")

    def test_02_bill_of_supply_and_dev_only_test_preview_safeguards(self) -> None:
        # Eligible Bill of Supply for exempt part
        r_bos = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Exempt Buyer",
                "customer_phone": "9123456780",
                "sale_date": "2027-01-02",
                "payment_mode": "Cash",
                "document_type": "Bill of Supply",
                "part_id": str(self.part_exempt),
                "qty": "1",
                "rate": "100",
            },
        )
        self.assertEqual(r_bos.status_code, 302)
        with garage_app.db_conn() as conn:
            bos = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            stock_before = float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.part_taxable,)).fetchone()[0])
            sales_count_before = int(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0])
        bos_pdf_resp = self.client.get(f"/sales/{bos['id']}/pdf")
        bos_pdf_resp.close()
        bos_txt = self._pdf_text(garage_app.PDF_DIR / f"sales_{bos['invoice_no']}.pdf")
        self.assertIn("BILL OF SUPPLY", bos_txt)
        self.assertNotIn("GST Rate Summary", bos_txt)
        self.assertNotIn("CGST", bos_txt)

        # Development-only Non-GST preview works in test mode without touching production DB/stock
        prev_resp = self.client.post(
            "/dev/test-non-gst-preview/sales",
            data={
                "customer_name": "Preview Guest",
                "part_id": str(self.part_taxable),
                "qty": "3",
                "rate": "400",
            },
        )
        self.assertEqual(prev_resp.status_code, 200)
        prev_resp.close()
        prev_pdf = self.root / "dev_test_previews" / "sales_PREVIEW-DRF-0001.pdf"
        self.assertTrue(prev_pdf.is_file())
        ptxt = self._pdf_text(prev_pdf)
        self.assertIn("DEVELOPMENT PREVIEW - NOT VALID FOR TAX OR ACCOUNTING", ptxt)
        self.assertNotIn("GST Rate Summary", ptxt)

        with garage_app.db_conn() as conn:
            stock_after = float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.part_taxable,)).fetchone()[0])
            sales_count_after = int(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0])
            wa_count = int(conn.execute("SELECT COUNT(*) FROM whatsapp_deliveries").fetchone()[0])
        self.assertEqual(stock_after, stock_before)
        self.assertEqual(sales_count_after, sales_count_before)
        self.assertEqual(wa_count, 0)

        # Blocked (403) when not in development/testing mode
        garage_app.app.testing = False
        garage_app.app.debug = False
        old_env = os.environ.pop("FLASK_ENV", None)
        old_prev = os.environ.pop("SG_DEV_PREVIEW", None)
        try:
            blocked = self.client.post("/dev/test-non-gst-preview/sales", data={"customer_name": "Prod Operator"})
            self.assertEqual(blocked.status_code, 403)
        finally:
            garage_app.app.testing = True
            if old_env is not None:
                os.environ["FLASK_ENV"] = old_env
            if old_prev is not None:
                os.environ["SG_DEV_PREVIEW"] = old_prev

    def test_03_whatsapp_cloud_api_pdf_upload_template_errors_and_webhook(self) -> None:
        r_sale = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Sri Sai Motors",
                "customer_phone": "9876543210",
                "sale_date": "2027-01-02",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "part_id": str(self.part_taxable),
                "qty": "1",
                "rate": "400",
            },
        )
        self.assertEqual(r_sale.status_code, 302)
        with garage_app.db_conn() as conn:
            sale_id = int(conn.execute("SELECT id FROM sales ORDER BY id DESC LIMIT 1").fetchone()[0])

        # Manual mode prepares outgoing folder & never marks PDF as sent
        man = self.client.post(f"/sales/{sale_id}/whatsapp/prepare-manual", json={"include_balance_due": False}).get_json()
        self.assertTrue(man["ok"])
        self.assertIn("Please attach", man["instruction"])
        self.assertTrue(Path(man["pdf_path"]).is_file())

        # Configure mock Cloud API secrets
        set_secret("WHATSAPP_ACCESS_TOKEN", "test_token_123")
        set_secret("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
        set_secret("WHATSAPP_APP_SECRET", "app_sec_xyz")

        # 1) Outside 24h window -> clear template guidance
        err_resp = MagicMock(ok=False, status_code=400)
        err_resp.json.return_value = {"error": {"message": "Re-engagement message", "code": 131047}}
        up_resp = MagicMock(ok=True, status_code=200)
        up_resp.json.return_value = {"id": "MEDIA_999"}
        with patch("whatsapp_service.requests.post", side_effect=[up_resp, err_resp]):
            res_win = garage_app.attempt_whatsapp_delivery("sales", sale_id, send_qr=False)
        self.assertFalse(res_win["ok"])
        self.assertIn("24-hour free-form messaging window", res_win["error"])

        # 2) Successful PDF upload + document send + webhook Delivered & Read
        msg_resp = MagicMock(ok=True, status_code=200)
        msg_resp.json.return_value = {"messages": [{"id": "wamid.TEST_PDF_001"}]}
        with patch("whatsapp_service.requests.post", side_effect=[up_resp, msg_resp]):
            res_ok = garage_app.attempt_whatsapp_delivery(
                "sales",
                sale_id,
                use_template=True,
                template_name="garage_invoice_pdf",
                send_qr=False,
            )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["status"], "Accepted by WhatsApp")
        self.assertEqual(res_ok["media_id"], "MEDIA_999")
        self.assertEqual(res_ok["wa_message_id"], "wamid.TEST_PDF_001")

        # Simulate signed Meta webhook for delivered -> read
        for st in ("delivered", "read"):
            body = json.dumps({
                "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.TEST_PDF_001", "status": st}]}}]}]
            }).encode("utf-8")
            sig = "sha256=" + hmac.new(b"app_sec_xyz", body, hashlib.sha256).hexdigest()
            wh = self.client.post("/webhooks/whatsapp", data=body, headers={"X-Hub-Signature-256": sig}, content_type="application/json")
            self.assertEqual(wh.status_code, 200)

        with garage_app.db_conn() as conn:
            deliv = conn.execute("SELECT status FROM whatsapp_deliveries WHERE wa_message_id='wamid.TEST_PDF_001'").fetchone()
        self.assertEqual(deliv["status"], "Read")


if __name__ == "__main__":
    unittest.main()
