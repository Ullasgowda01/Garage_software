import tempfile
import unittest
from pathlib import Path

import app as garage_app


class GstVerificationCompleteTests(unittest.TestCase):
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
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_price_basis','exclusive')")
        garage_app.app.config["TESTING"] = True
        self.client = garage_app.app.test_client()

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        self.tmp.cleanup()

    def test_01_tyre_inclusive_price_basis_sync_and_mixed_gst_service_bill(self):
        # 1. Create a 5% spare part (exclusive)
        self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-AIR-01",
                "name": "Air Filter",
                "purchase_price": "150",
                "sale_price": "200",
                "qty": "10",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "5",
                "hsn_code": "84213100",
                "selling_price_basis": "exclusive",
            },
            follow_redirects=True,
        )
        # 2. Create an 18% tyre with price_basis = inclusive
        self.client.post(
            "/tyres/new",
            data={
                "part_no": "TYR-INC-18",
                "brand": "MRF",
                "model": "Zapper",
                "tyre_size": "90/90-12",
                "tube_type": "Tubeless",
                "position": "Rear",
                "purchase_price": "900",
                "sale_price": "1180",
                "qty": "10",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "hsn_code": "40114010",
                "price_basis": "inclusive",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            sp = conn.execute("SELECT * FROM parts WHERE part_no='SP-AIR-01'").fetchone()
            ty = conn.execute("SELECT * FROM parts WHERE part_no='TYR-INC-18'").fetchone()
            # Verify price_basis synced to parts.selling_price_basis
            self.assertEqual(ty["selling_price_basis"], "inclusive")

        # 3. Create intra-state Service Bill with 5% exclusive part (200) + 18% inclusive tyre (1180) + 18% labour (500), 10% discount
        # Independent math:
        #   Grosses: SP = 200.00, TY = 1180.00, LAB = 500.00 -> Subtotal = 1880.00
        #   10% discount = 188.00 -> Proportional allocs:
        #     SP: 188 * 200 / 1880 = 20.00 -> net = 180.00 (excl 5% -> taxable 180.00, tax 9.00, CGST 4.50, SGST 4.50, total 189.00)
        #     TY: 188 * 1180 / 1880 = 118.00 -> net = 1062.00 (incl 18% -> taxable 1062 / 1.18 = 900.00, tax 162.00, CGST 81.00, SGST 81.00, total 1062.00)
        #     LAB: remaining 188 - 20 - 118 = 50.00 -> net = 450.00 (excl 18% -> taxable 450.00, tax 81.00, CGST 40.50, SGST 40.50, total 531.00)
        #   Totals: Taxable = 1530.00, CGST = 126.00, SGST = 126.00, Tax = 252.00, Grand Total = 1782.00
        self.client.post(
            "/services/new",
            data={
                "customer_name": "Kiran",
                "customer_phone": "9876543210",
                "vehicle_no": "KA16AB1234",
                "vehicle_model": "Activa 6G",
                "service_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "gst_price_basis": "exclusive",
                "discount_mode": "percent",
                "discount_value": "10",
                "part_part_id": [str(sp["id"]), str(ty["id"])],
                "part_qty": ["1", "1"],
                "part_rate": ["200", "1180"],
                "labour_name": ["General Service"],
                "labour_amount": ["500"],
                "labour_gst_rate": ["18"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            sv = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
            self.assertAlmostEqual(sv["parts_cost"] + sv["service_cost"], 1880.00, places=2)
            self.assertAlmostEqual(sv["discount"], 188.00, places=2)
            self.assertAlmostEqual(sv["taxable_total"], 1530.00, places=2)
            self.assertAlmostEqual(sv["cgst_total"], 126.00, places=2)
            self.assertAlmostEqual(sv["sgst_total"], 126.00, places=2)
            self.assertAlmostEqual(sv["igst_total"], 0.00, places=2)
            self.assertAlmostEqual(sv["tax_total"], 252.00, places=2)
            self.assertAlmostEqual(sv["total"], 1782.00, places=2)

            # Edit service bill to inter-state Tamil Nadu with fixed discount 88.00 -> verify revision records tax & discount change
            self.client.post(
                f"/services/{sv['id']}/edit",
                data={
                    "customer_name": "Kiran",
                    "customer_phone": "9876543210",
                    "vehicle_no": "KA16AB1234",
                    "vehicle_model": "Activa 6G",
                    "service_date": "2026-12-27",
                    "payment_mode": "Cash",
                    "document_type": "GST Tax Invoice",
                    "place_of_supply": "Tamil Nadu",
                    "gst_price_basis": "exclusive",
                    "discount_mode": "amount",
                    "discount_value": "88",
                    "part_part_id": [str(sp["id"]), str(ty["id"])],
                    "part_qty": ["1", "1"],
                    "part_rate": ["200", "1180"],
                    "labour_name": ["General Service"],
                    "labour_amount": ["500"],
                    "labour_gst_rate": ["18"],
                },
                follow_redirects=True,
            )
            sv2 = conn.execute("SELECT * FROM services WHERE id=?", (sv["id"],)).fetchone()
            self.assertEqual(sv2["cgst_total"], 0.0)
            self.assertEqual(sv2["sgst_total"], 0.0)
            self.assertGreater(sv2["igst_total"], 0.0)
            rev = conn.execute("SELECT * FROM invoice_revisions WHERE entity_type='service' AND entity_id=? ORDER BY id DESC LIMIT 1", (sv["id"],)).fetchone()
            self.assertIsNotNone(rev)
            self.assertIn("place_of_supply", rev["changed_fields"])
            self.assertIn("discount_mode", rev["changed_fields"])

    def test_02_purchase_edit_preserves_and_recalculates_purchase_gst_only(self):
        self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-OIL-01",
                "name": "Engine Oil",
                "purchase_price": "300",
                "sale_price": "450",
                "qty": "5",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "hsn_code": "27101980",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            pid = conn.execute("SELECT id FROM parts WHERE part_no='SP-OIL-01'").fetchone()[0]

        # Create purchase with 12% supplier GST (different from 18% sales GST)
        self.client.post(
            "/purchases/new",
            data={
                "supplier_name": "Metro Lubricants",
                "supplier_invoice_no": "ML-101",
                "purchase_date": "2026-12-27",
                "supplier_gstin": "29ABCDE1234F1Z5",
                "supplier_state": "Karnataka",
                "part_id": [str(pid)],
                "qty": ["5"],
                "rate": ["300"],
                "purchase_gst_rate": ["12"],
                "purchase_hsn": ["27101980"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            pur = conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT 1").fetchone()
            self.assertAlmostEqual(pur["tax_total"], 180.00, places=2)
            self.assertAlmostEqual(pur["grand_total"], 1680.00, places=2)

        # Edit purchase: qty 5 -> 8, supplier_state -> Maharashtra (IGST 12% on 2400 = 288.00, grand_total = 2688.00)
        self.client.post(
            f"/purchases/{pur['id']}/edit",
            data={
                "supplier_name": "Metro Lubricants",
                "supplier_invoice_no": "ML-101",
                "purchase_date": "2026-12-27",
                "supplier_gstin": "27ABCDE1234F1Z5",
                "supplier_state": "Maharashtra",
                "part_id": [str(pid)],
                "qty": ["8"],
                "rate": ["300"],
                "purchase_gst_rate": ["12"],
                "purchase_hsn": ["27101980"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            pur2 = conn.execute("SELECT * FROM purchases WHERE id=?", (pur["id"],)).fetchone()
            part2 = conn.execute("SELECT * FROM parts WHERE id=?", (pid,)).fetchone()
            self.assertAlmostEqual(pur2["subtotal"], 2400.00, places=2)
            self.assertAlmostEqual(pur2["cgst_total"], 0.00, places=2)
            self.assertAlmostEqual(pur2["sgst_total"], 0.00, places=2)
            self.assertAlmostEqual(pur2["igst_total"], 288.00, places=2)
            self.assertAlmostEqual(pur2["tax_total"], 288.00, places=2)
            self.assertAlmostEqual(pur2["grand_total"], 2688.00, places=2)
            # Customer-facing sales GST rate remains 18% and stock is 5 + 8 = 13
            self.assertEqual(part2["gst_rate"], 18.0)
            self.assertEqual(part2["qty"], 13.0)


if __name__ == "__main__":
    unittest.main()
