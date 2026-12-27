import tempfile
import unittest
from pathlib import Path

import app as garage_app


class AddendumGstAndStorageTests(unittest.TestCase):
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
        garage_app.app.config["TESTING"] = True
        self.client = garage_app.app.test_client()

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        self.tmp.cleanup()

    def test_01_spare_part_storage_location_create_blank_receive_and_edit(self):
        # 1. Create spare part with all storage fields populated
        r1 = self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-LOC-01",
                "name": "Brake Pad",
                "purchase_price": "200",
                "sale_price": "300",
                "qty": "10",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "storage_store": "Main Store",
                "storage_rack": "R2",
                "storage_shelf": "S1",
                "storage_row": "3",
                "storage_col": "4",
                "storage_bin": "B1",
            },
            follow_redirects=True,
        )
        self.assertEqual(r1.status_code, 200)
        self.assertIn(b"Store: Main Store | Rack: R2 | Shelf: S1 | Row: 3 | Column: 4 | Bin: B1", r1.data)

        # 2. Create spare part with all storage fields blank
        r2 = self.client.post(
            "/parts/new",
            data={
                "part_no": "SP-NOLOC-02",
                "name": "Spark Plug",
                "purchase_price": "80",
                "sale_price": "120",
                "qty": "5",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "18",
            },
            follow_redirects=True,
        )
        self.assertEqual(r2.status_code, 200)
        with garage_app.db_conn() as conn:
            p1 = conn.execute("SELECT * FROM parts WHERE part_no='SP-LOC-01'").fetchone()
            p2 = conn.execute("SELECT * FROM parts WHERE part_no='SP-NOLOC-02'").fetchone()
            self.assertEqual(p1["storage_store"], "Main Store")
            self.assertEqual(p2["storage_store"], "")

        # 3. Receive more spare-part stock with location on purchase
        self.client.post(
            "/purchases/new",
            data={
                "supplier_name": "Auto Spares Co",
                "purchase_date": "2026-12-27",
                "part_id": [str(p2["id"])],
                "qty": ["7"],
                "rate": ["80"],
                "storage_store": "Bay 2",
                "storage_rack": "R5",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            pur = conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT 1").fetchone()
            p2_after = conn.execute("SELECT * FROM parts WHERE id=?", (p2["id"],)).fetchone()
            self.assertEqual(pur["storage_store"], "Bay 2")
            self.assertEqual(pur["storage_rack"], "R5")
            self.assertEqual(float(p2_after["qty"]), 12.0)
            self.assertEqual(p2_after["storage_store"], "Bay 2")

        # 4. Edit spare-part location and verify persistence & unchanged stock
        self.client.post(
            f"/parts/{p1['id']}/edit",
            data={
                "part_no": "SP-LOC-01",
                "name": "Brake Pad",
                "purchase_price": "200",
                "sale_price": "300",
                "qty": "10",
                "min_qty": "2",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "storage_store": "Annex",
                "storage_rack": "R9",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            p1_edit = conn.execute("SELECT * FROM parts WHERE id=?", (p1["id"],)).fetchone()
            self.assertEqual(p1_edit["storage_store"], "Annex")
            self.assertEqual(p1_edit["storage_rack"], "R9")
            self.assertEqual(float(p1_edit["qty"]), 10.0)

    def test_02_tyre_storage_location_create_blank_receive_and_edit(self):
        # 5. Create tyre with all location fields populated
        r1 = self.client.post(
            "/tyres/add-receive?mode=new",
            data={
                "entry_mode": "new",
                "part_no": "TYR-LOC-01",
                "brand": "MRF",
                "model": "Zapper",
                "tyre_size": "90/90-12",
                "tube_type": "Tubeless",
                "position": "Rear",
                "purchase_price": "900",
                "sale_price": "1200",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "qty": "4",
                "min_qty": "2",
                "storage_store": "Tyre Loft",
                "storage_rack": "TR1",
                "storage_shelf": "S2",
                "storage_row": "1",
                "storage_col": "2",
                "storage_bin": "TB3",
            },
            follow_redirects=True,
        )
        self.assertEqual(r1.status_code, 200)
        self.assertIn(b"Store: Tyre Loft | Rack: TR1 | Shelf: S2 | Row: 1 | Column: 2 | Bin: TB3", r1.data)

        # 6. Create tyre without location details
        r2 = self.client.post(
            "/tyres/add-receive?mode=new",
            data={
                "entry_mode": "new",
                "part_no": "TYR-NOLOC-02",
                "brand": "CEAT",
                "model": "Milaze",
                "tyre_size": "100/90-10",
                "tube_type": "Tubeless",
                "position": "Front",
                "purchase_price": "850",
                "sale_price": "1150",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "qty": "3",
                "min_qty": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(r2.status_code, 200)
        with garage_app.db_conn() as conn:
            t1 = conn.execute("SELECT * FROM parts WHERE part_no='TYR-LOC-01'").fetchone()
            t2 = conn.execute("SELECT * FROM parts WHERE part_no='TYR-NOLOC-02'").fetchone()
            self.assertEqual(t1["storage_store"], "Tyre Loft")
            self.assertEqual(t2["storage_store"], "")

        # 7. Receive tyre stock and verify location persistence
        self.client.post(
            "/tyres/add-receive?mode=receive",
            data={
                "entry_mode": "receive",
                "supplier_name": "Tyre Depot",
                "purchase_date": "2026-12-27",
                "part_id": [str(t2["id"])],
                "qty": ["5"],
                "rate": ["850"],
                "storage_store": "Tyre Bay",
                "storage_rack": "TR4",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            t2_after = conn.execute("SELECT * FROM parts WHERE id=?", (t2["id"],)).fetchone()
            self.assertEqual(float(t2_after["qty"]), 8.0)
            self.assertEqual(t2_after["storage_store"], "Tyre Bay")
            self.assertEqual(t2_after["storage_rack"], "TR4")

        # 8. Edit tyre location
        self.client.post(
            f"/tyres/{t1['id']}/edit",
            data={
                "part_no": "TYR-LOC-01",
                "brand": "MRF",
                "model": "Zapper",
                "tyre_size": "90/90-12",
                "tube_type": "Tubeless",
                "position": "Rear",
                "purchase_price": "900",
                "sale_price": "1200",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "qty": "4",
                "min_qty": "2",
                "storage_store": "Upper Loft",
                "storage_bin": "B9",
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            t1_edit = conn.execute("SELECT * FROM parts WHERE id=?", (t1["id"],)).fetchone()
            self.assertEqual(t1_edit["storage_store"], "Upper Loft")
            self.assertEqual(t1_edit["storage_bin"], "B9")
            self.assertEqual(float(t1_edit["qty"]), 4.0)

    def test_03_gst_warning_removed_and_eligibility_enforced(self):
        # 10. Normal billing screens must not show the old confusing warning
        for url in ("/sales/new", "/services/new", "/tyres/sales/new"):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertNotIn(b"Business GST registration is &#39;Regular&#39; (or unregistered)", resp.data)
            self.assertNotIn(b"Business GST registration is 'Regular' (or unregistered)", resp.data)

        # 11. Unregistered business attempting GST Tax Invoice is still blocked with a clear message
        with garage_app.db_conn() as conn:
            conn.execute(
                "INSERT INTO parts(part_no,name,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('SP-ELIG','Nut',10,20,10,1,'spare_part',18,'Taxable','Configured','2026-12-27','2026-12-27')"
            )
            pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        bad_resp = self.client.post(
            "/sales/new",
            data={
                "customer_name": "Test",
                "sale_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "part_id": [str(pid)],
                "qty": ["1"],
                "rate": ["20"],
            },
            follow_redirects=True,
        )
        self.assertNotIn(b"Business GST registration is &#39;Regular&#39; (or unregistered)", bad_resp.data)
        self.assertIn(b"Business GST registration is not enabled", bad_resp.data)
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
