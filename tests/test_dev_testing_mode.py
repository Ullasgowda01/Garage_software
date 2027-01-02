import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader

import app as garage_app


class DevelopmentTestingModeTests(unittest.TestCase):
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
                "VALUES('OIL-18','Engine Oil 1L','ltr',250,400,20,2,'spare_part',18,'27101980','Taxable','Configured','2027-01-01','2027-01-01')"
            )
            self.part_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO parts(part_no,name,brand,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('TYR-28','MRF Zapper','MRF','pcs',900,1200,15,2,'tyre',28,'40114010','Taxable','Configured','2027-01-01','2027-01-01')"
            )
            self.tyre_cfg = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO parts(part_no,name,brand,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('TYR-UNC','CEAT Unconfigured','CEAT','pcs',800,1100,15,2,'tyre',0,'','Not yet configured','GST configuration required','2027-01-01','2027-01-01')"
            )
            self.tyre_unc = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('EXM-01','Exempt Manual','pcs',50,200,15,2,'spare_part',0,'49011010','Exempt','Configured','2027-01-01','2027-01-01')"
            )
            self.part_exempt = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        garage_app.app.testing = False
        self.tmp.cleanup()

    def _pdf_text(self, path: Path) -> str:
        with path.open("rb") as fh:
            reader = PdfReader(fh)
            return "\n".join((page.extract_text() or "") for page in reader.pages)

    def test_01_sales_create_edit_switch_gst_and_non_gst_test(self) -> None:
        # Early document type selector present (and no dev banner on normal UI)
        form_html = self.client.get("/sales/new").get_data(as_text=True)
        self.assertNotIn("DEVELOPMENT TESTING MODE", form_html)
        self.assertLess(form_html.index("Document Type"), form_html.index("Items sold"))

        # 1) Create GST Tax Invoice
        r_gst = self.client.post("/sales/new", data={
            "customer_name": "Kiran Rao",
            "customer_phone": "9876543210",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "part_id": str(self.part_id),
            "qty": "2",
            "rate": "400",
        })
        self.assertEqual(r_gst.status_code, 302)
        with garage_app.db_conn() as conn:
            gst_sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertTrue(gst_sale["invoice_no"].startswith("SAL-"))
        self.assertEqual(gst_sale["is_gst_bill"], 1)
        self.assertAlmostEqual(float(gst_sale["tax_total"]), 144.0, places=2)
        self.assertAlmostEqual(float(gst_sale["total"]), 944.0, places=2)

        # 2) Create Non-GST Test Invoice with same taxable item (both inclusive & exclusive price basis must not block)
        for basis in ("exclusive", "inclusive"):
            r_test = self.client.post("/sales/new", data={
                "customer_name": "Test Buyer",
                "customer_phone": "9876543211",
                "sale_date": "2027-01-02",
                "payment_mode": "UPI",
                "document_type": "Non-GST Test Invoice",
                "gst_price_basis": basis,
                "part_id": str(self.part_id),
                "qty": "2",
                "rate": "400",
            })
            self.assertEqual(r_test.status_code, 302)
            with garage_app.db_conn() as conn:
                tsale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            self.assertTrue(tsale["invoice_no"].startswith("PREVIEW-SAL-"))
            self.assertEqual(tsale["is_gst_bill"], 0)
            self.assertEqual(tsale["document_type"], "Non-GST Test Invoice")
            self.assertAlmostEqual(float(tsale["tax_total"]), 0.0, places=2)
            self.assertAlmostEqual(float(tsale["total"]), 800.0, places=2)

        # Verify PDF in test_invoices/ with TEST watermark & footer & no GST
        pdf_r = self.client.get(f"/sales/{tsale['id']}/pdf")
        pdf_r.close()
        tpdf = self.root / "test_invoices" / f"sales_{tsale['invoice_no']}.pdf"
        self.assertTrue(tpdf.is_file())
        txt = self._pdf_text(tpdf)
        self.assertIn("NON-GST DRAFT PREVIEW", txt)
        self.assertIn("DEVELOPMENT PREVIEW - NOT VALID FOR TAX OR ACCOUNTING", txt)
        self.assertNotIn("TEST - NOT A TAX INVOICE", txt)
        self.assertIn("Authorised Signatory", txt)
        self.assertNotIn("GST Rate Summary", txt)

        # WhatsApp automation must block test invoice
        wa_res = garage_app.attempt_whatsapp_delivery("sales", int(tsale["id"]))
        self.assertFalse(wa_res["ok"])
        self.assertEqual(wa_res["status"], "Blocked")

        # 3) Edit test bill: switch to GST Tax Invoice, then back to Non-GST Test Invoice
        r_ed_gst = self.client.post(f"/sales/{tsale['id']}/edit", data={
            "customer_name": "Test Buyer Edited",
            "customer_phone": "9876543211",
            "sale_date": "2027-01-02",
            "payment_mode": "UPI",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "part_id": str(self.part_id),
            "qty": "2",
            "rate": "400",
        })
        self.assertEqual(r_ed_gst.status_code, 302)
        with garage_app.db_conn() as conn:
            ed1 = conn.execute("SELECT * FROM sales WHERE id=?", (tsale["id"],)).fetchone()
        self.assertEqual(ed1["is_gst_bill"], 1)
        self.assertAlmostEqual(float(ed1["total"]), 944.0, places=2)

        r_ed_nongst = self.client.post(f"/sales/{tsale['id']}/edit", data={
            "customer_name": "Test Buyer Edited",
            "customer_phone": "9876543211",
            "sale_date": "2027-01-02",
            "payment_mode": "UPI",
            "document_type": "Non-GST Test Invoice",
            "gst_price_basis": "inclusive",
            "part_id": str(self.part_id),
            "qty": "2",
            "rate": "400",
        })
        self.assertEqual(r_ed_nongst.status_code, 302)
        with garage_app.db_conn() as conn:
            ed2 = conn.execute("SELECT * FROM sales WHERE id=?", (tsale["id"],)).fetchone()
        self.assertEqual(ed2["is_gst_bill"], 0)
        self.assertAlmostEqual(float(ed2["total"]), 800.0, places=2)

    def test_02_service_create_edit_and_job_card_origin(self) -> None:
        # Create Job Card first
        r_jc = self.client.post("/job-cards/new", data={
            "customer_name": "Arjun Kumar",
            "mobile_number": "9876543222",
            "registration_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "job_card_date": "2027-01-02",
        })
        self.assertEqual(r_jc.status_code, 302)
        with garage_app.db_conn() as conn:
            jc_id = int(conn.execute("SELECT id FROM job_cards ORDER BY id DESC LIMIT 1").fetchone()[0])

        # Create Service Bill from Job Card with Non-GST Test Invoice
        r_srv = self.client.post("/services/new", data={
            "job_card_id": str(jc_id),
            "customer_name": "Arjun Kumar",
            "customer_phone": "9876543222",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "last_km": "12000",
            "service_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "Non-GST Test Invoice",
            "part_part_id": str(self.part_id),
            "part_qty": "1",
            "part_rate": "400",
            "labour_name": "General Service",
            "labour_amount": "500",
            "labour_gst_rate": "18",
        })
        self.assertEqual(r_srv.status_code, 302)
        with garage_app.db_conn() as conn:
            srv = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
        self.assertTrue(srv["invoice_no"].startswith("PREVIEW-SVC-"))
        self.assertEqual(srv["is_gst_bill"], 0)
        self.assertAlmostEqual(float(srv["total"]), 900.0, places=2)

        # Edit Service Bill: switch to GST Tax Invoice
        r_ed = self.client.post(f"/services/{srv['id']}/edit", data={
            "customer_name": "Arjun Kumar",
            "customer_phone": "9876543222",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "last_km": "12000",
            "service_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "part_part_id": str(self.part_id),
            "part_qty": "1",
            "part_rate": "400",
            "labour_name": "General Service",
            "labour_amount": "500",
            "labour_gst_rate": "18",
        })
        self.assertEqual(r_ed.status_code, 302)
        with garage_app.db_conn() as conn:
            srv_gst = conn.execute("SELECT * FROM services WHERE id=?", (srv["id"],)).fetchone()
        self.assertEqual(srv_gst["is_gst_bill"], 1)
        self.assertAlmostEqual(float(srv_gst["tax_total"]), 162.0, places=2)
        self.assertAlmostEqual(float(srv_gst["total"]), 1062.0, places=2)

        # Edit Service Bill back to Non-GST Invoice / Non-GST Test Invoice
        r_ed2 = self.client.post(f"/services/{srv['id']}/edit", data={
            "customer_name": "Arjun Kumar",
            "customer_phone": "9876543222",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "last_km": "12000",
            "service_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "Non-GST Invoice",
            "part_part_id": str(self.part_id),
            "part_qty": "1",
            "part_rate": "400",
            "labour_name": "General Service",
            "labour_amount": "500",
            "labour_gst_rate": "18",
        })
        self.assertEqual(r_ed2.status_code, 302)
        with garage_app.db_conn() as conn:
            srv_ng = conn.execute("SELECT * FROM services WHERE id=?", (srv["id"],)).fetchone()
        self.assertEqual(srv_ng["document_type"], "Non-GST Test Invoice")
        self.assertEqual(srv_ng["is_gst_bill"], 0)
        self.assertAlmostEqual(float(srv_ng["total"]), 900.0, places=2)

    def test_03_tyre_sales_create_edit_and_production_fail_closed_security(self) -> None:
        # Tyre Sale with unconfigured tyre + Non-GST Test Invoice works
        r_tyre = self.client.post("/tyres/sales/new", data={
            "customer_name": "Vikram Rider",
            "customer_phone": "9876543233",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "Non-GST Test Invoice",
            "part_id": str(self.tyre_unc),
            "qty": "1",
            "rate": "1100",
        })
        self.assertEqual(r_tyre.status_code, 302)
        with garage_app.db_conn() as conn:
            tsale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertTrue(tsale["invoice_no"].startswith("PREVIEW-SAL-"))
        self.assertAlmostEqual(float(tsale["total"]), 1100.0, places=2)

        # Edit Tyre Sale to configured tyre + GST Tax Invoice
        r_ted = self.client.post(f"/sales/{tsale['id']}/edit", data={
            "customer_name": "Vikram Rider",
            "customer_phone": "9876543233",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "part_id": str(self.tyre_cfg),
            "qty": "1",
            "rate": "1200",
        })
        self.assertEqual(r_ted.status_code, 302)
        with garage_app.db_conn() as conn:
            ted = conn.execute("SELECT * FROM sales WHERE id=?", (tsale["id"],)).fetchone()
        self.assertEqual(ted["is_gst_bill"], 1)
        self.assertAlmostEqual(float(ted["total"]), 1536.0, places=2)

        # Production fail-closed checks:
        garage_app.app.testing = False
        garage_app.app.debug = False
        old_env = os.environ.pop("FLASK_ENV", None)
        try:
            self.assertFalse(garage_app.is_dev_testing_mode())
            # 1) Frozen executable must NEVER enable dev testing mode
            with patch.object(sys, "frozen", True, create=True):
                self.assertFalse(garage_app.is_dev_testing_mode())

            # 2) Regular GST business cannot issue Non-GST Test Invoice or Non-GST Invoice for taxable item in production
            r_prod_test = self.client.post("/sales/new", data={
                "customer_name": "Prod Buyer",
                "customer_phone": "9876543244",
                "sale_date": "2027-01-02",
                "payment_mode": "Cash",
                "document_type": "Non-GST Test Invoice",
                "part_id": str(self.part_id),
                "qty": "1",
                "rate": "400",
            })
            self.assertEqual(r_prod_test.status_code, 422)

            r_prod_ng = self.client.post("/services/new", data={
                "customer_name": "Prod Service",
                "customer_phone": "9876543244",
                "vehicle_no": "KA16EX4663",
                "vehicle_model": "Splendor",
                "service_date": "2027-01-02",
                "payment_mode": "Cash",
                "document_type": "Non-GST Invoice",
                "part_part_id": str(self.part_id),
                "part_qty": "1",
                "part_rate": "400",
            })
            self.assertEqual(r_prod_ng.status_code, 422)

            r_prod_gst_prev = self.client.post("/sales/new", data={
                "customer_name": "Prod Buyer",
                "customer_phone": "9876543244",
                "sale_date": "2027-01-02",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice Test Preview",
                "part_id": str(self.part_exempt),
                "qty": "1",
                "rate": "200",
            })
            self.assertEqual(r_prod_gst_prev.status_code, 422)
        finally:
            garage_app.app.testing = True
            if old_env is not None:
                os.environ["FLASK_ENV"] = old_env

    def test_04_gst_test_preview_allows_exempt_and_unconfigured_items_with_zero_gst(self) -> None:
        # Sales GST Tax Invoice Test Preview with Exempt item -> allowed, 0 GST, PREVIEW-SAL-*
        r_ex = self.client.post("/sales/new", data={
            "customer_name": "Exempt Preview Buyer",
            "customer_phone": "9876543255",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice Test Preview",
            "place_of_supply": "Karnataka",
            "part_id": str(self.part_exempt),
            "qty": "2",
            "rate": "200",
        })
        self.assertEqual(r_ex.status_code, 302)
        with garage_app.db_conn() as conn:
            sb = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertTrue(sb["invoice_no"].startswith("PREVIEW-SAL-"))
        self.assertEqual(sb["document_type"], "GST Tax Invoice Test Preview")
        self.assertEqual(sb["is_gst_bill"], 1)
        self.assertAlmostEqual(float(sb["tax_total"]), 0.0, places=2)
        self.assertAlmostEqual(float(sb["total"]), 400.0, places=2)
        sb_pdf_r = self.client.get(f"/sales/{sb['id']}/pdf")
        sb_pdf_r.close()
        stxt = self._pdf_text(self.root / "test_invoices" / f"sales_{sb['invoice_no']}.pdf")
        self.assertIn("GST TAX INVOICE PREVIEW", stxt)
        self.assertIn("DEVELOPMENT PREVIEW - NOT VALID FOR TAX OR ACCOUNTING", stxt)

        # Tyre Sales GST Tax Invoice Test Preview with unconfigured tyre -> allowed, 0 GST
        r_tu = self.client.post("/tyres/sales/new", data={
            "customer_name": "Tyre Preview Buyer",
            "customer_phone": "9876543256",
            "sale_date": "2027-01-02",
            "payment_mode": "UPI",
            "document_type": "GST Tax Invoice Test Preview",
            "part_id": str(self.tyre_unc),
            "qty": "1",
            "rate": "1100",
        })
        self.assertEqual(r_tu.status_code, 302)
        with garage_app.db_conn() as conn:
            tb = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertTrue(tb["invoice_no"].startswith("PREVIEW-SAL-"))
        self.assertAlmostEqual(float(tb["tax_total"]), 0.0, places=2)
        self.assertAlmostEqual(float(tb["total"]), 1100.0, places=2)


if __name__ == "__main__":
    unittest.main()
