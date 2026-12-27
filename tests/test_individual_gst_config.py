"""Tests for Individual GST Configuration for Spare Parts, Services & Purchases (Prompt 1)."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402
from backup_migration.core import create_structured_backup, restore_structured_backup  # noqa: E402
from desktop.paths import ensure_data_layout  # noqa: E402
from owner_auth import hash_pin  # noqa: E402


class IndividualGstConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.layout = ensure_data_layout(self.tmp_path)
        garage.INSTANCE_DIR = self.layout["data_root"]
        garage.DB_PATH = self.layout["db_path"]
        garage.BACKUP_DIR = self.layout["backups_dir"]
        garage.PDF_DIR = self.layout["invoices_dir"]
        garage.EXPORTS_DIR = self.layout["exports_dir"]
        garage.UPI_QR_DIR = self.layout["upi_qr_dir"]
        garage.JOB_CARDS_DIR = self.layout["job_cards_dir"]
        garage.init_db()
        garage.set_setting("setup_completed", "1")
        garage.app.config["TESTING"] = True
        self.client = garage.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_1_to_7_parts_gst_classifications_edit_and_quick_add(self):
        # 1: 5% GST part
        self.client.post("/parts/new", data={
            "part_no": "AIR05", "name": "Air Filter", "brand": "Hero", "category": "Filters", "unit": "pcs",
            "purchase_price": "100", "sale_price": "150",
            "tax_classification": "Taxable", "gst_rate": "5", "hsn_code": "84213100",
            "selling_price_basis": "exclusive", "tax_config_status": "Configured", "qty": "5", "min_qty": "1",
        }, follow_redirects=True)
        # 2: 18% GST part
        self.client.post("/parts/new", data={
            "part_no": "OIL18", "name": "Engine Oil", "brand": "Castrol", "category": "Oil", "unit": "bottle",
            "purchase_price": "250", "sale_price": "380",
            "tax_classification": "Taxable", "gst_rate": "18", "hsn_code": "27101980",
            "selling_price_basis": "inclusive", "tax_config_status": "Configured", "qty": "5", "min_qty": "1",
        }, follow_redirects=True)
        # 3: Exempt item
        self.client.post("/parts/new", data={
            "part_no": "EXM01", "name": "Exempt Item", "unit": "pcs",
            "purchase_price": "50", "sale_price": "80",
            "tax_classification": "Exempt", "gst_rate": "0", "qty": "2", "min_qty": "1",
        }, follow_redirects=True)
        # 4: Nil-rated item
        self.client.post("/parts/new", data={
            "part_no": "NIL01", "name": "Nil Rated Item", "unit": "pcs",
            "purchase_price": "50", "sale_price": "80",
            "tax_classification": "Nil-rated", "gst_rate": "0", "qty": "2", "min_qty": "1",
        }, follow_redirects=True)
        # 5: Unconfigured item
        self.client.post("/parts/new", data={
            "part_no": "UNC01", "name": "Pending GST Item", "unit": "pcs",
            "purchase_price": "50", "sale_price": "80",
            "tax_classification": "Not yet configured", "gst_rate": "0", "qty": "2", "min_qty": "1",
        }, follow_redirects=True)

        with garage.db_conn() as conn:
            p_air = conn.execute("SELECT * FROM parts WHERE part_no='AIR05'").fetchone()
            p_oil = conn.execute("SELECT * FROM parts WHERE part_no='OIL18'").fetchone()
            p_exm = conn.execute("SELECT * FROM parts WHERE part_no='EXM01'").fetchone()
            p_nil = conn.execute("SELECT * FROM parts WHERE part_no='NIL01'").fetchone()
            p_unc = conn.execute("SELECT * FROM parts WHERE part_no='UNC01'").fetchone()

        self.assertEqual(float(p_air["gst_rate"]), 5.0)
        self.assertEqual(float(p_oil["gst_rate"]), 18.0)
        self.assertEqual(p_oil["selling_price_basis"], "inclusive")
        self.assertEqual(p_exm["tax_classification"], "Exempt")
        self.assertEqual(p_nil["tax_classification"], "Nil-rated")
        self.assertEqual(p_unc["tax_config_status"], "GST configuration required")

        # 6: Edit GST percentage (e.g. decimal rate 12.5%)
        self.client.post(f"/parts/{p_air['id']}/edit", data={
            "part_no": "AIR05", "name": "Air Filter", "unit": "pcs",
            "purchase_price": "100", "sale_price": "150",
            "tax_classification": "Taxable", "gst_rate": "12.5", "hsn_code": "84213100",
            "selling_price_basis": "exclusive", "tax_config_status": "Configured", "qty": "5", "min_qty": "1",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            self.assertAlmostEqual(float(conn.execute("SELECT gst_rate FROM parts WHERE id=?", (p_air["id"],)).fetchone()["gst_rate"]), 12.5)

        # 7: Quick-add part through Purchase Entry
        qc = self.client.post("/api/parts/quick-create", json={
            "part_no": "BRK05", "name": "Brake Cable", "brand": "Hero", "category": "Cables", "unit": "pcs",
            "purchase_price": "70", "sale_price": "110",
            "tax_classification": "Taxable", "gst_rate": "5", "hsn_code": "87141090",
        })
        self.assertEqual(qc.status_code, 201)
        self.assertEqual(float(qc.get_json()["gst_rate"]), 5.0)

    def test_8_to_15_purchase_gst_service_master_gstin_pin_basis_history_and_backup(self):
        # Create a 5% sales-GST part
        self.client.post("/parts/new", data={
            "part_no": "PRT05", "name": "Brake Shoe", "unit": "pcs",
            "purchase_price": "100", "sale_price": "200",
            "tax_classification": "Taxable", "gst_rate": "5", "hsn_code": "87141090",
            "qty": "10", "min_qty": "1",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            part = conn.execute("SELECT * FROM parts WHERE part_no='PRT05'").fetchone()

        # 8: Purchase GST details (18% supplier purchase GST must NOT overwrite 5% sales GST)
        self.client.post("/purchases/new", data={
            "supplier_name": "Metro Distributors",
            "supplier_gstin": "29ABCDE1234F1Z5",
            "supplier_state": "Karnataka",
            "purchase_date": "2026-12-27",
            "part_id": [str(part["id"])],
            "qty": ["2"],
            "rate": ["100"],
            "purchase_gst_rate": ["18"],
            "purchase_hsn": ["87149999"],
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            pur = conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT 1").fetchone()
            pi = conn.execute("SELECT * FROM purchase_items WHERE purchase_id=?", (pur["id"],)).fetchone()
            part_after = conn.execute("SELECT * FROM parts WHERE id=?", (part["id"],)).fetchone()
        self.assertEqual(pur["supplier_gstin"], "29ABCDE1234F1Z5")
        self.assertAlmostEqual(float(pur["cgst_total"]), 18.0)
        self.assertAlmostEqual(float(pur["sgst_total"]), 18.0)
        self.assertAlmostEqual(float(pur["tax_total"]), 36.0)
        self.assertAlmostEqual(float(pi["purchase_gst_rate"]), 18.0)
        self.assertAlmostEqual(float(part_after["gst_rate"]), 5.0)

        # 9: Service charge GST master
        self.client.post("/settings/service-charges", data={
            "service_name": "Oil Change", "sac_code": "998729",
            "tax_classification": "Taxable", "gst_rate": "18", "default_amount": "150",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            sc = conn.execute("SELECT * FROM service_charges_master WHERE service_name='Oil Change'").fetchone()
        self.assertAlmostEqual(float(sc["gst_rate"]), 18.0)
        self.assertEqual(sc["sac_code"], "998729")

        # 10: GSTIN validation & Business GST settings
        bad_gstin = self.client.post("/settings/gst", data={
            "legal_business_name": "SWARNA GOWRI AUTO WORLD",
            "gst_registration_type": "Regular",
            "gst_registered": "1",
            "gstin": "INVALID",
            "shop_state": "Karnataka",
            "gst_price_basis": "exclusive",
        }, follow_redirects=True)
        self.assertIn("valid 15-character Indian GSTIN", bad_gstin.get_data(as_text=True))

        self.client.post("/settings/gst", data={
            "legal_business_name": "SWARNA GOWRI AUTO WORLD",
            "gst_registration_type": "Regular",
            "gst_registered": "1",
            "gstin": "29ABCDE1234F1Z5",
            "shop_state": "Karnataka",
            "gst_price_basis": "exclusive",
        }, follow_redirects=True)

        # 13 & 14: Exclusive invoice + historical snapshot preserved after part GST change
        self.client.post("/sales/new", data={
            "customer_name": "Kumar", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "is_gst_bill": "1", "place_of_supply": "Karnataka", "gst_price_basis": "exclusive",
            "part_id": str(part["id"]), "qty": "1", "rate": "200",
        }, follow_redirects=True)
        # 12: Inclusive invoice
        self.client.post("/sales/new", data={
            "customer_name": "Kumar Rao", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "is_gst_bill": "1", "place_of_supply": "Karnataka", "gst_price_basis": "inclusive",
            "part_id": str(part["id"]), "qty": "1", "rate": "210",
        }, follow_redirects=True)
        # Change part GST to 12%
        self.client.post(f"/parts/{part['id']}/edit", data={
            "part_no": "PRT05", "name": "Brake Shoe", "unit": "pcs",
            "purchase_price": "100", "sale_price": "200",
            "tax_classification": "Taxable", "gst_rate": "12", "hsn_code": "87141090",
            "qty": "10", "min_qty": "1",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            sales = conn.execute("SELECT * FROM sales ORDER BY id ASC").fetchall()
            s1_item = conn.execute("SELECT gst_rate FROM sale_items WHERE sale_id=?", (sales[0]["id"],)).fetchone()
        self.assertAlmostEqual(float(sales[0]["total"]), 210.0)
        self.assertAlmostEqual(float(sales[1]["total"]), 210.0)
        self.assertAlmostEqual(float(sales[1]["taxable_total"]), 200.0)
        self.assertAlmostEqual(float(s1_item["gst_rate"]), 5.0)

        # Composition business cannot issue ordinary GST tax invoice
        self.client.post("/settings/gst", data={
            "legal_business_name": "SWARNA GOWRI AUTO WORLD",
            "gst_registration_type": "Composition",
            "gst_registered": "1",
            "gstin": "29ABCDE1234F1Z5",
            "shop_state": "Karnataka",
            "gst_price_basis": "exclusive",
        }, follow_redirects=True)
        comp_resp = self.client.post("/sales/new", data={
            "customer_name": "Comp", "sale_date": "2026-12-27", "payment_mode": "Cash",
            "is_gst_bill": "1", "place_of_supply": "Karnataka",
            "part_id": str(part["id"]), "qty": "1", "rate": "200",
        }, follow_redirects=True)
        self.assertIn("Only a Regular GST-registered business can issue a GST tax invoice", comp_resp.get_data(as_text=True))

        # 11: Owner PIN protection on /settings/gst & /settings/service-charges
        garage.set_setting("owner_pin_hash", hash_pin("1234"))
        garage.app.config["TESTING"] = False
        try:
            r_gst = self.client.get("/settings/gst")
            self.assertEqual(r_gst.status_code, 302)
            self.assertIn("/owner/unlock", r_gst.location)
            r_sc = self.client.get("/settings/service-charges")
            self.assertEqual(r_sc.status_code, 302)
            self.assertIn("/owner/unlock", r_sc.location)
        finally:
            garage.app.config["TESTING"] = True

        # 15: Backup & restore preserve GST settings and service_charges_master
        bkp = self.tmp_path / "gst_cfg_backup.sgbackup"
        manifest = create_structured_backup(self.layout, bkp)
        self.assertEqual(manifest["record_counts"]["service_charges_master"], 1)
        restore_layout = ensure_data_layout(self.tmp_path / "restored_gst")
        res = restore_structured_backup(bkp, restore_layout, confirm=True)
        self.assertTrue(res["restored"])
        self.assertEqual(res["record_counts"]["service_charges_master"], 1)


if __name__ == "__main__":
    unittest.main()
