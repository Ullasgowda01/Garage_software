import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import app as garage_app
from backup_migration.core import create_structured_backup, restore_structured_backup


def _make_png_bytes(color=(12, 60, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


class TyreModuleP3Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_db = garage_app.DB_PATH
        self.orig_pdf_dir = garage_app.PDF_DIR
        self.orig_backup_dir = garage_app.BACKUP_DIR
        self.orig_tyre_img_dir = garage_app.TYRE_IMAGES_DIR
        self.orig_qr_dir = garage_app.UPI_QR_DIR

        garage_app.DB_PATH = self.root / "garage.db"
        garage_app.PDF_DIR = self.root / "invoices"
        garage_app.BACKUP_DIR = self.root / "backups"
        garage_app.TYRE_IMAGES_DIR = self.root / "tyre_images"
        garage_app.UPI_QR_DIR = self.root / "upi_qr_images"
        for d in (garage_app.PDF_DIR, garage_app.BACKUP_DIR, garage_app.TYRE_IMAGES_DIR, garage_app.UPI_QR_DIR):
            d.mkdir(parents=True, exist_ok=True)

        garage_app.init_db()
        with garage_app.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registered','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gstin','29ABCDE1234F1Z5')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registration_type','Regular')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_state','Karnataka')")
            conn.execute(
                "INSERT INTO upi_qr_profiles(profile_code,display_name,account_holder_name,upi_id,qr_image_filename,categories,is_active,created_at,updated_at) "
                "VALUES('QR-TYRE-01','Tyre Counter QR','Suprith MS','suprith@upi','','[\"tyre_sales\"]',1,'2026-12-27','2026-12-27')"
            )
            qr_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT OR REPLACE INTO upi_qr_category_defaults(category,qr_profile_id) VALUES('tyre_sales',?)",
                (qr_id,),
            )

        garage_app.app.config["TESTING"] = True
        self.client = garage_app.app.test_client()

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf_dir
        garage_app.BACKUP_DIR = self.orig_backup_dir
        garage_app.TYRE_IMAGES_DIR = self.orig_tyre_img_dir
        garage_app.UPI_QR_DIR = self.orig_qr_dir
        self.tmp.cleanup()

    def _add_tyre(self, code="TYR-MRF-909012", brand="MRF", model="Zapper", size="90/90-12", qty="10", gst="18"):
        return self.client.post(
            "/tyres/new",
            data={
                "part_no": code,
                "brand": brand,
                "manufacturer": f"{brand} Ltd",
                "model": model,
                "tyre_size": size,
                "vehicle_category": "Scooter",
                "width": "90",
                "aspect_ratio": "90",
                "rim_diameter": "12",
                "tube_type": "Tubeless",
                "position": "Both",
                "ply_rating": "4PR",
                "load_index": "54",
                "speed_rating": "J",
                "batch_or_mfg_date": "4226",
                "warranty_duration": "24 Months",
                "purchase_price": "900",
                "sale_price": "1200",
                "tax_classification": "Taxable",
                "gst_rate": gst,
                "hsn_code": "40114010",
                "qty": qty,
                "min_qty": "3",
                "product_image": (io.BytesIO(_make_png_bytes()), "tyre.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )

    def test_01_tyre_crud_image_search_filters_and_dashboard(self):
        r1 = self._add_tyre("TYR-MRF-909012", "MRF", "Zapper", "90/90-12", qty="10", gst="18")
        self.assertEqual(r1.status_code, 200)
        self._add_tyre("TYR-CEAT-1009010", "CEAT", "Milaze", "100/90-10", qty="0", gst="28")

        with garage_app.db_conn() as conn:
            t1 = conn.execute("SELECT * FROM parts p JOIN tyre_profiles tp ON tp.part_id=p.id WHERE p.part_no='TYR-MRF-909012'").fetchone()
            self.assertEqual(t1["ply_rating"], "4PR")
            self.assertEqual(t1["warranty_duration"], "24 Months")
            self.assertTrue(t1["image_path"].endswith(".png"))

        # Edit tyre
        r_edit = self.client.post(
            f"/tyres/{t1['id']}/edit",
            data={
                "part_no": "TYR-MRF-909012",
                "brand": "MRF",
                "manufacturer": "MRF Ltd",
                "model": "Zapper Plus",
                "tyre_size": "90/90-12",
                "vehicle_category": "Scooter",
                "tube_type": "Tubeless",
                "position": "Front",
                "purchase_price": "950",
                "sale_price": "1250",
                "tax_classification": "Taxable",
                "gst_rate": "18",
                "qty": "10",
                "min_qty": "3",
            },
            follow_redirects=True,
        )
        self.assertEqual(r_edit.status_code, 200)
        self.assertIn(b"Zapper Plus", r_edit.data)

        # Search by brand, size, code and stock_status filters
        self.assertIn(b"TYR-MRF-909012", self.client.get("/tyres?q=MRF").data)
        self.assertIn(b"TYR-CEAT-1009010", self.client.get("/tyres?q=100/90-10").data)
        self.assertNotIn(b"TYR-CEAT-1009010", self.client.get("/tyres?stock_status=available").data)
        self.assertIn(b"TYR-CEAT-1009010", self.client.get("/tyres?stock_status=out").data)

        # Dashboard shows out of stock and valuation
        dash = self.client.get("/tyres/dashboard")
        self.assertEqual(dash.status_code, 200)
        self.assertIn(b"Out-of-stock tyres", dash.data)

    def test_02_tyre_purchase_quick_create_edit_and_reconciliation(self):
        self._add_tyre("TYR-MRF-01", "MRF", "Nylogrip", "90/90-12", qty="10", gst="18")
        # Quick create second tyre
        q_resp = self.client.post(
            "/api/tyres/quick-create",
            json={
                "part_no": "TYR-TVS-02",
                "brand": "TVS",
                "model": "Eurogrip",
                "tyre_size": "3.00-18",
                "tube_type": "Tube",
                "purchase_price": 800,
                "sale_price": 1100,
                "tax_classification": "Taxable",
                "gst_rate": 18,
            },
        )
        self.assertEqual(q_resp.status_code, 201)
        t2_id = q_resp.get_json()["id"]
        with garage_app.db_conn() as conn:
            t1_id = conn.execute("SELECT id FROM parts WHERE part_no='TYR-MRF-01'").fetchone()[0]

        # Multi-tyre purchase with supplier GST
        p_resp = self.client.post(
            "/tyres/purchases/new",
            data={
                "supplier_name": "Karnataka Tyre Distributors",
                "supplier_invoice_no": "TD-1001",
                "purchase_date": "2026-12-27",
                "supplier_gstin": "29ABCDE1234F1Z5",
                "supplier_state": "Karnataka",
                "part_id": [str(t1_id), str(t2_id)],
                "qty": ["5", "4"],
                "rate": ["900", "800"],
                "purchase_gst_rate": ["18", "18"],
                "purchase_hsn": ["40114010", "40114010"],
            },
            follow_redirects=True,
        )
        self.assertEqual(p_resp.status_code, 200)
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (t1_id,)).fetchone()[0], 15.0)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (t2_id,)).fetchone()[0], 4.0)
            pur_id = conn.execute("SELECT id FROM purchases ORDER BY id DESC LIMIT 1").fetchone()[0]

        # Edit purchase: change t1 from 5 to 8 -> stock should become 18 (not 23)
        self.client.post(
            f"/tyres/purchases/{pur_id}/edit",
            data={
                "supplier_name": "Karnataka Tyre Distributors",
                "supplier_invoice_no": "TD-1001",
                "purchase_date": "2026-12-27",
                "part_id": [str(t1_id), str(t2_id)],
                "qty": ["8", "4"],
                "rate": ["900", "800"],
                "purchase_gst_rate": ["18", "18"],
                "purchase_hsn": ["40114010", "40114010"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (t1_id,)).fetchone()[0], 18.0)

    def test_03_tyre_sales_billing_service_jobcard_fitment_reports_and_backup(self):
        self._add_tyre("TYR-A", "MRF", "Zapper", "90/90-12", qty="10", gst="18")
        self._add_tyre("TYR-B", "CEAT", "Zoom", "100/90-17", qty="8", gst="28")
        with garage_app.db_conn() as conn:
            ta = conn.execute("SELECT id FROM parts WHERE part_no='TYR-A'").fetchone()[0]
            tb = conn.execute("SELECT id FROM parts WHERE part_no='TYR-B'").fetchone()[0]
            qr_id = conn.execute("SELECT id FROM upi_qr_profiles LIMIT 1").fetchone()[0]

        # Separate Tyre Sale with GST Tax Invoice, % discount, UPI QR
        s_resp = self.client.post(
            "/tyres/sales/new",
            data={
                "customer_name": "Ramesh",
                "customer_phone": "9876543210",
                "sale_date": "2026-12-27",
                "payment_mode": "UPI",
                "qr_profile_choice": str(qr_id),
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "gst_price_basis": "exclusive",
                "discount_mode": "percent",
                "discount_value": "10",
                "advance": "500",
                "part_id": [str(ta), str(tb)],
                "qty": ["2", "1"],
                "rate": ["1200", "1500"],
            },
            follow_redirects=True,
        )
        self.assertEqual(s_resp.status_code, 200)
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (ta,)).fetchone()[0], 8.0)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (tb,)).fetchone()[0], 7.0)
            sale_row = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(sale_row["sale_channel"], "tyre")
            self.assertEqual(sale_row["qr_profile_id"], qr_id)
            self.assertEqual(sale_row["discount_mode"], "percent")

        # Edit tyre sale: change ta qty from 2 to 1 -> stock becomes 9 (no duplicate deduction)
        self.client.post(
            f"/tyres/sales/{sale_row['id']}/edit",
            data={
                "customer_name": "Ramesh",
                "customer_phone": "9876543210",
                "sale_date": "2026-12-27",
                "payment_mode": "UPI",
                "qr_profile_choice": str(qr_id),
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "gst_price_basis": "exclusive",
                "discount_mode": "amount",
                "discount_value": "100",
                "advance": "500",
                "part_id": [str(ta)],
                "qty": ["1"],
                "rate": ["1200"],
            },
            follow_redirects=True,
        )
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (ta,)).fetchone()[0], 9.0)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (tb,)).fetchone()[0], 8.0)

        # Normal Sales Billing & Service Billing include tyres
        self.assertIn(b"[Tyre]", self.client.get("/sales/new").data)
        self.assertIn(b"[Tyre]", self.client.get("/services/new").data)

        # Service Billing deducts tyre stock
        sv_resp = self.client.post(
            "/services/new",
            data={
                "customer_name": "Suresh",
                "customer_phone": "9876543211",
                "vehicle_no": "KA16AB1234",
                "vehicle_model": "Activa 6G",
                "service_date": "2026-12-27",
                "payment_mode": "Cash",
                "document_type": "GST Tax Invoice",
                "place_of_supply": "Karnataka",
                "part_part_id": [str(ta)],
                "part_qty": ["1"],
                "part_rate": ["1200"],
                "labour_name": ["Tyre Fitting"],
                "labour_amount": ["150"],
                "labour_gst_rate": ["18"],
            },
            follow_redirects=True,
        )
        self.assertEqual(sv_resp.status_code, 200)
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (ta,)).fetchone()[0], 8.0)

        # Job Card creation never deducts stock
        jc_resp = self.client.post(
            "/job-cards/new",
            data={
                "customer_name": "Mahesh",
                "customer_phone": "9876543212",
                "registration_no": "KA16XY9999",
                "vehicle_model": "Pulsar 150",
                "job_card_date": "2026-12-27",
                "customer_complaints": "Replace rear tyre 100/90-17",
            },
            follow_redirects=True,
        )
        self.assertEqual(jc_resp.status_code, 200)
        with garage_app.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (tb,)).fetchone()[0], 8.0)

        # Tyre Fitment record
        fit_resp = self.client.post(
            "/tyres/fitments",
            data={
                "vehicle_reg": "KA16AB1234",
                "customer_name": "Suresh",
                "part_id": str(ta),
                "position": "Rear",
                "fitting_date": "2026-12-27",
                "serial_no": "SN-998877",
            },
            follow_redirects=True,
        )
        self.assertEqual(fit_resp.status_code, 200)
        self.assertIn(b"KA16AB1234", fit_resp.data)

        # Reports & CSV exports
        rep = self.client.get("/tyres/reports?from=2026-12-01&to=2026-12-31")
        self.assertEqual(rep.status_code, 200)
        self.assertIn(b"Daily tyre sales", rep.data)
        self.assertIn(b"MRF", rep.data)
        self.assertEqual(self.client.get("/export/tyres.csv").status_code, 200)
        self.assertEqual(self.client.get("/export/tyre-reports.csv?from=2026-12-01&to=2026-12-31").status_code, 200)

        # Backup & Restore includes tyre_profiles, tyre_fitments, and tyre_images
        layout = {
            "db_path": garage_app.DB_PATH,
            "backups_dir": garage_app.BACKUP_DIR,
            "invoices_dir": garage_app.PDF_DIR,
            "upi_qr_dir": garage_app.UPI_QR_DIR,
            "tyre_images_dir": garage_app.TYRE_IMAGES_DIR,
            "logs_dir": self.root / "logs",
        }
        bkp = create_structured_backup(layout, self.root / "tyre_test.sgbackup")
        bkp_path = Path(bkp["archive_path"])
        self.assertTrue(bkp_path.exists())
        restore_dir = self.root / "restored"
        restore_dir.mkdir()
        r_layout = {
            "db_path": restore_dir / "garage.db",
            "backups_dir": restore_dir / "backups",
            "invoices_dir": restore_dir / "invoices",
            "upi_qr_dir": restore_dir / "upi_qr_images",
            "tyre_images_dir": restore_dir / "tyre_images",
            "logs_dir": restore_dir / "logs",
        }
        res = restore_structured_backup(bkp_path, r_layout, confirm=True)
        self.assertGreaterEqual(res["record_counts"]["tyre_profiles"], 2)
        self.assertGreaterEqual(res["record_counts"]["tyre_fitments"], 1)
        self.assertTrue(any(r_layout["tyre_images_dir"].iterdir()))


if __name__ == "__main__":
    unittest.main()
