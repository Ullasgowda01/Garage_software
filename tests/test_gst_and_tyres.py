"""Tests for Individual GST Rates & Complete Tyre Management (Prompt 2)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402


class GstAndTyreManagementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self.tmp.name)
        garage.DB_PATH = tmp_path / "test_garage.db"
        garage.BACKUP_DIR = tmp_path / "backups"
        garage.PDF_DIR = tmp_path / "invoices"
        garage.EXPORTS_DIR = tmp_path / "exports"
        garage.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        garage.PDF_DIR.mkdir(parents=True, exist_ok=True)
        garage.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        garage.init_db()
        garage.set_setting("setup_completed", "1")
        garage.app.config["TESTING"] = True
        self.client = garage.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _add_spare_part(self, part_no="OIL001", name="Engine Oil", gst_rate="18", tax_classification="Taxable", hsn_code="27101980", qty="10"):
        resp = self.client.post("/parts/new", data={
            "part_no": part_no,
            "name": name,
            "brand": "Castrol",
            "category": "Lubricants",
            "unit": "bottle",
            "purchase_price": "300",
            "sale_price": "450",
            "tax_classification": tax_classification,
            "gst_rate": gst_rate,
            "hsn_code": hsn_code,
            "qty": qty,
            "min_qty": "2",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM parts WHERE part_no=?", (part_no,)).fetchone()

    def _add_tyre(self, code="TYR-MRF-909012", brand="MRF", model="Nylogrip Zapper", size="90/90-12", tube_type="Tubeless", qty="6", min_qty="2", gst="28"):
        resp = self.client.post("/tyres/new", data={
            "part_no": code,
            "brand": brand,
            "manufacturer": f"{brand} Limited",
            "model": model,
            "tyre_size": size,
            "width": "90",
            "aspect_ratio": "90",
            "rim_diameter": "12",
            "vehicle_category": "Scooter",
            "tube_type": tube_type,
            "position": "Both",
            "supplier_name": "Metro Tyres",
            "purchase_price": "1100",
            "sale_price": "1450",
            "tax_classification": "Taxable",
            "gst_rate": gst,
            "hsn_code": "40114010",
            "qty": qty,
            "min_qty": min_qty,
            "notes": "All-weather grip",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            return conn.execute(
                "SELECT p.*, tp.model, tp.tyre_size, tp.tube_type FROM parts p JOIN tyre_profiles tp ON tp.part_id=p.id WHERE p.part_no=?",
                (code,),
            ).fetchone()

    def test_12_gst_rates_saved_retained_and_invoice_snapshot_preserved(self):
        oil = self._add_spare_part("OIL18", "Engine Oil", gst_rate="18", hsn_code="27101980", qty="10")
        air = self._add_spare_part("AIR05", "Air Filter", gst_rate="5", hsn_code="84213100", qty="10")
        exempt_item = self._add_spare_part("EXM00", "Wash Cloth", gst_rate="0", tax_classification="Exempt", hsn_code="", qty="5")

        self.assertAlmostEqual(float(oil["gst_rate"]), 18.0)
        self.assertAlmostEqual(float(air["gst_rate"]), 5.0)
        self.assertEqual(exempt_item["tax_classification"], "Exempt")

        # Quick-add spare part with GST inside purchase entry
        qc = self.client.post("/api/parts/quick-create", json={
            "part_no": "BRK05",
            "name": "Brake Cable",
            "brand": "Honda",
            "category": "Cables",
            "unit": "pcs",
            "purchase_price": "80",
            "sale_price": "120",
            "tax_classification": "Taxable",
            "gst_rate": "5",
            "hsn_code": "87141090",
        })
        self.assertEqual(qc.status_code, 201)
        self.assertAlmostEqual(float(qc.get_json()["gst_rate"]), 5.0)

        # Create a sales bill with OIL18 (at 18%)
        resp = self.client.post("/sales/new", data={
            "customer_name": "Kiran Rao",
            "customer_phone": "9845012345",
            "sale_date": "2026-12-27",
            "payment_mode": "Cash",
            "part_id": str(oil["id"]),
            "qty": "1",
            "rate": "450",
            "discount": "0",
            "advance": "0",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # Update master GST rate of OIL18 to 12%
        self.client.post(f"/parts/{oil['id']}/edit", data={
            "part_no": "OIL18",
            "name": "Engine Oil",
            "brand": "Castrol",
            "category": "Lubricants",
            "unit": "bottle",
            "purchase_price": "300",
            "sale_price": "450",
            "tax_classification": "Taxable",
            "gst_rate": "12",
            "hsn_code": "27101980",
            "qty": "9",
            "min_qty": "2",
        }, follow_redirects=True)

        # Historical invoice snapshot must remain 18%
        with garage.db_conn() as conn:
            sale_item = conn.execute("SELECT gst_rate, hsn_code FROM sale_items WHERE part_id=?", (oil["id"],)).fetchone()
            updated_part = conn.execute("SELECT gst_rate FROM parts WHERE id=?", (oil["id"],)).fetchone()
        self.assertAlmostEqual(float(sale_item["gst_rate"]), 18.0)
        self.assertEqual(sale_item["hsn_code"], "27101980")
        self.assertAlmostEqual(float(updated_part["gst_rate"]), 12.0)

        # Export CSV includes Product Type, GST %, HSN Code, Tax Classification
        csv_resp = self.client.get("/export/stock.csv")
        csv_text = csv_resp.get_data(as_text=True)
        self.assertIn("Product Type,Part / Tyre Code,Name", csv_text)
        self.assertIn("GST %,HSN Code,Tax Classification", csv_text)
        self.assertIn("Spare Part,OIL18", csv_text)

    def test_1_to_3_and_13_14_tyre_crud_search_duplicate_and_spare_isolation(self):
        spare = self._add_spare_part("SPK01", "Spark Plug", gst_rate="18", qty="10")
        tyre = self._add_tyre("TYR-CEAT-10090", brand="CEAT", model="Zoom Plus", size="100/90-17", qty="4", min_qty="2", gst="28")
        self.assertIsNotNone(tyre)
        self.assertEqual(tyre["item_kind"], "tyre")
        self.assertAlmostEqual(float(tyre["gst_rate"]), 28.0)

        # Edit tyre
        resp = self.client.post(f"/tyres/{tyre['id']}/edit", data={
            "part_no": "TYR-CEAT-10090",
            "brand": "CEAT",
            "manufacturer": "CEAT Limited",
            "model": "Zoom Plus F",
            "tyre_size": "100/90-17",
            "width": "100",
            "aspect_ratio": "90",
            "rim_diameter": "17",
            "vehicle_category": "Motorcycle",
            "tube_type": "Tubeless",
            "position": "Front",
            "supplier_name": "Metro Tyres",
            "purchase_price": "1500",
            "sale_price": "1950",
            "tax_classification": "Taxable",
            "gst_rate": "28",
            "hsn_code": "40114010",
            "qty": "4",
            "min_qty": "2",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Zoom Plus F", resp.get_data(as_text=True))

        # Search tyre by size, brand, model, code
        for query in ("100/90-17", "CEAT", "Zoom Plus F", "TYR-CEAT-10090"):
            s_resp = self.client.get(f"/tyres?q={query}")
            self.assertIn("TYR-CEAT-10090", s_resp.get_data(as_text=True))

        # Duplicate tyre prevention (different code, same brand+model+size+tube_type)
        dup_resp = self.client.post("/tyres/new", data={
            "part_no": "TYR-DUP-999",
            "brand": "CEAT",
            "manufacturer": "CEAT Limited",
            "model": "Zoom Plus F",
            "tyre_size": "100/90-17",
            "tube_type": "Tubeless",
            "position": "Front",
            "purchase_price": "1500",
            "sale_price": "1950",
            "tax_classification": "Taxable",
            "gst_rate": "28",
            "qty": "1",
            "min_qty": "1",
        }, follow_redirects=True)
        self.assertIn("already exists", dup_resp.get_data(as_text=True))

        # Existing spare-parts list excludes tyres; tyre list excludes spare parts
        parts_html = self.client.get("/parts").get_data(as_text=True)
        self.assertIn("Spark Plug", parts_html)
        self.assertNotIn("TYR-CEAT-10090", parts_html)

    def test_4_to_11_tyre_purchase_sales_service_edit_reconciliation_and_low_stock(self):
        tyre = self._add_tyre("TYR-TVS-909012", brand="TVS", model="Eurogrip", size="90/90-12", qty="2", min_qty="3", gst="28")

        # Low stock check (2 <= 3)
        dash_html = self.client.get("/tyres/dashboard").get_data(as_text=True)
        self.assertIn("TYR-TVS-909012", dash_html)
        low_html = self.client.get("/tyres?low=1").get_data(as_text=True)
        self.assertIn("TYR-TVS-909012", low_html)

        # 4. Receive tyre stock (+10 -> 12)
        pur_resp = self.client.post("/tyres/purchases/new", data={
            "supplier_name": "TVS Srichakra",
            "supplier_phone": "9880011223",
            "supplier_invoice_no": "TVS-881",
            "purchase_date": "2026-12-27",
            "part_id": str(tyre["id"]),
            "qty": "10",
            "rate": "1050",
        }, follow_redirects=True)
        self.assertEqual(pur_resp.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre["id"],)).fetchone()["qty"]), 12.0)

        # 5. Sell tyre via Tyre Sales (-3 -> 9)
        sale_resp = self.client.post("/tyres/sales/new", data={
            "customer_name": "Mahesh",
            "customer_phone": "9900112233",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "part_id": str(tyre["id"]),
            "qty": "3",
            "rate": "1400",
            "discount": "100",
            "advance": "0",
        }, follow_redirects=True)
        self.assertEqual(sale_resp.status_code, 200)
        with garage.db_conn() as conn:
            tyre_sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(tyre_sale["sale_channel"], "tyre")
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre["id"],)).fetchone()["qty"]), 9.0)

        # 8. Edit tyre sale from 3 to 5 (-2 more -> 7)
        edit_sale = self.client.post(f"/tyres/sales/{tyre_sale['id']}/edit", data={
            "customer_name": "Mahesh",
            "customer_phone": "9900112233",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "part_id": str(tyre["id"]),
            "qty": "5",
            "rate": "1400",
            "discount": "100",
            "advance": "0",
        }, follow_redirects=True)
        self.assertEqual(edit_sale.status_code, 200)
        with garage.db_conn() as conn:
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre["id"],)).fetchone()["qty"]), 7.0)

        # 6. Select tyre in Service Billing (-2 -> 5)
        svc_form_html = self.client.get("/services/new").get_data(as_text=True)
        self.assertIn("[Tyre]", svc_form_html)
        svc_resp = self.client.post("/services/new", data={
            "customer_name": "Arun",
            "customer_phone": "9811122233",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "Cash",
            "part_part_id": str(tyre["id"]),
            "part_qty": "2",
            "part_rate": "1450",
            "labour_name": "Tyre Fitting",
            "labour_amount": "100",
            "discount": "0",
            "advance": "0",
        }, follow_redirects=True)
        self.assertEqual(svc_resp.status_code, 200)
        with garage.db_conn() as conn:
            svc = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre["id"],)).fetchone()["qty"]), 5.0)

        # 9. Edit service invoice containing tyre from 2 to 1 (+1 -> 6)
        self.client.post(f"/services/{svc['id']}/edit", data={
            "customer_name": "Arun",
            "customer_phone": "9811122233",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "Cash",
            "part_part_id": str(tyre["id"]),
            "part_qty": "1",
            "part_rate": "1450",
            "labour_name": "Tyre Fitting",
            "labour_amount": "100",
            "discount": "0",
            "advance": "0",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre["id"],)).fetchone()["qty"]), 6.0)

        # 7. Select tyre in normal Sales Billing (-1 -> 5)
        sales_form_html = self.client.get("/sales/new").get_data(as_text=True)
        self.assertIn("[Tyre]", sales_form_html)
        self.client.post("/sales/new", data={
            "customer_name": "Walkin",
            "sale_date": "2026-12-27",
            "payment_mode": "Cash",
            "part_id": str(tyre["id"]),
            "qty": "1",
            "rate": "1450",
            "discount": "0",
            "advance": "0",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            final_qty = float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre["id"],)).fetchone()["qty"])
            ledger_sum = float(conn.execute("SELECT COALESCE(SUM(qty_change),0) FROM stock_movements WHERE part_id=?", (tyre["id"],)).fetchone()[0])
        self.assertEqual(final_qty, 5.0)
        self.assertEqual(ledger_sum, 5.0)

        # Verify Tyre Stock Movement & Tyre Reports pages render with data
        mov_html = self.client.get("/tyres/movements").get_data(as_text=True)
        self.assertIn("TYR-TVS-909012", mov_html)
        rep_html = self.client.get("/tyres/reports").get_data(as_text=True)
        self.assertIn("Tyre Reports", rep_html)


if __name__ == "__main__":
    unittest.main()
