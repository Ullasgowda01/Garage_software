"""Tests for Complete Job Card Management System (Parts 1-20)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402
from backup_migration.core import create_structured_backup, restore_structured_backup  # noqa: E402
from desktop.paths import ensure_data_layout  # noqa: E402


class _MockResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class JobCardTests(unittest.TestCase):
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

        with garage.db_conn() as conn:
            p1 = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,created_at,updated_at) "
                "VALUES('OIL1','Hero 4T Plus Oil','Hero','Oil','bottle',250,380,10,2,'spare_part','2026-12-27','2026-12-27')"
            )
            self.oil_id = int(p1.lastrowid)
            p2 = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,created_at,updated_at) "
                "VALUES('TYR1','MRF Zapper','MRF','Scooter','pcs',900,1400,5,1,'tyre','2026-12-27','2026-12-27')"
            )
            self.tyre_id = int(p2.lastrowid)

    def tearDown(self):
        for k in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_BUSINESS_ACCOUNT_ID"):
            os.environ.pop(k, None)
        self.tmp.cleanup()

    def _create_jc(self, **overrides):
        data = {
            "warranty_type": "Post Warranty",
            "job_card_date": "2026-12-27",
            "time_in": "10:15 AM",
            "customer_name": "Ramesh Kumar",
            "good_life_holder": "1",
            "customer_address": "Belagur Main Road",
            "mobile_number": "9845012345",
            "registration_no": "KA16EX4663",
            "vehicle_model": "Splendor Plus",
            "vehicle_colour": "Black",
            "km_reading": "15200",
            "engine_no": "HA10AG12345",
            "frame_no": "MBLHA1012345",
            "std_req_1": "1",
            "std_req_2": "1",
            "std_comp_1": "1",
            "additional_job_desc": ["Starting problem", "Brake noise"],
            "supervisor_comments": "Check chain slack and tappet sound.",
            "oil_change_required": "1",
            "oil_brand": "Hero Genuine Oil 4T Plus",
            "oil_type": "4T Mineral",
            "oil_grade": "10W-30",
            "oil_qty": "900 ml",
            "oil_part_id": str(self.oil_id),
            "fuel_level": "3/4",
            "accessories": ["Helmet", "Documents"],
            "dents_notes": "Minor dent on right shield",
            "scratches_notes": "Light scratch on visor",
            "dmg_dent_shield_right": "1",
            "dmg_scratch_visor": "1",
            "expected_delivery_date": "2026-12-27",
            "expected_delivery_time": "05:30 PM",
            "mechanic_name": "Ravi",
            "supervisor_name": "Suprith MS",
        }
        data.update(overrides)
        resp = self.client.post("/job-cards/new", data=data, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM job_cards ORDER BY id DESC LIMIT 1").fetchone()

    def test_a_to_d_sequential_numbering_lookup_inspection_and_no_stock_deduction(self):
        jc1 = self._create_jc()
        self.assertEqual(jc1["job_card_number"], 1)

        # Stock must NOT be deducted when creating a Job Card (even with oil_part_id linked)
        with garage.db_conn() as conn:
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.oil_id,)).fetchone()["qty"]), 10.0)

        # Cancel JC #1; next JC must still be #2 (never reuse cancelled numbers)
        self.client.post(f"/job-cards/{jc1['id']}/status", data={"status": "Cancelled", "remarks": "Customer postponed"}, follow_redirects=True)
        jc2 = self._create_jc(customer_name="Mahesh", mobile_number="9880011223", registration_no="KA12AB1234", vehicle_model="Activa 6G")
        self.assertEqual(jc2["job_card_number"], 2)

        # Lookup API finds existing vehicle & customer
        lk = self.client.get("/api/job-cards/lookup?q=KA12AB1234").get_json()
        self.assertEqual(len(lk["matches"]), 1)
        self.assertEqual(lk["matches"][0]["customer_name"], "Mahesh")

        # Status progression & activity history
        self.client.post(f"/job-cards/{jc2['id']}/status", data={"status": "Under Inspection", "operator_name": "Ravi"}, follow_redirects=True)
        with garage.db_conn() as conn:
            acts = conn.execute("SELECT * FROM job_card_activity_history WHERE job_card_id=? ORDER BY id ASC", (jc2["id"],)).fetchall()
            self.assertEqual(len(acts), 2)
            self.assertEqual(acts[1]["new_status"], "Under Inspection")

        # Dashboard & search work
        dash = self.client.get("/job-cards/dashboard").get_data(as_text=True)
        self.assertIn("Job Card Dashboard", dash)
        lst = self.client.get("/job-cards?q=2").get_data(as_text=True)
        self.assertIn("Mahesh", lst)

    def test_e_to_i_service_invoice_link_delivery_one_page_pdf_whatsapp_and_backup(self):
        jc = self._create_jc(
            customer_name="Sri Venkateshwara Long Name Customer Test",
            vehicle_model="Honda Activa 6G Deluxe Special Edition",
            std_req_1="1", std_req_2="1", std_req_3="1", std_req_4="1", std_req_5="1",
            std_req_6="1", std_req_7="1", std_req_8="1", std_req_9="1", std_req_10="1",
            std_req_11="1", std_req_12="1", std_req_13="1", std_req_14="1",
            std_comp_1="1", std_comp_2="1",
            additional_job_desc=["Complaint 1", "Complaint 2", "Complaint 3", "Complaint 4"],
        )

        # E: Create Service Invoice from Job Card (prefills customer & vehicle, deducts selected oil + tyre)
        svc_form = self.client.get(f"/services/new?job_card_id={jc['id']}").get_data(as_text=True)
        self.assertIn("Linked Job Card #1", svc_form)
        self.assertIn("Ramesh Kumar" if False else "Sri Venkateshwara", svc_form)

        svc_resp = self.client.post("/services/new", data={
            "job_card_id": str(jc["id"]),
            "customer_name": "Sri Venkateshwara Long Name Customer Test",
            "customer_phone": "9845012345",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Honda Activa 6G Deluxe Special Edition",
            "last_km": "15200",
            "service_date": "2026-12-27",
            "payment_mode": "Cash",
            "part_part_id": [str(self.oil_id), str(self.tyre_id)],
            "part_qty": ["1", "1"],
            "part_rate": ["380", "1400"],
            "labour_name": ["General Service"],
            "labour_amount": ["350"],
        }, follow_redirects=True)
        self.assertEqual(svc_resp.status_code, 200)

        with garage.db_conn() as conn:
            jc_after = conn.execute("SELECT * FROM job_cards WHERE id=?", (jc["id"],)).fetchone()
            self.assertIsNotNone(jc_after["linked_service_id"])
            # Invoice alone must NOT mark Job Card Delivered
            self.assertNotEqual(jc_after["status"], "Delivered")
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.oil_id,)).fetchone()["qty"]), 9.0)
            self.assertEqual(float(conn.execute("SELECT qty FROM parts WHERE id=?", (self.tyre_id,)).fetchone()["qty"]), 4.0)

        # Duplicate invoice creation from same Job Card is blocked
        dup_get = self.client.get(f"/services/new?job_card_id={jc['id']}", follow_redirects=True).get_data(as_text=True)
        self.assertIn("already has a linked service invoice", dup_get)

        # F: Explicit Delivery confirmation
        self.client.post(f"/job-cards/{jc['id']}/delivery", data={
            "actual_delivery_date": "2026-12-27",
            "actual_delivery_time": "06:00 PM",
            "supervisor_name": "Suprith MS",
            "delivery_feedback": "Smooth ride, satisfied.",
            "customer_acknowledged": "1",
            "mark_delivered": "1",
        }, follow_redirects=True)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT status FROM job_cards WHERE id=?", (jc["id"],)).fetchone()["status"], "Delivered")

        # G: One-page A4 portrait PDF verification
        pdf_resp = self.client.get(f"/job-cards/{jc['id']}/pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        pdf_bytes = pdf_resp.data
        pdf_resp.close()
        pdf_file = self.layout["job_cards_dir"] / f"JobCard_{jc['job_card_number']}.pdf"
        reader = PdfReader(str(pdf_file))
        self.assertEqual(len(reader.pages), 1)
        box = reader.pages[0].mediabox
        self.assertAlmostEqual(float(box.width), 595.28, delta=2.0)
        self.assertAlmostEqual(float(box.height), 841.89, delta=2.0)
        txt = reader.pages[0].extract_text() or ""
        self.assertIn("QUICK SERVICE JOB CARD", txt)
        self.assertIn("CUSTOMER RETENTION SLIP", txt)
        self.assertIn("DELIVERY FEEDBACK", txt)
        self.assertIn("KA16EX4663", txt)

        # H: Manual WhatsApp & mocked Cloud API Job Card sharing (no UPI QR)
        man = self.client.post(f"/job-cards/{jc['id']}/whatsapp/prepare-manual", json={}).get_json()
        self.assertTrue(man["ok"])
        self.assertTrue(Path(man["pdf_path"]).is_file())
        self.assertNotIn("qr_path", man)

        os.environ["WHATSAPP_ACCESS_TOKEN"] = "tok"
        os.environ["WHATSAPP_PHONE_NUMBER_ID"] = "123"
        os.environ["WHATSAPP_BUSINESS_ACCOUNT_ID"] = "456"
        with patch("whatsapp_service.requests.post") as mock_post:
            mock_post.side_effect = [
                _MockResp(200, {"id": "jc_media_1"}),
                _MockResp(200, {"messages": [{"id": "wamid.jc.1"}]}),
            ]
            wa_resp = self.client.post(f"/job-cards/{jc['id']}/whatsapp/send", data={"whatsapp_consent": "1"}, follow_redirects=True)
            self.assertIn("Accepted" if False else "Job Card PDF sent", wa_resp.get_data(as_text=True))

        # I: Backup & restore preserves Job Cards, delivery, sequence, and PDFs
        bkp = self.tmp_path / "jc_backup.sgbackup"
        manifest = create_structured_backup(self.layout, bkp)
        self.assertEqual(manifest["record_counts"]["job_cards"], 1)
        self.assertTrue(any(k.startswith("job_cards/") for k in manifest["checksums"]))

        restore_layout = ensure_data_layout(self.tmp_path / "restored_jc")
        res = restore_structured_backup(bkp, restore_layout, confirm=True)
        self.assertTrue(res["restored"])
        self.assertEqual(res["record_counts"]["job_cards"], 1)
        self.assertTrue((restore_layout["job_cards_dir"] / "JobCard_1.pdf").is_file())


if __name__ == "__main__":
    unittest.main()
