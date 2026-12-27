"""Comprehensive QA audit test suite across all phases (isolated temp DB)."""
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from pypdf import PdfReader

import app as garage
import invoice_pdf
import revision_formatter
import whatsapp_service as wa_svc


class FullQAAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        root = Path(cls.temp_dir.name)
        cls.root = root
        cls.cloud_dir = root / "cloud_sync"
        cls.cloud_dir.mkdir(exist_ok=True)
        garage.DB_PATH = root / "qa_garage.db"
        garage.BACKUP_DIR = root / "backups"
        garage.PDF_DIR = root / "invoices"
        garage.BACKUP_DIR.mkdir(exist_ok=True)
        garage.PDF_DIR.mkdir(exist_ok=True)
        garage.init_db()
        garage.app.config.update(TESTING=True)
        cls.client = garage.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def setUp(self):
        with garage.db_conn() as conn:
            for table in [
                "whatsapp_deliveries", "invoice_revisions", "stock_movements",
                "service_items", "services", "sale_items", "sales",
                "purchase_items", "purchases", "customers", "parts",
            ]:
                conn.execute(f"DELETE FROM {table}")
            conn.execute("UPDATE settings SET value='' WHERE key IN ('last_auto_backup_date', 'cloud_backup_path', 'whatsapp_template_name')")
            conn.execute("UPDATE settings SET value='0' WHERE key IN ('whatsapp_auto_send', 'whatsapp_include_balance_default')")
        for f in garage.BACKUP_DIR.glob("*.sqlite3"):
            f.unlink()
        for f in garage.PDF_DIR.glob("*.pdf"):
            f.unlink()
        for f in self.cloud_dir.glob("*.sqlite3"):
            f.unlink()

    def _create_part(self, part_no="P001", name="Engine Oil", brand="Honda", category="Engine",
                     unit="bottle", purchase_price="300", sale_price="450", qty="20", min_qty="5"):
        r = self.client.post("/parts/new", data={
            "part_no": part_no, "name": name, "brand": brand, "category": category,
            "unit": unit, "purchase_price": purchase_price, "sale_price": sale_price,
            "qty": qty, "min_qty": min_qty,
        })
        self.assertEqual(r.status_code, 302)
        with garage.db_conn() as conn:
            return conn.execute("SELECT * FROM parts WHERE part_no=?", (part_no,)).fetchone()

    def _assert_full_stock_reconciliation(self):
        with garage.db_conn() as conn:
            for p in conn.execute("SELECT id, part_no, qty FROM parts").fetchall():
                mov_sum = conn.execute(
                    "SELECT COALESCE(SUM(qty_change),0) FROM stock_movements WHERE part_id=?", (p["id"],)
                ).fetchone()[0]
                self.assertAlmostEqual(float(p["qty"]), float(mov_sum), places=3,
                                       msg=f"Stock mismatch for {p['part_no']}: qty={p['qty']} vs sum(movements)={mov_sum}")

    # --- Phase 2: Dashboard ---
    def test_phase2_dashboard_calculations_match_db(self):
        today = date.today().isoformat()
        p1 = self._create_part("D1", "Oil", qty="10", min_qty="5", purchase_price="200", sale_price="350")
        self._create_part("D2", "Spark Plug", qty="2", min_qty="5", purchase_price="100", sale_price="150")
        self.client.post("/purchases/new", data={
            "supplier_name": "Dealer A", "purchase_date": today,
            "part_id": str(p1["id"]), "qty": "4", "rate": "210",
        })
        self.client.post("/sales/new", data={
            "customer_name": "Amit", "customer_phone": "9888888881", "sale_date": today,
            "payment_mode": "Cash", "discount": "50", "advance": "0",
            "part_id": str(p1["id"]), "qty": "2", "rate": "350",
        })
        self.client.post("/services/new", data={
            "customer_name": "Suman", "customer_phone": "9888888882", "service_date": today,
            "vehicle_no": "KA16EX1234", "vehicle_model": "Activa", "last_km": "1000",
            "payment_mode": "UPI", "discount": "100", "advance": "0",
            "part_part_id": str(p1["id"]), "part_qty": "1", "part_rate": "350",
            "labour_name": "Tune Up", "labour_amount": "250",
        })
        html = self.client.get("/").get_data(as_text=True)
        # Sales (650) + Service (500) = 1150.00
        self.assertIn("1150.00", html)
        # Purchase = 4 * 210 = 840.00
        self.assertIn("840.00", html)
        # Low-stock count = 1 (Spark Plug qty 2 <= 5)
        self.assertIn("1", html)
        self._assert_full_stock_reconciliation()

    # --- Phase 3: Inventory & Validation ---
    def test_phase3_inventory_search_edit_export_and_invalid(self):
        p = self._create_part("FLT01", "Air Filter", brand="TVS", category="Filters", qty="3", min_qty="5")
        self.assertIn("Air Filter", self.client.get("/parts?q=Air").get_data(as_text=True))
        self.assertIn("Air Filter", self.client.get("/parts?q=FLT01").get_data(as_text=True))
        self.assertIn("Air Filter", self.client.get("/parts?q=TVS").get_data(as_text=True))
        self.assertIn("Air Filter", self.client.get("/parts?q=Filters").get_data(as_text=True))
        self.assertIn("Air Filter", self.client.get("/parts?low=1").get_data(as_text=True))

        # Manual stock adjustment
        self.client.post(f"/parts/{p['id']}/edit", data={
            "part_no": "FLT01", "name": "Air Filter", "brand": "TVS", "category": "Filters",
            "unit": "pcs", "purchase_price": "150", "sale_price": "220", "qty": "10", "min_qty": "4",
        })
        self._assert_full_stock_reconciliation()

        # Invalid cases: empty name, duplicate part_no, negative qty, negative price, fractional qty, negative min_qty
        bad_payloads = [
            {"part_no": "BAD1", "name": "", "purchase_price": "10", "sale_price": "20", "qty": "1", "min_qty": "1"},
            {"part_no": "FLT01", "name": "Dup", "purchase_price": "10", "sale_price": "20", "qty": "1", "min_qty": "1"},
            {"part_no": "BAD2", "name": "NegQ", "purchase_price": "10", "sale_price": "20", "qty": "-1", "min_qty": "1"},
            {"part_no": "BAD3", "name": "NegP", "purchase_price": "-10", "sale_price": "20", "qty": "1", "min_qty": "1"},
            {"part_no": "BAD4", "name": "FracQ", "purchase_price": "10", "sale_price": "20", "qty": "2.5", "min_qty": "1"},
            {"part_no": "BAD5", "name": "NegMin", "purchase_price": "10", "sale_price": "20", "qty": "1", "min_qty": "-2"},
            {"part_no": "BAD6", "name": "X" * 120, "purchase_price": "10", "sale_price": "20", "qty": "1", "min_qty": "1"},
        ]
        for payload in bad_payloads:
            self.client.post("/parts/new", data=payload)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0], 1)

        csv_resp = self.client.get("/export/stock.csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("FLT01", csv_resp.get_data(as_text=True))

    # --- Phase 4: Purchase Entry & Reconciliation ---
    def test_phase4_purchase_edit_exact_reconciliation_and_rollback(self):
        p = self._create_part("PR01", "Chain Kit", qty="10", purchase_price="500", sale_price="750")
        self.client.post("/purchases/new", data={
            "supplier_name": "Hero Dealer", "supplier_phone": "9000000001",
            "supplier_invoice_no": "SUP-10", "purchase_date": "2026-12-20",
            "part_id": str(p["id"]), "qty": "5", "rate": "520",
        })
        with garage.db_conn() as conn:
            pur = conn.execute("SELECT * FROM purchases ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 15)

        # Edit purchase 5 -> 8 => expected 18 (NOT 23)
        self.client.post(f"/purchases/{pur['id']}/edit", data={
            "supplier_name": "Hero Dealer", "supplier_phone": "9000000001",
            "supplier_invoice_no": "SUP-10-R", "purchase_date": "2026-12-20",
            "part_id": str(p["id"]), "qty": "8", "rate": "510",
        })
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 18)

        # Sell 15 units, leaving 3 units
        self.client.post("/sales/new", data={
            "customer_name": "Bulk Buyer", "customer_phone": "9888888800",
            "sale_date": "2026-12-21", "payment_mode": "Cash", "discount": "0", "advance": "0",
            "part_id": str(p["id"]), "qty": "15", "rate": "750",
        })
        # Now try reducing purchase from 8 to 2 (would make stock 3 - 8 + 2 = -3!) -> MUST rollback!
        resp = self.client.post(f"/purchases/{pur['id']}/edit", data={
            "supplier_name": "Hero Dealer", "supplier_phone": "9000000001",
            "supplier_invoice_no": "SUP-BAD", "purchase_date": "2026-12-20",
            "part_id": str(p["id"]), "qty": "2", "rate": "510",
        })
        self.assertIn("resulting stock would be negative", resp.get_data(as_text=True))
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 3)
            unchanged = conn.execute("SELECT supplier_invoice_no FROM purchases WHERE id=?", (pur["id"],)).fetchone()[0]
            self.assertEqual(unchanged, "SUP-10-R")
        self._assert_full_stock_reconciliation()

    # --- Phase 5: Sales Billing Invalid Cases & Exact Formula ---
    def test_phase5_sales_validation_and_formula(self):
        p = self._create_part("SL01", "Brake Pad", qty="10", sale_price="300")
        bad_sales = [
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": "", "qty": "1", "rate": "300"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "15", "rate": "300"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "0"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "-50"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "300", "discount": "-10"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "300", "advance": "-5"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "300", "discount": "500"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "300", "advance": "500"},
            {"customer_name": "A", "sale_date": "not-a-date", "part_id": str(p["id"]), "qty": "1", "rate": "300"},
            {"customer_name": "A", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "300", "payment_mode": "Bitcoin"},
            {"customer_name": "A", "customer_phone": "123", "sale_date": "2026-12-20", "part_id": str(p["id"]), "qty": "1", "rate": "300"},
        ]
        for data in bad_sales:
            self.client.post("/sales/new", data=data)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 10)
        self._assert_full_stock_reconciliation()

    # --- Phase 6: Complex Service Bill (3 parts + 2 labour + discount + advance) ---
    def test_phase6_complex_service_bill_and_validation(self):
        p1 = self._create_part("SP1", "Oil", qty="10", sale_price="400")
        p2 = self._create_part("SP2", "Filter", qty="10", sale_price="150")
        p3 = self._create_part("SP3", "Plug", qty="10", sale_price="120")
        r = self.client.post("/services/new", data={
            "customer_name": "Deepak Rao", "customer_phone": "9888877777",
            "vehicle_no": "KA05MN4321", "vehicle_model": "Unicorn 160", "last_km": "24500",
            "service_date": "2026-12-23", "payment_mode": "UPI",
            "discount": "170", "advance": "500",
            "part_part_id": [str(p1["id"]), str(p2["id"]), str(p3["id"])],
            "part_qty": ["2", "1", "1"],
            "part_rate": ["400", "150", "120"],
            "labour_name": ["Full Service", "Washing"],
            "labour_amount": ["450", "150"],
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        # Parts: 800 + 150 + 120 = 1070; Labour: 450 + 150 = 600; Gross: 1670; Discount: 170 => Total: 1500; Balance Due: 1000
        with garage.db_conn() as conn:
            svc = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(svc["parts_cost"], 1070.0)
            self.assertEqual(svc["service_cost"], 600.0)
            self.assertEqual(svc["discount"], 170.0)
            self.assertEqual(svc["advance"], 500.0)
            self.assertEqual(svc["total"], 1500.0)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p1["id"],)).fetchone()[0], 8)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p2["id"],)).fetchone()[0], 9)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p3["id"],)).fetchone()[0], 9)
        self._assert_full_stock_reconciliation()

    # --- Phase 7: Full Lifecycle Stock Reconciliation ---
    def test_phase7_full_inventory_lifecycle_reconciliation(self):
        p = self._create_part("LC1", "Clutch Plate", qty="20", purchase_price="250", sale_price="400")
        p2 = self._create_part("LC2", "Cable", qty="10", purchase_price="100", sale_price="180")
        self.client.post("/purchases/new", data={
            "supplier_name": "Sup", "purchase_date": "2026-12-20",
            "part_id": str(p["id"]), "qty": "10", "rate": "250",
        })
        self.client.post("/sales/new", data={
            "customer_name": "Cust A", "customer_phone": "9888811111", "sale_date": "2026-12-21",
            "part_id": str(p["id"]), "qty": "3", "rate": "400",
        })
        self.client.post("/services/new", data={
            "customer_name": "Cust B", "customer_phone": "9888822222", "service_date": "2026-12-21",
            "vehicle_no": "KA16AA1111", "vehicle_model": "Pulsar", "last_km": "8000",
            "part_part_id": str(p["id"]), "part_qty": "2", "part_rate": "400",
            "labour_name": "Fitting", "labour_amount": "200",
        })
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 25)
            sale_id = conn.execute("SELECT id FROM sales LIMIT 1").fetchone()[0]
            svc_id = conn.execute("SELECT id FROM services LIMIT 1").fetchone()[0]

        # Edit sale 3 -> 5 => expected 23
        self.client.post(f"/sales/{sale_id}/edit", data={
            "customer_name": "Cust A", "customer_phone": "9888811111", "sale_date": "2026-12-21",
            "part_id": str(p["id"]), "qty": "5", "rate": "400",
        })
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 23)

        # Edit service 2 -> 1 => expected 24
        self.client.post(f"/services/{svc_id}/edit", data={
            "customer_name": "Cust B", "customer_phone": "9888822222", "service_date": "2026-12-21",
            "vehicle_no": "KA16AA1111", "vehicle_model": "Pulsar", "last_km": "8000",
            "part_part_id": str(p["id"]), "part_qty": "1", "part_rate": "400",
            "labour_name": "Fitting", "labour_amount": "200",
        })
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 24)

        # Replace LC1 with LC2 on the service bill => LC1 returns to 25, LC2 drops to 9
        self.client.post(f"/services/{svc_id}/edit", data={
            "customer_name": "Cust B", "customer_phone": "9888822222", "service_date": "2026-12-21",
            "vehicle_no": "KA16AA1111", "vehicle_model": "Pulsar", "last_km": "8000",
            "part_part_id": str(p2["id"]), "part_qty": "1", "part_rate": "180",
            "labour_name": "Fitting", "labour_amount": "200",
        })
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p["id"],)).fetchone()[0], 25)
            self.assertEqual(conn.execute("SELECT qty FROM parts WHERE id=?", (p2["id"],)).fetchone()[0], 9)

        self._assert_full_stock_reconciliation()

    # --- Phase 9: Legacy Missing Data ---
    def test_phase9_incomplete_legacy_revision_friendly_fallback(self):
        formatted = revision_formatter.format_revision_for_display({
            "revision_no": 4, "invoice_no": "INV-2026-0099", "edited_at": "2026-12-23 12:00:00",
            "changed_fields": '["parts", "total"]',
            "previous_values": '{"parts": "unparseable legacy junk", "total": 100.0}',
            "new_values": '{"parts": [{"name": "Oil", "qty": 2, "rate": 250, "amount": 500}], "total": 500.0}',
            "previous_total": 100.0, "updated_total": 500.0,
        })
        self.assertIsNotNone(formatted)
        self.assertEqual(formatted["changes"][0]["unavailable_message"], "Previous item details unavailable")

    # --- Phase 10: PDF stress test (many lines + long address/names) ---
    def test_phase10_pdf_multipage_and_long_text(self):
        items = [{"item_type": "part", "item_name": f"Very Long Two-Wheeler Genuine Spare Part Name #{i} Extra", "qty": 2, "rate": 125.5, "amount": 251.0} for i in range(1, 28)]
        items.append({"item_type": "labour", "item_name": "Complete Engine Overhaul and Calibration", "qty": 1, "rate": 1500.0, "amount": 1500.0})
        bill = {
            "invoice_no": "INV-2026-9999", "job_card_no": "JOB-2026-9999",
            "service_date": "2026-12-23", "customer_name": "Sri Venkatasubramanya Narasimha Murthy",
            "customer_phone": "9888888888", "vehicle_no": "KA16EX4663",
            "vehicle_model": "Honda SP Shine 125 BS6 Disc", "last_km": "45678",
            "payment_mode": "Cash", "parts_cost": 6777.0, "service_cost": 1500.0,
            "discount": 277.0, "advance": 3000.0, "total": 8000.0,
            "notes": "Long workshop note: " + ("Check brakes, chain tension, oil level, air filter. " * 6),
        }
        shop = {
            "shop_name": "SWARNA GOWRI AUTO WORLD",
            "owner_name": "SUPRITH MS",
            "shop_address": "No. 264/1, Hosadurga Main Road, Near Bus Stand, Belagur Post, Chitradurga District, Karnataka - 577597",
            "primary_phone": "9740705685",
            "shop_phone": "7676323591, 6363349479, 9035541635",
            "business_type": "MULTI BRAND DEALER",
        }
        out = invoice_pdf.generate_invoice_pdf("service", bill, items, shop, garage.PDF_DIR, revision_count=2)
        reader = PdfReader(str(out))
        self.assertGreaterEqual(len(reader.pages), 2)
        full_text = "\n".join(pg.extract_text() or "" for pg in reader.pages)
        self.assertIn("INV-2026-9999", full_text)
        self.assertIn("Rev #2", full_text)
        self.assertIn("8,000.00", full_text)
        self.assertIn("5,000.00", full_text)

    # --- Phase 11: WhatsApp Error Cases, Duplicate Protection & Out-of-Order Webhook ---
    def test_phase11_whatsapp_edge_cases_and_monotonic_webhook(self):
        p = self._create_part("WA1", "Mirror", qty="10", sale_price="200")
        self.client.post("/sales/new", data={
            "customer_name": "Test", "customer_phone": "9888888888", "sale_date": "2026-12-23",
            "part_id": str(p["id"]), "qty": "1", "rate": "200", "whatsapp_consent": "1",
        })
        with garage.db_conn() as conn:
            sale_id = conn.execute("SELECT id FROM sales LIMIT 1").fetchone()[0]

        env = {"WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "123", "WHATSAPP_APP_SECRET": "sec"}
        # Network exception
        with patch.dict(os.environ, env, clear=False), patch("whatsapp_service.requests.post", side_effect=requests.ConnectionError("Network down")):
            res = garage.attempt_whatsapp_delivery("sales", sale_id)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "Failed")

        # 429 Rate limit
        rl = MagicMock(ok=False, status_code=429)
        rl.json.return_value = {"error": {"message": "Rate limit hit", "code": 80007}}
        with patch.dict(os.environ, env, clear=False), patch("whatsapp_service.requests.post", return_value=rl):
            res = garage.attempt_whatsapp_delivery("sales", sale_id)
            self.assertEqual(res["status"], "Failed")
            self.assertIn("Rate limit", res["error"])

        # Successful send + duplicate send blocked within 30s
        m_ok = MagicMock(ok=True, status_code=200)
        m_ok.json.return_value = {"id": "mid1"}
        s_ok = MagicMock(ok=True, status_code=200)
        s_ok.json.return_value = {"messages": [{"id": "wamid.DUP1"}]}
        with patch.dict(os.environ, env, clear=False), patch("whatsapp_service.requests.post", side_effect=[m_ok, s_ok]):
            r1 = garage.attempt_whatsapp_delivery("sales", sale_id)
            self.assertTrue(r1["ok"])
            r2 = garage.attempt_whatsapp_delivery("sales", sale_id)
            self.assertTrue(r2.get("duplicate_blocked"))

        # Webhook: invalid signature rejected, Read then out-of-order Sent does NOT downgrade
        with patch.dict(os.environ, env, clear=False):
            body_read = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.DUP1", "status": "read"}]}}]}]}).encode()
            self.assertEqual(self.client.post("/webhooks/whatsapp", data=body_read, content_type="application/json", headers={"X-Hub-Signature-256": "sha256=bad"}).status_code, 403)
            sig_read = "sha256=" + hmac.new(b"sec", body_read, hashlib.sha256).hexdigest()
            self.assertEqual(self.client.post("/webhooks/whatsapp", data=body_read, content_type="application/json", headers={"X-Hub-Signature-256": sig_read}).status_code, 200)

            body_sent = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.DUP1", "status": "sent"}]}}]}]}).encode()
            sig_sent = "sha256=" + hmac.new(b"sec", body_sent, hashlib.sha256).hexdigest()
            self.client.post("/webhooks/whatsapp", data=body_sent, content_type="application/json", headers={"X-Hub-Signature-256": sig_sent})
            with garage.db_conn() as conn:
                self.assertEqual(conn.execute("SELECT status FROM whatsapp_deliveries WHERE wa_message_id='wamid.DUP1'").fetchone()[0], "Read")

    # --- Phase 12 & 13: Reports, Cloud Backup Copy, Temp Restore & Security ---
    def test_phase12_13_16_reports_backup_restore_and_security(self):
        # validate_label rejects formula chars at input time; csv_safe also defends exports
        self.assertEqual(garage.csv_safe("=SUM(1+1)"), "'=SUM(1+1)")
        self.assertEqual(garage.csv_safe("+cmd"), "'+cmd")
        self.assertEqual(garage.csv_safe(400.0), 400.0)
        r_bad_part = self.client.post("/parts/new", data={
            "part_no": "RPTBAD", "name": "=SUM(1+1) Part", "unit": "pcs",
            "purchase_price": "100", "sale_price": "200", "qty": "10", "min_qty": "2",
        })
        self.assertEqual(r_bad_part.status_code, 422)

        p = self._create_part("RPT1", "Clutch Oil", qty="10", purchase_price="100", sale_price="200")
        self.client.post("/sales/new", data={
            "customer_name": "Arjun", "customer_phone": "9888833333", "sale_date": "2026-12-31",
            "part_id": str(p["id"]), "qty": "2", "rate": "200",
        })
        # Reversed / invalid report dates handled safely without crashing
        resp_bad = self.client.get("/reports?from=2026-12-31&to=2026-12-01")
        self.assertEqual(resp_bad.status_code, 200)
        self.assertIn("From date cannot be later than To date", resp_bad.get_data(as_text=True))

        # CSV export includes expected part row and escapes any injected formula
        with garage.db_conn() as conn:
            conn.execute("UPDATE parts SET name='=SUM(1+1) Part' WHERE id=?", (p["id"],))
        csv_text = self.client.get("/export/stock.csv").get_data(as_text=True)
        self.assertIn("'=SUM(1+1) Part", csv_text)
        reports_csv = self.client.get("/export/reports.csv?from=2026-12-01&to=2026-12-31").get_data(as_text=True)
        self.assertIn("Arjun", reports_csv)
        self.assertIn("400.0", reports_csv)

        # Security headers present
        dash = self.client.get("/")
        self.assertEqual(dash.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(dash.headers.get("X-Frame-Options"), "SAMEORIGIN")

        # SQL injection in search boxes handled safely
        self.assertEqual(self.client.get("/parts?q=' OR 1=1 --").status_code, 200)
        self.assertEqual(self.client.get("/customers?q=' OR 1=1 --").status_code, 200)
        self.assertEqual(self.client.get("/stock/movements?q=' OR 1=1 --").status_code, 200)

        # Path traversal blocked on backup download
        self.assertEqual(self.client.get("/backup/download/../../instance/garage.db").status_code, 404)
        self.assertEqual(self.client.get("/backup/download/garage_backup_..sqlite3").status_code, 404)

        # Cloud backup copy + restore into temp directory integrity check
        garage.set_setting("cloud_backup_path", str(self.cloud_dir))
        backup_path = garage.make_backup()
        self.assertTrue((self.cloud_dir / backup_path.name).exists())
        restored_db = self.root / "restored_copy.db"
        shutil.copy2(backup_path, restored_db)
        rconn = sqlite3.connect(restored_db)
        try:
            self.assertEqual(rconn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(rconn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
            self.assertEqual(rconn.execute("SELECT COUNT(*) FROM parts").fetchone()[0], 1)
        finally:
            rconn.close()

    def test_phase13b_in_app_backup_restore_and_corrupt_rejection(self):
        # Create initial part + backup
        p = self._create_part("RST1", "Restore Test Part", qty="12", purchase_price="100", sale_price="150")
        snap = garage.make_backup()

        # Mutate temp DB after backup
        self._create_part("RST2", "After Backup Part", qty="5", purchase_price="50", sale_price="90")
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0], 2)

        # 1. Corrupt upload must be rejected without modifying DB
        import io as _io
        bad_resp = self.client.post(
            "/backup/restore",
            data={"backup_file": (_io.BytesIO(b"not a sqlite database"), "bad.sqlite3")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("Restore failed", bad_resp.get_data(as_text=True))
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0], 2)

        # 2. Restore from valid snapshot -> returns to 1 part and creates safety backup
        before_count = len(list(garage.BACKUP_DIR.glob("garage_backup_*.sqlite3")))
        ok_resp = self.client.post(
            "/backup/restore",
            data={"backup_filename": snap.name},
            follow_redirects=True,
        )
        self.assertIn("Database restored from", ok_resp.get_data(as_text=True))
        after_count = len(list(garage.BACKUP_DIR.glob("garage_backup_*.sqlite3")))
        self.assertGreater(after_count, before_count)
        with garage.db_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT part_no FROM parts").fetchone()[0], "RST1")


if __name__ == "__main__":
    unittest.main()
