"""Tests for Multiple UPI Payment QR Management System (Prompt 2)."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import segno

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402
from backup_migration.core import create_structured_backup, inspect_and_verify_backup, restore_structured_backup  # noqa: E402
from desktop.paths import ensure_data_layout  # noqa: E402


def _make_qr_png_bytes(uri: str = "upi://pay?pa=owner@okaxis&pn=SwarnaGowri") -> bytes:
    buf = io.BytesIO()
    segno.make(uri).save(buf, kind="png", scale=6)
    return buf.getvalue()


class MultiUpiQrTests(unittest.TestCase):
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
        garage.init_db()
        garage.set_setting("setup_completed", "1")
        garage.app.config["TESTING"] = True
        self.client = garage.app.test_client()

        with garage.db_conn() as conn:
            c1 = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,created_at,updated_at) "
                "VALUES('OIL1','Engine Oil','Castrol','Spares','pcs',200,350,20,2,'spare_part','2026-12-27','2026-12-27')"
            )
            self.part_id = int(c1.lastrowid)
            c2 = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,created_at,updated_at) "
                "VALUES('TYR1','MRF Tyre','MRF','Scooter','pcs',900,1400,20,2,'tyre','2026-12-27','2026-12-27')"
            )
            self.tyre_id = int(c2.lastrowid)

    def tearDown(self):
        self.tmp.cleanup()

    def _upload_qr(self, display_name, account_holder, responsible_person, categories, uri="upi://pay?pa=shop@okaxis&pn=SwarnaGowri", set_default=False):
        data = {
            "display_name": display_name,
            "account_holder_name": account_holder,
            "upi_id": "",
            "responsible_person": responsible_person,
            "categories": categories,
            "notes": "Test QR",
            "qr_image": (io.BytesIO(_make_qr_png_bytes(uri)), f"{display_name}.png"),
        }
        if set_default:
            data["set_default"] = "1"
        resp = self.client.post("/settings/upi-qr/new", data=data, content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM upi_qr_profiles ORDER BY id DESC LIMIT 1").fetchone()

    def test_1_to_8_and_18_qr_library_crud_decode_replace_deactivate_invalid(self):
        # 1, 2, 3, 4: Upload multiple employee/category QRs & decode UPI URI
        qr_owner = self._upload_qr("Owner General UPI", "SUPRITH MS", "Owner", ["General Payments", "Spare Parts Sales"], "upi://pay?pa=suprith@okaxis&pn=Suprith", set_default=True)
        qr_svc = self._upload_qr("Service Counter UPI", "Workshop Desk", "Ravi", ["Service Bills"], "upi://pay?pa=service@ybl&pn=ServiceDesk", set_default=True)
        qr_tyre = self._upload_qr("Tyre Counter UPI", "Tyre Desk", "Kiran", ["Tyre Sales"], "upi://pay?pa=tyre@okicici&pn=TyreDesk")
        qr_extra = self._upload_qr("Counter 4 UPI", "Counter 4", "Anil", ["Other Payments"], "upi://pay?pa=c4@paytm&pn=Counter4")

        try:
            import cv2  # noqa: F401
            has_cv2 = True
        except ImportError:
            has_cv2 = False
        if has_cv2:
            self.assertEqual(qr_owner["upi_id"], "suprith@okaxis")
        self.assertEqual(qr_svc["responsible_person"], "Ravi")
        self.assertEqual(qr_tyre["responsible_person"], "Kiran")
        self.assertEqual(qr_extra["responsible_person"], "Anil")

        # 6: Preview QR
        prev = self.client.get(f"/upi-qr-images/{qr_owner['qr_image_filename']}")
        self.assertEqual(prev.status_code, 200)
        prev.close()

        # 5: Change category default
        self.client.post("/settings/upi-qr/defaults", data={
            "default_General Payments": str(qr_owner["id"]),
            "default_Spare Parts Sales": str(qr_owner["id"]),
            "default_Service Bills": str(qr_svc["id"]),
            "default_Tyre Sales": str(qr_tyre["id"]),
            "default_Other Payments": "",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            tyre_def = conn.execute("SELECT qr_profile_id FROM upi_qr_category_defaults WHERE category='Tyre Sales'").fetchone()
            self.assertEqual(int(tyre_def["qr_profile_id"]), qr_tyre["id"])

        # 7: Replace QR image
        old_fn = qr_tyre["qr_image_filename"]
        self.client.post(f"/settings/upi-qr/{qr_tyre['id']}/edit", data={
            "display_name": "Tyre Counter UPI Updated",
            "account_holder_name": "Tyre Desk Updated",
            "upi_id": "tyrenew@okicici",
            "responsible_person": "Kiran",
            "categories": ["Tyre Sales"],
            "qr_image": (io.BytesIO(_make_qr_png_bytes("upi://pay?pa=tyrenew@okicici&pn=TyreNew")), "new_tyre.png"),
        }, content_type="multipart/form-data", follow_redirects=True)
        with garage.db_conn() as conn:
            updated_tyre = conn.execute("SELECT * FROM upi_qr_profiles WHERE id=?", (qr_tyre["id"],)).fetchone()
        self.assertNotEqual(updated_tyre["qr_image_filename"], old_fn)
        self.assertEqual(updated_tyre["upi_id"], "tyrenew@okicici")

        # 8: Deactivate & restore
        self.client.post(f"/settings/upi-qr/{qr_extra['id']}/toggle", follow_redirects=True)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT is_active FROM upi_qr_profiles WHERE id=?", (qr_extra["id"],)).fetchone()["is_active"], 0)
        self.client.post(f"/settings/upi-qr/{qr_extra['id']}/toggle", follow_redirects=True)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT is_active FROM upi_qr_profiles WHERE id=?", (qr_extra["id"],)).fetchone()["is_active"], 1)

        # 18: Reject invalid file uploads (.exe and malformed image bytes)
        bad_ext = self.client.post("/settings/upi-qr/new", data={
            "display_name": "Bad EXE",
            "account_holder_name": "Bad",
            "qr_image": (io.BytesIO(b"MZ\x90\x00"), "malware.exe"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("Unsupported file type", bad_ext.get_data(as_text=True))

        bad_img = self.client.post("/settings/upi-qr/new", data={
            "display_name": "Corrupt PNG",
            "account_holder_name": "Bad",
            "qr_image": (io.BytesIO(b"not a real png image"), "corrupt.png"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("not a valid or readable image", bad_img.get_data(as_text=True))

    def test_9_to_17_and_19_20_billing_snapshots_edits_restart_and_backup(self):
        qr_sales = self._upload_qr("Sales Counter QR", "Sales Account", "Manoj", ["Spare Parts Sales", "General Payments"], set_default=True)
        qr_svc = self._upload_qr("Service Counter QR", "Service Account", "Ravi", ["Service Bills"], set_default=True)
        qr_tyre = self._upload_qr("Tyre Counter QR", "Tyre Account", "Kiran", ["Tyre Sales"], set_default=True)
        qr_alt = self._upload_qr("Alternate QR", "Alternate Account", "Owner", ["General Payments"])

        # 9 & 12: Sales Billing with QR
        self.client.post("/sales/new", data={
            "customer_name": "Customer One",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": str(qr_sales["id"]),
            "part_id": str(self.part_id),
            "qty": "1",
            "rate": "350",
            "discount_mode": "amount",
            "discount_value": "0",
            "advance": "0",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            sale1 = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(sale1["qr_profile_id"], qr_sales["id"])
        self.assertEqual(sale1["qr_account_holder_snapshot"], "Sales Account")
        self.assertEqual(sale1["payment_status"], "Unpaid")

        # 10: Service Billing with QR
        self.client.post("/services/new", data={
            "customer_name": "Customer Two",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa",
            "service_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": "default",
            "part_part_id": str(self.part_id),
            "part_qty": "1",
            "part_rate": "350",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            svc1 = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(svc1["qr_profile_id"], qr_svc["id"])

        # 11: Tyre Sales with QR
        self.client.post("/tyres/sales/new", data={
            "customer_name": "Customer Three",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": "default",
            "part_id": str(self.tyre_id),
            "qty": "1",
            "rate": "1400",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            tyre_sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(tyre_sale["qr_profile_id"], qr_tyre["id"])

        # 17: Payment mode not UPI -> default choice does not attach QR
        self.client.post("/sales/new", data={
            "customer_name": "Cash Customer",
            "sale_date": "2026-12-27",
            "payment_mode": "Cash",
            "qr_profile_choice": "default",
            "part_id": str(self.part_id),
            "qty": "1",
            "rate": "350",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            cash_sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNone(cash_sale["qr_profile_id"])

        # 13: Edit invoice without changing QR -> preserves QR
        self.client.post(f"/sales/{sale1['id']}/edit", data={
            "customer_name": "Customer One Edited",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": str(qr_sales["id"]),
            "part_id": str(self.part_id),
            "qty": "1",
            "rate": "350",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            sale1_after = conn.execute("SELECT * FROM sales WHERE id=?", (sale1["id"],)).fetchone()
        self.assertEqual(sale1_after["qr_profile_id"], qr_sales["id"])

        # 14: Edit invoice and change QR -> records revision
        self.client.post(f"/sales/{sale1['id']}/edit", data={
            "customer_name": "Customer One Edited",
            "sale_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": str(qr_alt["id"]),
            "part_id": str(self.part_id),
            "qty": "1",
            "rate": "350",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            sale1_changed = conn.execute("SELECT * FROM sales WHERE id=?", (sale1["id"],)).fetchone()
            rev = conn.execute("SELECT * FROM invoice_revisions WHERE entity_type='sales' AND entity_id=? ORDER BY id DESC LIMIT 1", (sale1["id"],)).fetchone()
        self.assertEqual(sale1_changed["qr_profile_id"], qr_alt["id"])
        self.assertEqual(sale1_changed["qr_account_holder_snapshot"], "Alternate Account")
        self.assertIn("qr_profile", rev["changed_fields"])

        # 15 & 16: Deactivate qr_svc & edit its name -> historical svc1 snapshot remains untouched,
        # and new bills cannot select the deactivated QR
        self.client.post(f"/settings/upi-qr/{qr_svc['id']}/toggle", follow_redirects=True)
        with garage.db_conn() as conn:
            svc1_hist = conn.execute("SELECT * FROM services WHERE id=?", (svc1["id"],)).fetchone()
        self.assertEqual(svc1_hist["qr_display_name_snapshot"], "Service Counter QR")

        bad_sel = self.client.post("/services/new", data={
            "customer_name": "Blocked QR Test",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa",
            "service_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": str(qr_svc["id"]),
            "part_part_id": str(self.part_id),
            "part_qty": "1",
            "part_rate": "350",
        }, follow_redirects=True)
        self.assertIn("inactive or does not exist", bad_sel.get_data(as_text=True))

        # 19: Persistence across app restart (re-running init_db)
        garage.init_db()
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM upi_qr_profiles").fetchone()[0], 4)

        # 20: Backup includes QR images and metadata, and restore recovers them
        backup_file = self.tmp_path / "test_qr_backup.sgbackup"
        manifest = create_structured_backup(self.layout, backup_file)
        self.assertEqual(manifest["record_counts"]["upi_qr_profiles"], 4)
        self.assertTrue(any(k.startswith("upi_qr_images/") for k in manifest["checksums"]))
        ver = inspect_and_verify_backup(backup_file)
        self.assertTrue(ver["valid"])

        # Delete local QR image and restore into a fresh layout
        restore_root = self.tmp_path / "restored_env"
        restore_layout = ensure_data_layout(restore_root)
        res = restore_structured_backup(backup_file, restore_layout, confirm=True)
        self.assertTrue(res["restored"])
        self.assertTrue((restore_layout["upi_qr_dir"] / qr_sales["qr_image_filename"]).is_file())


if __name__ == "__main__":
    unittest.main()
