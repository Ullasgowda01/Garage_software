import tempfile
import unittest
from pathlib import Path

import app as garage_app


class GlobalFormPreservationTests(unittest.TestCase):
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
        garage_app.init_db()
        with garage_app.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registered','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gstin','29ABCDE1234F1Z5')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registration_type','Regular')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_state','Karnataka')")
            conn.execute(
                "INSERT INTO parts(part_no,name,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('SP-OK-18','Configured Oil',200,350,10,2,'spare_part',18,'27101980','Taxable','Configured','2026-12-27','2026-12-27')"
            )
            self.p_ok = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO parts(part_no,name,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('TYR-UNCFG','MRF Unconfigured Tyre',900,1200,4,1,'tyre',0,'','Not yet configured','GST configuration required','2026-12-27','2026-12-27')"
            )
            self.p_uncfg = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        garage_app.app.config["TESTING"] = True
        self.client = garage_app.app.test_client()

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        self.tmp.cleanup()

    def test_01_sales_billing_preserves_all_rows_and_shows_item_gst_link_on_422(self):
        resp = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Kiran Motors",
                "customer_phone": "9876543210",
                "customer_address": "Belagur Main Road",
                "sale_date": "2026-12-27",
                "payment_mode": "UPI",
                "document_type": "GST Tax Invoice",
                "discount_mode": "percent",
                "discount_value": "5",
                "advance": "250",
                "notes": "Urgent counter bill",
                "part_id": [str(self.p_ok), str(self.p_uncfg)],
                "qty": ["2", "1"],
                "rate": ["350", "1200"],
            },
        )
        self.assertEqual(resp.status_code, 422)
        html = resp.get_data(as_text=True)
        # All entered customer, payment, discount, notes, and both item rows preserved
        self.assertIn("Kiran Motors", html)
        self.assertIn("9876543210", html)
        self.assertIn("Belagur Main Road", html)
        self.assertIn("Urgent counter bill", html)
        self.assertIn("250.00", html)
        self.assertIn("MRF Unconfigured Tyre — GST configuration missing", html)
        self.assertIn("Edit Item GST Settings", html)
        self.assertIn(f"/tyres/{self.p_uncfg}/edit", html)
        # No invoice created and no stock deducted
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.p_ok,)).fetchone()[0]), 10.0)

        # Configure the tyre GST and resubmit -> succeeds once
        self.client.post(
            f"/tyres/{self.p_uncfg}/edit",
            data={
                "part_no": "TYR-UNCFG",
                "brand": "MRF",
                "model": "Zapper",
                "tyre_size": "90/90-12",
                "tube_type": "Tubeless",
                "position": "Rear",
                "purchase_price": "900",
                "sale_price": "1200",
                "tax_classification": "Taxable",
                "gst_rate": "28",
                "hsn_code": "40114010",
                "qty": "4",
                "min_qty": "1",
            },
        )
        ok_resp = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Kiran Motors",
                "customer_phone": "9876543210",
                "sale_date": "2026-12-27",
                "payment_mode": "UPI",
                "document_type": "GST Tax Invoice",
                "part_id": [str(self.p_ok), str(self.p_uncfg)],
                "qty": ["2", "1"],
                "rate": ["350", "1200"],
            },
            follow_redirects=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.p_ok,)).fetchone()[0]), 8.0)
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.p_uncfg,)).fetchone()[0]), 3.0)

    def test_02_insufficient_stock_preserves_values_and_reports_exact_available_qty(self):
        resp = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Suresh",
                "customer_phone": "9876543211",
                "sale_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "part_id": [str(self.p_ok)],
                "qty": ["15"],
                "rate": ["350"],
            },
        )
        self.assertEqual(resp.status_code, 422)
        html = resp.get_data(as_text=True)
        self.assertIn("Only 10 pcs are available. You entered 15.", html)
        self.assertIn("Suresh", html)
        self.assertIn('value="15"', html)

    def test_03_service_purchase_part_jobcard_and_settings_preserve_data_on_error(self):
        # Service Billing with invalid mobile -> preserves vehicle, parts, and labour rows
        sv_resp = self.client.post(
            "/services/new",
            data={
                "customer_name": "Arjun",
                "customer_phone": "12345",
                "vehicle_no": "KA16AB1234",
                "vehicle_model": "Activa 6G",
                "service_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "part_part_id": [str(self.p_ok)],
                "part_qty": ["1"],
                "part_rate": ["350"],
                "labour_name": ["Washing"],
                "labour_amount": ["120"],
                "labour_gst_rate": ["18"],
            },
        )
        self.assertEqual(sv_resp.status_code, 422)
        sv_html = sv_resp.get_data(as_text=True)
        self.assertIn("KA16AB1234", sv_html)
        self.assertIn("Washing", sv_html)
        self.assertIn("120.00", sv_html)

        # Purchase Entry with invalid mobile -> preserves supplier, items, and storage location
        pu_resp = self.client.post(
            "/purchases/new",
            data={
                "supplier_name": "Metro Distributors",
                "supplier_phone": "111",
                "purchase_date": "2026-12-27",
                "storage_store": "Main Store",
                "storage_rack": "R4",
                "part_id": [str(self.p_ok)],
                "qty": ["5"],
                "rate": ["210"],
            },
        )
        self.assertEqual(pu_resp.status_code, 422)
        pu_html = pu_resp.get_data(as_text=True)
        self.assertIn("Metro Distributors", pu_html)
        self.assertIn("Main Store", pu_html)
        self.assertIn("R4", pu_html)

        # Add Spare Part duplicate part_no -> preserves storage location & prices
        pa_resp = self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-OK-18",
                "name": "Duplicate Oil",
                "purchase_price": "220",
                "sale_price": "380",
                "qty": "5",
                "min_qty": "2",
                "storage_store": "Bay 3",
            },
        )
        self.assertEqual(pa_resp.status_code, 422)
        pa_html = pa_resp.get_data(as_text=True)
        self.assertIn("Duplicate Oil", pa_html)
        self.assertIn("Bay 3", pa_html)

        # Job Card with invalid registration -> preserves customer & model
        jc_resp = self.client.post(
            "/job-cards/new",
            data={
                "customer_name": "Mahesh",
                "registration_no": "BAD",
                "vehicle_model": "Pulsar 150",
                "job_card_date": "2026-12-27",
            },
        )
        self.assertEqual(jc_resp.status_code, 422)
        self.assertIn("Pulsar 150", jc_resp.get_data(as_text=True))

        # Business GST Settings with invalid GSTIN -> preserves legal business name
        gst_resp = self.client.post(
            "/settings/gst",
            data={
                "legal_business_name": "SWARNA GOWRI TEST",
                "gst_registration_type": "Regular",
                "gst_registered": "1",
                "gstin": "INVALID",
                "shop_state": "Karnataka",
            },
        )
        self.assertEqual(gst_resp.status_code, 422)
        self.assertIn("SWARNA GOWRI TEST", gst_resp.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
