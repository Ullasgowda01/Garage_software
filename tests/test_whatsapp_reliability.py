"""Tests for WhatsApp PDF, Multiple UPI QR & Manual Sharing Reliability (Prompt 3)."""
import io
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import segno

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402
from desktop.launcher import DesktopBridge  # noqa: E402
from desktop.paths import ensure_data_layout  # noqa: E402


def _make_qr_png() -> bytes:
    buf = io.BytesIO()
    segno.make("upi://pay?pa=counter@okaxis&pn=WorkshopCounter").save(buf, kind="png", scale=5)
    return buf.getvalue()


class _MockResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class WhatsAppReliabilityTests(unittest.TestCase):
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
            p = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,created_at,updated_at) "
                "VALUES('OIL1','Engine Oil','Castrol','Spares','pcs',250,450,20,2,'spare_part','2026-12-27','2026-12-27')"
            )
            self.part_id = int(p.lastrowid)

        # Upload two QR profiles
        self.client.post("/settings/upi-qr/new", data={
            "display_name": "Service Desk QR",
            "account_holder_name": "SWARNA GOWRI SERVICE",
            "responsible_person": "Ravi",
            "categories": ["Service Bills"],
            "set_default": "1",
            "qr_image": (io.BytesIO(_make_qr_png()), "service_qr.png"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.client.post("/settings/upi-qr/new", data={
            "display_name": "Owner QR",
            "account_holder_name": "SUPRITH MS",
            "responsible_person": "Owner",
            "categories": ["General Payments"],
            "qr_image": (io.BytesIO(_make_qr_png()), "owner_qr.png"),
        }, content_type="multipart/form-data", follow_redirects=True)
        with garage.db_conn() as conn:
            qrs = conn.execute("SELECT * FROM upi_qr_profiles ORDER BY id ASC").fetchall()
            self.qr_svc_id = int(qrs[0]["id"])
            self.qr_owner_id = int(qrs[1]["id"])

    def tearDown(self):
        for k in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_BUSINESS_ACCOUNT_ID"):
            os.environ.pop(k, None)
        self.tmp.cleanup()

    def _create_service_bill(self, consent: bool = True, qr_choice: str = "default"):
        data = {
            "customer_name": "Kiran",
            "customer_phone": "9845012345",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": qr_choice,
            "part_part_id": str(self.part_id),
            "part_qty": "1",
            "part_rate": "450",
            "whatsapp_consent": "1" if consent else "0",
        }
        if not consent:
            data.pop("whatsapp_consent")
        self.client.post("/services/new", data=data, follow_redirects=True)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()

    def test_1_to_7_manual_outgoing_folder_qr_clipboard_and_explorer(self):
        bill = self._create_service_bill(consent=True, qr_choice=str(self.qr_svc_id))
        resp = self.client.post(f"/services/{bill['id']}/whatsapp/prepare-manual", json={"include_balance_due": False})
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertIn("https://wa.me/919845012345?text=", data["wa_url"])
        self.assertIn("Outgoing", data["outgoing_dir"])
        self.assertTrue(Path(data["pdf_path"]).is_file())
        self.assertGreater(Path(data["pdf_path"]).stat().st_size, 0)
        self.assertTrue(data["has_qr"])
        self.assertTrue(Path(data["qr_path"]).is_file())
        self.assertEqual(Path(data["qr_path"]).name, "UPI_Payment_QR.png")
        msg_file = Path(data["message_path"])
        self.assertTrue(msg_file.is_file())
        msg_text = msg_file.read_text(encoding="utf-8")
        self.assertIn(bill["invoice_no"], msg_text)
        self.assertIn("SWARNA GOWRI SERVICE", msg_text)
        self.assertIn("Please attach the invoice PDF and UPI payment QR image", data["instruction"])

        # DesktopBridge opens Outgoing folder, copies to clipboard, and opens WhatsApp URL
        bridge = DesktopBridge("http://127.0.0.1:5000", self.layout["exports_dir"], logging.getLogger("test"))
        with patch.object(bridge, "_copy_to_clipboard", return_value=True) as mock_clip, \
             patch("webbrowser.open") as mock_browser, \
             patch("desktop.launcher._open_in_os") as mock_explorer, \
             patch("urllib.request.urlopen") as mock_url:
            class _Resp:
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self):
                    import json
                    return json.dumps(data).encode("utf-8")
            mock_url.return_value = _Resp()
            res = bridge.prepare_manual_whatsapp("service", bill["id"], msg_text, False)
            self.assertTrue(res["ok"])
            mock_clip.assert_called_once()
            mock_browser.assert_called_once_with(data["wa_url"])
            mock_explorer.assert_called_once()
            opened_target = mock_explorer.call_args.args[0]
            self.assertEqual(Path(opened_target).resolve(), Path(data["outgoing_dir"]).resolve())

    def test_8_to_21_cloud_api_partial_retry_templates_revisions_and_no_false_status(self):
        os.environ["WHATSAPP_ACCESS_TOKEN"] = "test-token"
        os.environ["WHATSAPP_PHONE_NUMBER_ID"] = "123456789"
        os.environ["WHATSAPP_BUSINESS_ACCOUNT_ID"] = "987654321"

        # 16: Customer consent enforcement
        bill_nc = self._create_service_bill(consent=False, qr_choice=str(self.qr_svc_id))
        no_consent_resp = self.client.post(f"/services/{bill_nc['id']}/whatsapp/send", data={"message_text": "Hello"}, follow_redirects=True)
        self.assertIn("confirm customer consent", no_consent_resp.get_data(as_text=True))

        # 8, 9, 10, 11, 12, 14, 17, 20, 21: PDF succeeds, QR upload fails -> retry only QR
        bill = self._create_service_bill(consent=True, qr_choice=str(self.qr_svc_id))
        with patch("whatsapp_service.requests.post") as mock_post:
            mock_post.side_effect = [
                _MockResponse(200, {"id": "media_pdf_1"}),
                _MockResponse(200, {"messages": [{"id": "wamid.pdf.1"}]}),
                _MockResponse(500, {"error": {"message": "QR upload error"}}),
            ]
            res1 = self.client.post(f"/services/{bill['id']}/whatsapp/send", data={
                "whatsapp_consent": "1",
                "use_template": "1",
                "template_name": "invoice_doc_tpl",
                "message_text": "Hello Kiran",
            }, follow_redirects=True)
            self.assertIn("Partial WhatsApp delivery", res1.get_data(as_text=True))

        with garage.db_conn() as conn:
            rows = conn.execute("SELECT * FROM whatsapp_deliveries WHERE entity_type='service' AND entity_id=? ORDER BY id ASC", (bill["id"],)).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["attachment_type"], "document")
            self.assertEqual(rows[0]["status"], "Accepted by WhatsApp")
            self.assertNotIn(rows[0]["status"], ("Delivered", "Read"))
            self.assertEqual(rows[1]["attachment_type"], "image")
            self.assertEqual(rows[1]["status"], "Failed")
            failed_qr_id = int(rows[1]["id"])

        # 14: Retry ONLY the failed QR image (no duplicate PDF sent)
        with patch("whatsapp_service.requests.post") as mock_post:
            mock_post.side_effect = [
                _MockResponse(200, {"id": "media_qr_1"}),
                _MockResponse(200, {"messages": [{"id": "wamid.qr.1"}]}),
            ]
            retry_resp = self.client.post(f"/whatsapp/deliveries/{failed_qr_id}/retry", follow_redirects=True)
            self.assertIn("Retry succeeded", retry_resp.get_data(as_text=True))
            self.assertEqual(mock_post.call_count, 2)

        # 15: Duplicate-send protection within 30s for same revision
        dup_res = garage.attempt_whatsapp_delivery("service", bill["id"], send_document=True, send_qr=False)
        self.assertTrue(dup_res.get("duplicate_blocked"))

        # 13: QR succeeds, PDF fails
        bill2 = self._create_service_bill(consent=True, qr_choice=str(self.qr_svc_id))
        with patch("whatsapp_service.requests.post") as mock_post:
            mock_post.side_effect = [
                _MockResponse(500, {"error": {"message": "PDF upload failed"}}),
                _MockResponse(200, {"id": "media_qr_2"}),
                _MockResponse(200, {"messages": [{"id": "wamid.qr.2"}]}),
            ]
            res2 = garage.attempt_whatsapp_delivery("service", bill2["id"])
            self.assertTrue(res2["partial_success"])
            self.assertFalse(res2["doc_result"]["ok"])
            self.assertTrue(res2["qr_result"]["ok"])

        # 18 & 19: Edit invoice & change QR -> prepares latest Rev #1 PDF + new Owner QR
        self.client.post(f"/services/{bill['id']}/edit", data={
            "customer_name": "Kiran",
            "customer_phone": "9845012345",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Activa 6G",
            "service_date": "2026-12-27",
            "payment_mode": "UPI",
            "qr_profile_choice": str(self.qr_owner_id),
            "part_part_id": str(self.part_id),
            "part_qty": "2",
            "part_rate": "450",
        }, follow_redirects=True)
        rev_manual = self.client.post(f"/services/{bill['id']}/whatsapp/prepare-manual", json={}).get_json()
        self.assertTrue(rev_manual["ok"])
        self.assertIn("_rev1.pdf", rev_manual["pdf_filename"])
        self.assertIn("SUPRITH MS", rev_manual["qr_note"])


if __name__ == "__main__":
    unittest.main()
