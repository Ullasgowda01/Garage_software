"""Tests for GST Billing, CGST/SGST/IGST, Inclusive/Exclusive Basis & Flexible Discounts (Prompt 3)."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402


class GstBillingTests(unittest.TestCase):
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
        garage.set_setting("shop_state", "Karnataka")
        garage.set_setting("gst_registered", "1")
        garage.set_setting("gstin", "29ABCDE1234F1Z5")
        garage.app.config["TESTING"] = True
        self.client = garage.app.test_client()

        self.oil_id = self._create_part("OIL18", "Engine Oil", 1000.0, 18.0, 20)
        self.air_id = self._create_part("AIR05", "Air Filter", 500.0, 5.0, 20)
        self.brk_id = self._create_part("BRK05", "Brake Cable", 300.0, 5.0, 20)

    def tearDown(self):
        self.tmp.cleanup()

    def _create_part(self, part_no: str, name: str, price: float, gst: float, qty: int) -> int:
        with garage.db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (part_no, name, "Brand", "Spares", "pcs", price * 0.7, price, qty, 2, "spare_part", gst, "87141090", "Taxable", "2026-12-27 10:00:00", "2026-12-27 10:00:00"),
            )
            return int(cur.lastrowid)

    def _post_sale(self, **overrides):
        data = {
            "customer_name": "Ramesh",
            "customer_phone": "9845012345",
            "sale_date": "2026-12-27",
            "payment_mode": "Cash",
            "is_gst_bill": "1",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "discount_mode": "amount",
            "discount_value": "0",
            "advance": "0",
            "part_id": [str(self.oil_id), str(self.air_id), str(self.brk_id)],
            "qty": ["1", "1", "1"],
            "rate": ["1000", "500", "300"],
        }
        data.update(overrides)
        resp = self.client.post("/sales/new", data=data, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()

    def test_1_to_10_gst_non_gst_cgst_sgst_igst_discounts_inclusive_exclusive_advance(self):
        # 1, 3, 8, 9: GST Invoice, Intra-state (Karnataka), Exclusive, Partial advance 500
        b1 = self._post_sale(advance="500")
        self.assertEqual(b1["is_gst_bill"], 1)
        self.assertAlmostEqual(float(b1["subtotal"]), 1800.00)
        self.assertAlmostEqual(float(b1["taxable_total"]), 1800.00)
        self.assertAlmostEqual(float(b1["cgst_total"]), 110.00)
        self.assertAlmostEqual(float(b1["sgst_total"]), 110.00)
        self.assertAlmostEqual(float(b1["igst_total"]), 0.00)
        self.assertAlmostEqual(float(b1["tax_total"]), 220.00)
        self.assertAlmostEqual(float(b1["total"]), 2020.00)
        self.assertAlmostEqual(float(b1["advance"]), 500.00)

        # 2: Non-GST invoice keeps tax at 0 and preserves part GST rates
        b2 = self._post_sale(is_gst_bill="0")
        self.assertEqual(b2["is_gst_bill"], 0)
        self.assertAlmostEqual(float(b2["tax_total"]), 0.00)
        self.assertAlmostEqual(float(b2["total"]), 1800.00)
        with garage.db_conn() as conn:
            self.assertAlmostEqual(float(conn.execute("SELECT gst_rate FROM parts WHERE id=?", (self.oil_id,)).fetchone()["gst_rate"]), 18.0)

        # 4: Inter-state IGST (Karnataka -> Maharashtra)
        b4 = self._post_sale(place_of_supply="Maharashtra")
        self.assertAlmostEqual(float(b4["cgst_total"]), 0.00)
        self.assertAlmostEqual(float(b4["sgst_total"]), 0.00)
        self.assertAlmostEqual(float(b4["igst_total"]), 220.00)
        self.assertAlmostEqual(float(b4["total"]), 2020.00)

        # 5: Fixed amount discount ₹180 before GST (proportional across 18% and 5% lines)
        b5 = self._post_sale(discount_mode="amount", discount_value="180")
        self.assertEqual(b5["discount_mode"], "amount")
        self.assertAlmostEqual(float(b5["discount"]), 180.00)
        self.assertAlmostEqual(float(b5["taxable_total"]), 1620.00)
        self.assertAlmostEqual(float(b5["cgst_total"]), 99.00)
        self.assertAlmostEqual(float(b5["sgst_total"]), 99.00)
        self.assertAlmostEqual(float(b5["total"]), 1818.00)

        # 6: Percentage discount 10% = ₹180 before GST
        b6 = self._post_sale(discount_mode="percent", discount_value="10")
        self.assertEqual(b6["discount_mode"], "percent")
        self.assertAlmostEqual(float(b6["discount_value"]), 10.0)
        self.assertAlmostEqual(float(b6["discount"]), 180.00)
        self.assertAlmostEqual(float(b6["taxable_total"]), 1620.00)
        self.assertAlmostEqual(float(b6["cgst_total"]), 99.00)
        self.assertAlmostEqual(float(b6["sgst_total"]), 99.00)
        self.assertAlmostEqual(float(b6["total"]), 1818.00)

        # 7 & 10: GST-inclusive prices + Zero balance (advance = 1800)
        b7 = self._post_sale(gst_price_basis="inclusive", advance="1800")
        self.assertEqual(b7["gst_price_basis"], "inclusive")
        self.assertAlmostEqual(float(b7["taxable_total"]), 1609.36)
        self.assertAlmostEqual(float(b7["tax_total"]), 190.64)
        self.assertAlmostEqual(float(b7["total"]), 1800.00)
        self.assertAlmostEqual(float(b7["advance"]), 1800.00)

    def test_11_to_14_edits_historical_snapshots_tyre_and_part_gst_and_rollback(self):
        # Create a 28% GST tyre
        with garage.db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("TYR28", "MRF Tyre 90/90-12", "MRF", "Scooter", "pcs", 1000, 1500, 5, 1, "tyre", 28.0, "40114010", "Taxable", "2026-12-27 10:00:00", "2026-12-27 10:00:00"),
            )
            tyre_id = int(cur.lastrowid)

        # 13: Service invoice with 18% spare part + 28% tyre + 18% labour charge
        resp = self.client.post("/services/new", data={
            "customer_name": "Suresh",
            "customer_phone": "9888877777",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "Cash",
            "is_gst_bill": "1",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "discount_mode": "amount",
            "discount_value": "0",
            "advance": "0",
            "part_part_id": [str(self.oil_id), str(tyre_id)],
            "part_qty": ["1", "1"],
            "part_rate": ["1000", "1500"],
            "labour_name": ["Tyre Fitting"],
            "labour_amount": ["200"],
            "labour_gst_rate": ["18"],
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            svc = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
            # Tax = 1000*18% (180) + 1500*28% (420) + 200*18% (36) = 636.00; Total = 2700 + 636 = 3336.00
            self.assertAlmostEqual(float(svc["taxable_total"]), 2700.00)
            self.assertAlmostEqual(float(svc["cgst_total"]), 318.00)
            self.assertAlmostEqual(float(svc["sgst_total"]), 318.00)
            self.assertAlmostEqual(float(svc["total"]), 3336.00)

            # 12: Change master GST rate of oil_id to 12%; historical invoice must stay 18%
            conn.execute("UPDATE parts SET gst_rate=12 WHERE id=?", (self.oil_id,))

        # 11: Edit service invoice to 2 tyres and 10% discount; oil_id keeps its 18% snapshot
        self.client.post(f"/services/{svc['id']}/edit", data={
            "customer_name": "Suresh",
            "customer_phone": "9888877777",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "Cash",
            "is_gst_bill": "1",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "discount_mode": "percent",
            "discount_value": "10",
            "advance": "0",
            "part_part_id": [str(self.oil_id), str(tyre_id)],
            "part_qty": ["1", "2"],
            "part_rate": ["1000", "1500"],
            "labour_name": ["Tyre Fitting"],
            "labour_amount": ["200"],
            "labour_gst_rate": ["18"],
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            svc2 = conn.execute("SELECT * FROM services WHERE id=?", (svc["id"],)).fetchone()
            oil_line = conn.execute("SELECT gst_rate FROM service_items WHERE service_id=? AND part_id=?", (svc["id"], self.oil_id)).fetchone()
            tyre_stock = float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre_id,)).fetchone()["qty"])
        self.assertAlmostEqual(float(oil_line["gst_rate"]), 18.0)
        self.assertEqual(tyre_stock, 3.0)
        # Gross = 1000 + 3000 + 200 = 4200; 10% discount = 420; Taxable = 3780
        # GST = 900*18% (162) + 2700*28% (756) + 180*18% (32.40) = 950.40; Total = 4730.40
        self.assertAlmostEqual(float(svc2["discount"]), 420.00)
        self.assertAlmostEqual(float(svc2["taxable_total"]), 3780.00)
        self.assertAlmostEqual(float(svc2["tax_total"]), 950.40)
        self.assertAlmostEqual(float(svc2["total"]), 4730.40)

        # 14: Failed edit rollback (request 99 tyres > available 5)
        fail_resp = self.client.post(f"/services/{svc['id']}/edit", data={
            "customer_name": "Suresh",
            "customer_phone": "9888877777",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "Cash",
            "is_gst_bill": "1",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "discount_mode": "percent",
            "discount_value": "10",
            "advance": "0",
            "part_part_id": [str(tyre_id)],
            "part_qty": ["99"],
            "part_rate": ["1500"],
        }, follow_redirects=True)
        self.assertIn("Insufficient stock", fail_resp.get_data(as_text=True))
        with garage.db_conn() as conn:
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (tyre_id,)).fetchone()["qty"]), 3.0)
            self.assertAlmostEqual(float(conn.execute("SELECT total FROM services WHERE id=?", (svc["id"],)).fetchone()["total"]), 4730.40)


if __name__ == "__main__":
    unittest.main()
