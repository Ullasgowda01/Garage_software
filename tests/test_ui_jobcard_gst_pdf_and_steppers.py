import io
import pathlib
import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pypdf import PdfReader

import app as garage_app


def _png_bytes(color=(23, 77, 165)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


class ConsolidationJobCardGstPdfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_db = garage_app.DB_PATH
        self.orig_pdf = garage_app.PDF_DIR
        self.orig_bkp = garage_app.BACKUP_DIR
        self.orig_jc = garage_app.JOB_CARDS_DIR
        self.orig_qr = garage_app.UPI_QR_DIR
        self.orig_tyre_img = garage_app.TYRE_IMAGES_DIR

        garage_app.DB_PATH = self.root / "garage.db"
        garage_app.PDF_DIR = self.root / "invoices"
        garage_app.BACKUP_DIR = self.root / "backups"
        garage_app.JOB_CARDS_DIR = self.root / "job_cards"
        garage_app.UPI_QR_DIR = self.root / "upi_qr_images"
        garage_app.TYRE_IMAGES_DIR = self.root / "tyre_images"
        for d in (
            garage_app.PDF_DIR,
            garage_app.BACKUP_DIR,
            garage_app.JOB_CARDS_DIR,
            garage_app.UPI_QR_DIR,
            garage_app.TYRE_IMAGES_DIR,
        ):
            d.mkdir(parents=True, exist_ok=True)

        garage_app.init_db()
        with garage_app.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registered','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gstin','29ABCDE1234F1Z5')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registration_type','Regular')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_state','Karnataka')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_price_basis','exclusive')")
            qr_fn = "qr_test.png"
            (garage_app.UPI_QR_DIR / qr_fn).write_bytes(_png_bytes())
            conn.execute(
                "INSERT INTO upi_qr_profiles(profile_code,display_name,account_holder_name,upi_id,qr_image_filename,categories,is_active,created_at,updated_at) "
                "VALUES('QR-TEST-01','Counter UPI','Suprith MS','suprith@upi',?,'[\"General Payments\",\"Tyre Sales\",\"Service Bills\"]',1,'2026-12-27','2026-12-27')",
                (qr_fn,),
            )
            qr_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT OR REPLACE INTO upi_qr_category_defaults(category,qr_profile_id) VALUES('Service Bills',?)", (qr_id,))
            self.qr_id = qr_id

        garage_app.app.config["TESTING"] = True
        self.client = garage_app.app.test_client()

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        garage_app.JOB_CARDS_DIR = self.orig_jc
        garage_app.UPI_QR_DIR = self.orig_qr
        garage_app.TYRE_IMAGES_DIR = self.orig_tyre_img
        self.tmp.cleanup()

    def test_01_tyre_and_upi_consolidation_and_redirects(self):
        # Old URLs redirect cleanly
        self.assertEqual(self.client.get("/tyres/new").status_code, 302)
        self.assertEqual(self.client.get("/tyres/purchases/new").status_code, 302)
        self.assertEqual(self.client.get("/settings/upi").status_code, 302)

        # Unified Add / Receive Tyres: create new tyre model with initial stock receipt
        r_new = self.client.post(
            "/tyres/add-receive?mode=new",
            data={
                "entry_mode": "new",
                "part_no": "TYR-CON-01",
                "brand": "MRF",
                "model": "Zapper",
                "tyre_size": "90/90-12",
                "tube_type": "Tubeless",
                "position": "Rear",
                "purchase_price": "900",
                "sale_price": "1200",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "hsn_code": "40114010",
                "qty": "6",
                "min_qty": "2",
                "supplier_name": "Metro Tyres",
                "supplier_invoice_no": "MT-501",
                "purchase_date": "2026-12-27",
                "purchase_gst_rate": "18",
            },
            follow_redirects=True,
        )
        self.assertEqual(r_new.status_code, 200)
        with garage_app.db_conn() as conn:
            t_row = conn.execute("SELECT * FROM parts WHERE part_no='TYR-CON-01'").fetchone()
            self.assertEqual(float(t_row["qty"]), 6.0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM purchases WHERE purchase_channel='tyre'").fetchone()[0], 1)

        # Receive additional stock for same tyre without creating duplicate SKU
        r_rec = self.client.post(
            "/tyres/add-receive?mode=receive",
            data={
                "entry_mode": "receive",
                "supplier_name": "Metro Tyres",
                "supplier_invoice_no": "MT-502",
                "purchase_date": "2026-12-27",
                "part_id": [str(t_row["id"])],
                "qty": ["4"],
                "rate": ["920"],
                "purchase_gst_rate": ["18"],
                "purchase_hsn": ["40114010"],
            },
            follow_redirects=True,
        )
        self.assertEqual(r_rec.status_code, 200)
        with garage_app.db_conn() as conn:
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (t_row["id"],)).fetchone()[0]), 10.0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM parts WHERE part_no='TYR-CON-01'").fetchone()[0], 1)

        # Tyre Dashboard & Reports render clean cards
        self.assertIn(b"Total tyre models", self.client.get("/tyres/dashboard").data)
        self.assertIn(b"SKU count", self.client.get("/tyres/reports").data)

        # Unified UPI Payment QR Library has both QR Profiles and Payment Preferences
        qr_page = self.client.get("/settings/upi-qr")
        self.assertEqual(qr_page.status_code, 200)
        self.assertIn(b"Dynamic UPI &amp; Fallback Preferences", qr_page.data)
        self.assertIn(b"Category Default QR Settings", qr_page.data)

    def test_02_two_page_job_card_pdf_with_linked_service_parts_and_overflow(self):
        # Create 2 parts (1 spare part, 1 tyre)
        with garage_app.db_conn() as conn:
            conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('SP-01','Brake Shoe','Honda','Brakes','pcs',100,180,20,2,'spare_part',18,'87141090','Taxable','Configured','2026-12-27','2026-12-27')"
            )
            p1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('TYR-01','MRF Zapper 90/90-12','MRF','Tyre','pcs',900,1200,10,2,'tyre',28,'40114010','Taxable','Configured','2026-12-27','2026-12-27')"
            )
            p2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Create Job Card
        self.client.post(
            "/job-cards/new",
            data={
                "customer_name": "Arjun",
                "customer_phone": "9876543210",
                "registration_no": "KA16CD5678",
                "vehicle_model": "Activa 6G",
                "job_card_date": "2026-12-27",
                "km_reading": "14200",
                "supervisor_name": "Suprith MS",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            jc = conn.execute("SELECT * FROM job_cards ORDER BY id DESC LIMIT 1").fetchone()

        # Convert/link to Service Bill with 2 parts + 1 labour
        self.client.post(
            "/services/new",
            data={
                "job_card_id": str(jc["id"]),
                "customer_name": "Arjun",
                "customer_phone": "9876543210",
                "vehicle_no": "KA16CD5678",
                "vehicle_model": "Activa 6G",
                "service_date": "2026-12-27",
                "payment_mode": "UPI",
                "qr_profile_choice": str(self.qr_id),
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "part_part_id": [str(p1), str(p2)],
                "part_qty": ["2", "1"],
                "part_rate": ["180", "1200"],
                "labour_name": ["Full Service"],
                "labour_amount": ["400"],
                "labour_gst_rate": ["18"],
            },
            follow_redirects=True,
        )

        # Update delivery & final inspection fields
        self.client.post(
            f"/job-cards/{jc['id']}/delivery",
            data={
                "actual_delivery_date": "2026-12-27",
                "actual_delivery_time": "05:30 PM",
                "supervisor_name": "Suprith MS",
                "final_washing": "Done",
                "final_oil_change": "Done",
                "final_jobs_listed": "Completed",
                "final_advice": "Check tyre pressure every 15 days",
                "ok_for_delivery": "1",
                "est_labour": "400",
                "est_parts": "1560",
            },
            follow_redirects=True,
        )

        jc_pdf_resp = self.client.get(f"/job-cards/{jc['id']}/pdf")
        self.assertEqual(jc_pdf_resp.status_code, 200)
        reader = PdfReader(io.BytesIO(jc_pdf_resp.data))
        self.assertEqual(len(reader.pages), 2)
        p1_text = reader.pages[0].extract_text()
        p2_text = reader.pages[1].extract_text()
        self.assertIn("QUICK SERVICE JOB CARD", p1_text)
        self.assertIn("FINAL INSPECTION REPORT", p2_text)
        self.assertIn("SP-01", p2_text)
        self.assertIn("TYR-01", p2_text)
        self.assertIn("Demurrage charges @ Rs. 20 per day after one day.", p2_text)
        self.assertIn("Check tyre pressure every 15 days", p2_text)
        # Verify background image XObject present on both pages
        self.assertTrue(len(reader.pages[0].images) >= 1)
        self.assertTrue(len(reader.pages[1].images) >= 1)

        # Verify Service GST Invoice PDF includes GST, HSN, SAC, and QR
        with garage_app.db_conn() as conn:
            sv = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
        sv_pdf = self.client.get(f"/services/{sv['id']}/pdf")
        self.assertEqual(sv_pdf.status_code, 200)
        sv_reader = PdfReader(io.BytesIO(sv_pdf.data))
        sv_text = "\n".join(pg.extract_text() for pg in sv_reader.pages)
        self.assertIn("GST TAX INVOICE", sv_text)
        self.assertIn("29ABCDE1234F1Z5", sv_text)
        self.assertIn("CGST", sv_text)
        self.assertIn("SGST", sv_text)
        self.assertIn("Scan to Pay via UPI", sv_text)

    def test_03_numeric_input_step_audit(self):
        # No template should have fractional step="0.01" or step="0.001"
        for tpl in pathlib.Path("templates").glob("*.html"):
            txt = tpl.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r'\bstep="0\.\d+"', txt), f"Fractional step found in {tpl.name}")
        js_txt = pathlib.Path("static/app.js").read_text(encoding="utf-8")
        self.assertIn("stepNumericInputByOne", js_txt)


if __name__ == "__main__":
    unittest.main()
