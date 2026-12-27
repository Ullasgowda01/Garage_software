import io
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader

import app as garage_app


class RemainingImprovementsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_db = garage_app.DB_PATH
        self.orig_pdf = garage_app.PDF_DIR
        self.orig_bkp = garage_app.BACKUP_DIR
        self.orig_jc = garage_app.JOB_CARDS_DIR
        garage_app.DB_PATH = self.root / "garage.db"
        garage_app.PDF_DIR = self.root / "invoices"
        garage_app.BACKUP_DIR = self.root / "backups"
        garage_app.JOB_CARDS_DIR = self.root / "job_cards"
        for d in (garage_app.PDF_DIR, garage_app.BACKUP_DIR, garage_app.JOB_CARDS_DIR):
            d.mkdir(parents=True, exist_ok=True)
        garage_app.init_db()
        with garage_app.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registered','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gstin','29ABCDE1234F1Z5')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registration_type','Regular')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_state','Karnataka')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_price_basis','exclusive')")
            # Configure 2 of the 14 standard Job Card services in Service Charges Master
            conn.execute(
                "UPDATE service_charges_master SET default_amount=150, gst_rate=18, sac_code='998729' WHERE service_name='Engine Oil Level Check'"
            )
            conn.execute(
                "UPDATE service_charges_master SET default_amount=100, gst_rate=18, sac_code='998729' WHERE service_name='Air Filter Cleaning'"
            )
        garage_app.app.config["TESTING"] = True
        self.client = garage_app.app.test_client()

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        garage_app.JOB_CARDS_DIR = self.orig_jc
        self.tmp.cleanup()

    def test_01_global_stock_finder_search_locations_and_statuses(self):
        # Create spare part with full location, spare part with partial location, tyre with no location (derived width/aspect)
        self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-EXACT-1",
                "name": "Clutch Plate Set",
                "brand": "Honda",
                "category": "Clutch",
                "purchase_price": "400",
                "sale_price": "600",
                "qty": "12",
                "min_qty": "3",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "storage_store": "Main Store",
                "storage_rack": "R2",
                "storage_shelf": "S1",
                "storage_row": "3",
                "storage_col": "4",
                "storage_bin": "B12",
            },
        )
        self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-ZERO-2",
                "name": "Clutch Cable",
                "brand": "Hero",
                "purchase_price": "60",
                "sale_price": "100",
                "qty": "0",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "storage_store": "Bay 1",
            },
        )
        self.client.post(
            "/tyres/add-receive?mode=new",
            data={
                "entry_mode": "new",
                "part_no": "TYR-SF-909012",
                "brand": "MRF",
                "model": "Zapper",
                "tyre_size": "90/90-12",
                "tube_type": "Tubeless",
                "position": "Rear",
                "purchase_price": "900",
                "sale_price": "1200",
                "tax_classification": "Taxable",
                "gst_rate": "28",
                "qty": "2",
                "min_qty": "3",
            },
        )
        with garage_app.db_conn() as conn:
            t_prof = conn.execute("SELECT tp.* FROM tyre_profiles tp JOIN parts p ON p.id=tp.part_id WHERE p.part_no='TYR-SF-909012'").fetchone()
            self.assertEqual(t_prof["width"], "90")
            self.assertEqual(t_prof["aspect_ratio"], "90")
            self.assertEqual(t_prof["rim_diameter"], "12")

        # Exact part_no search
        r_exact = self.client.get("/stock-finder?q=SP-EXACT-1")
        self.assertEqual(r_exact.status_code, 200)
        self.assertIn(b"Clutch Plate Set", r_exact.data)
        self.assertIn(b"Main Store", r_exact.data)
        self.assertIn(b"B12", r_exact.data)
        self.assertIn(b"In Stock", r_exact.data)

        # Partial search showing zero stock warning
        r_zero = self.client.get("/stock-finder?q=Clutch")
        self.assertIn(b"Out of Stock", r_zero.data)
        self.assertIn(b"Out of stock (0 pcs available)", r_zero.data)

        # Tyre search by size with low stock & blank location
        r_tyre = self.client.get("/stock-finder?q=90/90-12")
        self.assertIn(b"TYR-SF-909012", r_tyre.data)
        self.assertIn(b"Low Stock", r_tyre.data)
        self.assertIn(b"Physical location not recorded.", r_tyre.data)

    def test_02_auto_gstin_local_counter_billing_and_customer_gstin_separation(self):
        with garage_app.db_conn() as conn:
            conn.execute(
                "INSERT INTO parts(part_no,name,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('SP-18','Oil Filter',100,200,20,2,'spare_part',18,'84212300','Taxable','Configured','2026-12-27','2026-12-27')"
            )
            pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Local counter sale without delivery address or customer state submitted
        self.client.post(
            "/sales/new",
            data={
                "customer_name": "Ramesh Traders",
                "customer_phone": "9876543210",
                "customer_gstin": "29ZZZDE1234F1Z9",
                "sale_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "part_id": [str(pid)],
                "qty": ["2"],
                "rate": ["200"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(sale["seller_gstin"], "29ABCDE1234F1Z5")
            self.assertEqual(sale["customer_gstin"], "29ZZZDE1234F1Z9")
            self.assertEqual(sale["place_of_supply"], "Karnataka")
            self.assertAlmostEqual(float(sale["cgst_total"]), 36.0)
            self.assertAlmostEqual(float(sale["sgst_total"]), 36.0)
            cust = conn.execute("SELECT * FROM customers WHERE id=?", (sale["customer_id"],)).fetchone()
            self.assertEqual(cust["gstin"], "29ZZZDE1234F1Z9")

        # Verify PDF includes supplier GSTIN and customer GSTIN separately
        pdf_resp = self.client.get(f"/sales/{sale['id']}/pdf")
        txt = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf_resp.data)).pages)
        self.assertIn("29ABCDE1234F1Z5", txt)
        self.assertIn("29ZZZDE1234F1Z9", txt)

    def test_03_job_card_required_jobs_auto_populate_service_charges_without_done_or_duplication(self):
        # Create Job Card with 2 Required standard jobs (indices 1 & 2)
        self.client.post(
            "/job-cards/new",
            data={
                "customer_name": "Vinay",
                "customer_phone": "9876543215",
                "registration_no": "KA16XY1111",
                "vehicle_model": "Splendor Plus",
                "job_card_date": "2026-12-27",
                "std_req_1": "1",
                "std_req_2": "1",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            jc = conn.execute("SELECT * FROM job_cards ORDER BY id DESC LIMIT 1").fetchone()

        # Opening Service Billing from Job Card pre-populates the 2 required jobs with master prices
        svc_form = self.client.get(f"/services/new?job_card_id={jc['id']}")
        self.assertEqual(svc_form.status_code, 200)
        self.assertIn(b"Engine Oil Level Check", svc_form.data)
        self.assertIn(b"Air Filter Cleaning", svc_form.data)
        self.assertIn(b"150.00", svc_form.data)
        self.assertIn(b"100.00", svc_form.data)

        # Save the Service Bill
        self.client.post(
            "/services/new",
            data={
                "job_card_id": str(jc["id"]),
                "customer_name": "Vinay",
                "customer_phone": "9876543215",
                "vehicle_no": "KA16XY1111",
                "vehicle_model": "Splendor Plus",
                "service_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "labour_name": ["Engine Oil Level Check", "Air Filter Cleaning"],
                "labour_amount": ["150", "100"],
                "labour_gst_rate": ["18", "18"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            sv = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
            self.assertAlmostEqual(float(sv["service_cost"]), 250.0)
            self.assertAlmostEqual(float(sv["tax_total"]), 45.0)
            self.assertAlmostEqual(float(sv["total"]), 295.0)
            # Done status on Job Card must NOT be falsely set to 1 by billing
            std_rows = conn.execute("SELECT * FROM job_card_standard_jobs WHERE job_card_id=? AND requested=1", (jc["id"],)).fetchall()
            self.assertTrue(all(int(r["completed"]) == 0 for r in std_rows))

        # Re-attempting conversion redirects to existing Service Invoice (prevents duplicate charges)
        dup_resp = self.client.get(f"/services/new?job_card_id={jc['id']}")
        self.assertEqual(dup_resp.status_code, 302)


if __name__ == "__main__":
    unittest.main()
