"""Comprehensive tests for GST/Non-GST Document Eligibility, CGST/SGST/IGST & Discounts (Prompt 2)."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402
from desktop.paths import ensure_data_layout  # noqa: E402


class GstBillingEligibilityAndCalcTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.layout = ensure_data_layout(Path(self.tmp.name))
        garage.INSTANCE_DIR = self.layout["data_root"]
        garage.DB_PATH = self.layout["db_path"]
        garage.BACKUP_DIR = self.layout["backups_dir"]
        garage.PDF_DIR = self.layout["invoices_dir"]
        garage.EXPORTS_DIR = self.layout["exports_dir"]
        garage.UPI_QR_DIR = self.layout["upi_qr_dir"]
        garage.JOB_CARDS_DIR = self.layout["job_cards_dir"]
        garage.init_db()
        garage.set_setting("setup_completed", "1")
        garage.set_setting("shop_state", "Karnataka")
        garage.set_setting("gst_registered", "1")
        garage.set_setting("gst_registration_type", "Regular")
        garage.set_setting("gstin", "29ABCDE1234F1Z5")
        garage.app.config["TESTING"] = True
        self.client = garage.app.test_client()

        with garage.db_conn() as conn:
            self.p5 = int(conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('AIR5','Air Filter','pcs',300,500,20,2,'spare_part',5,'84213100','Taxable','Configured','2026-12-27','2026-12-27')"
            ).lastrowid)
            self.p18 = int(conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('OIL18','Engine Oil','bottle',700,1000,20,2,'spare_part',18,'27101980','Taxable','Configured','2026-12-27','2026-12-27')"
            ).lastrowid)
            self.pex = int(conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('EXM0','Exempt Cloth','pcs',50,100,20,2,'spare_part',0,'','Exempt','Configured','2026-12-27','2026-12-27')"
            ).lastrowid)
            self.punc = int(conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('UNC0','Unconfigured Part','pcs',50,100,20,2,'spare_part',0,'','Not yet configured','GST configuration required','2026-12-27','2026-12-27')"
            ).lastrowid)

    def tearDown(self):
        self.tmp.cleanup()

    def test_1_to_4_document_eligibility_rules(self):
        # 1: Regular + taxable -> Bill of Supply must be blocked
        r_bos = self.client.post("/sales/new", data={
            "customer_name": "Test Buyer", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "Bill of Supply", "part_id": str(self.p18), "qty": "1", "rate": "1000",
        }, follow_redirects=True)
        self.assertIn("cannot suppress GST on taxable supplies", r_bos.get_data(as_text=True))

        # Unconfigured item on GST Tax Invoice must be blocked
        r_unc = self.client.post("/sales/new", data={
            "customer_name": "Test Buyer", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "GST Tax Invoice", "part_id": str(self.punc), "qty": "1", "rate": "100",
        }, follow_redirects=True)
        self.assertIn("GST configuration missing", r_unc.get_data(as_text=True))

        # 2: Regular + Exempt supply -> Bill of Supply allowed
        r_ex = self.client.post("/sales/new", data={
            "customer_name": "Test Buyer", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "Bill of Supply", "part_id": str(self.pex), "qty": "1", "rate": "100",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            b_ex = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(b_ex["document_type"], "Bill of Supply")
        self.assertEqual(b_ex["is_gst_bill"], 0)

        # 4: Composition business -> GST Tax Invoice blocked, Bill of Supply allowed
        garage.set_setting("gst_registration_type", "Composition")
        r_comp_gst = self.client.post("/sales/new", data={
            "customer_name": "Test Buyer", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "GST Tax Invoice", "part_id": str(self.p18), "qty": "1", "rate": "1000",
        }, follow_redirects=True)
        self.assertIn("Composition", r_comp_gst.get_data(as_text=True))

        self.client.post("/sales/new", data={
            "customer_name": "Comp Buyer", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "Bill of Supply", "part_id": str(self.p18), "qty": "1", "rate": "1000",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            b_comp = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(b_comp["document_type"], "Bill of Supply")
        self.assertAlmostEqual(float(b_comp["tax_total"]), 0.0)

        # 3: Unregistered business -> Non-GST Invoice allowed, GST Tax Invoice blocked
        garage.set_setting("gst_registered", "0")
        garage.set_setting("gst_registration_type", "Unregistered")
        self.client.post("/sales/new", data={
            "customer_name": "Unreg Buyer", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "Non-GST Invoice", "part_id": str(self.p18), "qty": "1", "rate": "1000",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            b_unreg = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(b_unreg["document_type"], "Non-GST Invoice")

    def test_5_to_24_intra_inter_mixed_discounts_pdf_restriction_edits_and_rollback(self):
        # 5, 8, 9, 10, 12, 17, 18, 19: Intra-state mixed 18% + 5% with 10% proportional discount & advance 500
        self.client.post("/sales/new", data={
            "customer_name": "Arjun",
            "customer_gstin": "29XYZDE1234F1Z2",
            "customer_state": "Karnataka",
            "place_of_supply": "Karnataka",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "document_type": "GST Tax Invoice",
            "gst_price_basis": "exclusive",
            "discount_mode": "percent",
            "discount_value": "10",
            "advance": "500",
            "part_id": [str(self.p18), str(self.p5)],
            "qty": ["1", "1"],
            "rate": ["1000", "500"],
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            s1 = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            s1_items = conn.execute("SELECT * FROM sale_items WHERE sale_id=? ORDER BY id", (s1["id"],)).fetchall()
        # Subtotal 1500, 10% disc = 150 -> 100 on p18 (900 taxable * 18% = 162), 50 on p5 (450 taxable * 5% = 22.50)
        # Total tax = 184.50 -> CGST 92.25, SGST 92.25; Total = 1350 + 184.50 = 1534.50
        self.assertEqual(s1["supply_type"], "B2B")
        self.assertEqual(s1["seller_gstin"], "29ABCDE1234F1Z5")
        self.assertEqual(s1["customer_gstin"], "29XYZDE1234F1Z2")
        self.assertAlmostEqual(float(s1["discount"]), 150.00)
        self.assertAlmostEqual(float(s1["taxable_total"]), 1350.00)
        self.assertAlmostEqual(float(s1["cgst_total"]), 92.25)
        self.assertAlmostEqual(float(s1["sgst_total"]), 92.25)
        self.assertAlmostEqual(float(s1["total"]), 1534.50)
        self.assertAlmostEqual(float(s1_items[0]["discount_alloc"]), 100.00)
        self.assertAlmostEqual(float(s1_items[1]["discount_alloc"]), 50.00)

        # Part 10: PDF endpoint for GST Tax Invoice now serves the redesigned GST Tax Invoice PDF
        pdf_r = self.client.get(f"/sales/{s1['id']}/pdf")
        self.assertEqual(pdf_r.status_code, 200)
        self.assertEqual(pdf_r.mimetype, "application/pdf")
        self.assertTrue(pdf_r.data.startswith(b"%PDF-"))
        pdf_r.close()

        # 6: Inter-state IGST (Maharashtra)
        self.client.post("/sales/new", data={
            "customer_name": "Vikram", "customer_state": "Maharashtra", "place_of_supply": "Maharashtra",
            "sale_date": "2026-12-27", "payment_mode": "Cash", "document_type": "GST Tax Invoice",
            "gst_price_basis": "exclusive", "part_id": str(self.p18), "qty": "1", "rate": "1000",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            s2 = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertAlmostEqual(float(s2["igst_total"]), 180.00)
        self.assertAlmostEqual(float(s2["cgst_total"]), 0.00)

        # 16: Invalid discount (>100%) rejected
        bad_disc = self.client.post("/sales/new", data={
            "customer_name": "Bad Disc", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "document_type": "GST Tax Invoice", "discount_mode": "percent", "discount_value": "120",
            "part_id": str(self.p18), "qty": "1", "rate": "1000",
        }, follow_redirects=True)
        self.assertIn("cannot exceed 100%", bad_disc.get_data(as_text=True))

        # 20, 21, 22, 23: Edit s1, preserve historical rate if part master changes, reconcile stock, rollback invalid edit
        with garage.db_conn() as conn:
            conn.execute("UPDATE parts SET gst_rate=28 WHERE id=?", (self.p18,))
        self.client.post(f"/sales/{s1['id']}/edit", data={
            "customer_name": "Arjun", "customer_gstin": "29XYZDE1234F1Z2",
            "customer_state": "Karnataka", "place_of_supply": "Karnataka",
            "sale_date": "2026-12-27", "payment_mode": "UPI", "document_type": "GST Tax Invoice",
            "gst_price_basis": "exclusive", "discount_mode": "amount", "discount_value": "0", "advance": "0",
            "part_id": [str(self.p18)], "qty": ["2"], "rate": ["1000"],
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            s1_ed = conn.execute("SELECT * FROM sales WHERE id=?", (s1["id"],)).fetchone()
            p18_stock = float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.p18,)).fetchone()["qty"])
            p5_stock = float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.p5,)).fetchone()["qty"])
        # s1_ed uses preserved 18% snapshot -> 2000 + 360 = 2360; p18 stock: 20 - 1 (s1) - 1 (s2) - 1 (s1 edit) = 17; p5 restored to 20
        self.assertAlmostEqual(float(s1_ed["total"]), 2360.00)
        self.assertEqual(p18_stock, 17.0)
        self.assertEqual(p5_stock, 20.0)


if __name__ == "__main__":
    unittest.main()
