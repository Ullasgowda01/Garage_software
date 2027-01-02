import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader

import app as garage_app


class SelectableTaxAndCleanupTests(unittest.TestCase):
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

        garage_app.app.testing = True
        garage_app.init_db()
        self.client = garage_app.app.test_client()

        with garage_app.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_name','SWARNA GOWRI AUTO WORLD')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registered','1')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gst_registration_type','Regular')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('gstin','29ABCDE1234F1Z5')")
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('shop_state','Karnataka')")
            conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('TAX-18','Taxable Oil','ltr',200,400,20,2,'spare_part',18,'27101980','Taxable','Configured','2027-01-01','2027-01-01')"
            )
            self.part_taxable = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])

    def tearDown(self) -> None:
        garage_app.DB_PATH = self.orig_db
        garage_app.PDF_DIR = self.orig_pdf
        garage_app.BACKUP_DIR = self.orig_bkp
        garage_app.app.testing = False
        self.tmp.cleanup()

    def test_01_selectable_at_billing_master_and_transaction_flow(self) -> None:
        # 1) Add spare part with 'Taxable / Non-GST — Selectable at Billing'
        r_add = self.client.post("/parts/new", data={
            "part_no": "SEL-01",
            "name": "Flexible Item",
            "unit": "pcs",
            "purchase_price": "100",
            "sale_price": "200",
            "qty": "10",
            "min_qty": "2",
            "tax_classification": "Taxable / Non-GST — Selectable at Billing",
            "gst_rate": "18",
            "hsn_code": "87141090",
        })
        self.assertEqual(r_add.status_code, 302)
        with garage_app.db_conn() as conn:
            sel_part = conn.execute("SELECT * FROM parts WHERE part_no='SEL-01'").fetchone()
        self.assertEqual(sel_part["tax_classification"], "Taxable / Non-GST — Selectable at Billing")
        self.assertEqual(float(sel_part["gst_rate"]), 18.0)

        # 2) Selecting Exempt at billing WITHOUT reason -> 422 preserving entered data
        r_bad = self.client.post("/sales/new", data={
            "customer_name": "Suresh Kumar",
            "customer_phone": "9876543210",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "Bill of Supply",
            "part_id": str(sel_part["id"]),
            "qty": "2",
            "rate": "200",
            "line_tax_treatment": "Exempt",
            "line_tax_reason": "",
        })
        self.assertEqual(r_bad.status_code, 422)
        html_bad = r_bad.get_data(as_text=True)
        self.assertIn("Suresh Kumar", html_bad)
        self.assertIn("Enter a valid reason", html_bad)

        # 3) Selecting Exempt WITH reason -> Bill of Supply succeeds with 0 GST, master stays unchanged
        r_ok_ex = self.client.post("/sales/new", data={
            "customer_name": "Suresh Kumar",
            "customer_phone": "9876543210",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "Bill of Supply",
            "part_id": str(sel_part["id"]),
            "qty": "2",
            "rate": "200",
            "line_tax_treatment": "Exempt",
            "line_tax_reason": "Exempt under notification",
        })
        self.assertEqual(r_ok_ex.status_code, 302)
        with garage_app.db_conn() as conn:
            sale = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
            sitem = conn.execute("SELECT * FROM sale_items WHERE sale_id=?", (sale["id"],)).fetchone()
            master_after = conn.execute("SELECT tax_classification, gst_rate FROM parts WHERE id=?", (sel_part["id"],)).fetchone()
        self.assertEqual(float(sale["tax_total"]), 0.0)
        self.assertEqual(float(sale["total"]), 400.0)
        self.assertEqual(sitem["line_tax_treatment"], "Exempt")
        self.assertEqual(sitem["line_tax_reason"], "Exempt under notification")
        self.assertEqual(master_after["tax_classification"], "Taxable / Non-GST — Selectable at Billing")

        # 4) Mixed transaction (Taxable + Selectable Exempt) -> Bill of Supply blocked, GST Tax Invoice computes tax only on Taxable line
        r_mix_bos = self.client.post("/sales/new", data={
            "customer_name": "Mixed Buyer",
            "customer_phone": "9876543211",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "Bill of Supply",
            "part_id": [str(self.part_taxable), str(sel_part["id"])],
            "qty": ["1", "1"],
            "rate": ["400", "200"],
            "line_tax_treatment": ["Taxable", "Exempt"],
            "line_tax_reason": ["", "Exempt supply"],
        })
        self.assertEqual(r_mix_bos.status_code, 422)

        r_mix_gst = self.client.post("/sales/new", data={
            "customer_name": "Mixed Buyer",
            "customer_phone": "9876543211",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "part_id": [str(self.part_taxable), str(sel_part["id"])],
            "qty": ["1", "1"],
            "rate": ["400", "200"],
            "line_tax_treatment": ["Taxable", "Exempt"],
            "line_tax_reason": ["", "Exempt supply"],
        })
        self.assertEqual(r_mix_gst.status_code, 302)
        with garage_app.db_conn() as conn:
            mix = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        # 18% on 400 = 72; 0% on 200 = 0 -> total = 672
        self.assertAlmostEqual(float(mix["tax_total"]), 72.0, places=2)
        self.assertAlmostEqual(float(mix["total"]), 672.0, places=2)

    def test_02_ui_cleanup_and_preview_records_excluded_from_business_views(self) -> None:
        # Insert a legacy TEST-SAL preview row directly (simulating migration backfill)
        with garage_app.db_conn() as conn:
            conn.execute(
                "INSERT INTO sales(invoice_no,sale_date,customer_name,subtotal,discount,advance,total,payment_mode,document_type,is_preview,created_at) "
                "VALUES('TEST-SAL-2027-0001','2027-01-02','Preview Ghost',500,0,0,500,'Cash','Non-GST Test Invoice',1,'2027-01-02')"
            )
            conn.execute(
                "INSERT INTO services(invoice_no,job_card_no,service_date,customer_name,vehicle_no,vehicle_model,parts_cost,service_cost,discount,advance,total,payment_mode,document_type,is_preview,created_at) "
                "VALUES('PREVIEW-SVC-2027-0001','JOB-2027-0099','2027-01-02','Preview Service','KA16EX4663','Splendor',0,300,0,0,300,'Cash','Non-GST Test Invoice',1,'2027-01-02')"
            )
        # No dev banner on dashboard or sales/new
        dash_html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("DEVELOPMENT TESTING MODE", dash_html)
        self.assertNotIn("TEST-SAL-2027-0001", dash_html)
        self.assertNotIn("PREVIEW-SVC-2027-0001", dash_html)

        sales_html = self.client.get("/sales").get_data(as_text=True)
        self.assertNotIn("TEST-SAL-2027-0001", sales_html)

        svc_html = self.client.get("/services").get_data(as_text=True)
        self.assertNotIn("PREVIEW-SVC-2027-0001", svc_html)

        rep_html = self.client.get("/reports").get_data(as_text=True)
        self.assertNotIn("TEST-SAL-2027-0001", rep_html)

        # Normal GST invoice detail must NOT contain 'Awaiting Final GST PDF Layout Approval'
        r_sale = self.client.post("/sales/new", data={
            "customer_name": "Real Buyer",
            "customer_phone": "9876543219",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "part_id": str(self.part_taxable),
            "qty": "1",
            "rate": "400",
        })
        self.assertEqual(r_sale.status_code, 302)
        with garage_app.db_conn() as conn:
            real_sale = conn.execute("SELECT id FROM sales WHERE invoice_no LIKE 'SAL-%' ORDER BY id DESC LIMIT 1").fetchone()
        inv_html = self.client.get(f"/sales/{real_sale['id']}/invoice").get_data(as_text=True)
        self.assertNotIn("Awaiting Final GST PDF Layout Approval", inv_html)
        self.assertIn("29ABCDE1234F1Z5", inv_html)

    def test_03_selectable_at_billing_taxable_5pct_exclusive_inclusive_and_zero_gst_block(self) -> None:
        with garage_app.db_conn() as conn:
            conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('SEL-5','Selectable 5pct Part','set',1000,1500,20,2,'spare_part',5,'87141090','Taxable / Non-GST — Selectable at Billing','Configured','2027-01-02','2027-01-02')"
            )
            p5_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO parts(part_no,name,brand,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('TYR-SEL-5','Selectable 5pct Tyre','MRF','pcs',1000,1500,10,2,'tyre',5,'40114010','Taxable / Non-GST — Selectable at Billing','Configured','2027-01-02','2027-01-02')"
            )
            t5_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                "INSERT INTO parts(part_no,name,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,tax_config_status,created_at,updated_at) "
                "VALUES('545678','new change','set',1000,1500,10,2,'spare_part',0,'','Taxable / Non-GST — Selectable at Billing','Configured','2027-01-02','2027-01-02')"
            )
            p0_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])

        # 1) Zero GST rate selected as Taxable -> MUST block with exact message and preserve form
        r_zero = self.client.post("/sales/new", data={
            "customer_name": "Zero Rate Customer",
            "customer_phone": "9876543210",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "part_id": str(p0_id),
            "qty": "1",
            "rate": "1500",
            "line_tax_treatment": "Taxable",
            "line_tax_reason": "",
        })
        self.assertEqual(r_zero.status_code, 422)
        z_html = r_zero.get_data(as_text=True)
        self.assertIn("GST rate is not configured for new change. Open the item settings and configure its applicable GST rate before billing.", z_html)
        self.assertIn("Zero Rate Customer", z_html)

        # 2) Sales Billing: 5% Exclusive on Rs. 1500 -> Rs. 1575.00 (CGST 37.50, SGST 37.50) + PDF check
        r_ex = self.client.post("/sales/new", data={
            "customer_name": "Ramesh Exclusive",
            "customer_phone": "9876543211",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "part_id": str(p5_id),
            "qty": "1",
            "rate": "1500",
            "line_tax_treatment": "Taxable",
            "line_tax_reason": "",
        })
        self.assertEqual(r_ex.status_code, 302)
        with garage_app.db_conn() as conn:
            sale_ex = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertAlmostEqual(float(sale_ex["taxable_total"]), 1500.00, places=2)
        self.assertAlmostEqual(float(sale_ex["cgst_total"]), 37.50, places=2)
        self.assertAlmostEqual(float(sale_ex["sgst_total"]), 37.50, places=2)
        self.assertAlmostEqual(float(sale_ex["tax_total"]), 75.00, places=2)
        self.assertAlmostEqual(float(sale_ex["total"]), 1575.00, places=2)
        ex_pdf_r = self.client.get(f"/sales/{sale_ex['id']}/pdf")
        ex_pdf_r.close()
        with (garage_app.PDF_DIR / f"sales_{sale_ex['invoice_no']}.pdf").open("rb") as fh:
            pdf_txt = "\n".join((pg.extract_text() or "") for pg in PdfReader(fh).pages)
        self.assertIn("1,500.00", pdf_txt)
        self.assertIn("37.50", pdf_txt)
        self.assertIn("1,575.00", pdf_txt)

        # 3) Sales Billing: 5% Inclusive on Rs. 1500 -> Rs. 1500.00 (Taxable 1428.57, Tax 71.43)
        r_in = self.client.post("/sales/new", data={
            "customer_name": "Ramesh Inclusive",
            "customer_phone": "9876543212",
            "sale_date": "2027-01-02",
            "payment_mode": "UPI",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "inclusive",
            "part_id": str(p5_id),
            "qty": "1",
            "rate": "1500",
            "line_tax_treatment": "Taxable",
            "line_tax_reason": "",
        })
        self.assertEqual(r_in.status_code, 302)
        with garage_app.db_conn() as conn:
            sale_in = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertAlmostEqual(float(sale_in["taxable_total"]), 1428.57, places=2)
        self.assertAlmostEqual(float(sale_in["tax_total"]), 71.43, places=2)
        self.assertAlmostEqual(float(sale_in["total"]), 1500.00, places=2)

        # 4) Service Billing: 5% Exclusive Selectable part -> Rs. 1575.00
        r_svc = self.client.post("/services/new", data={
            "customer_name": "Service Customer",
            "customer_phone": "9876543213",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Splendor Plus",
            "service_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "part_part_id": str(p5_id),
            "part_qty": "1",
            "part_rate": "1500",
            "line_tax_treatment": "Taxable",
            "line_tax_reason": "",
        })
        self.assertEqual(r_svc.status_code, 302)
        with garage_app.db_conn() as conn:
            svc_ex = conn.execute("SELECT * FROM services ORDER BY id DESC LIMIT 1").fetchone()
        self.assertAlmostEqual(float(svc_ex["tax_total"]), 75.00, places=2)
        self.assertAlmostEqual(float(svc_ex["total"]), 1575.00, places=2)

        # 5) Tyre Sales: 5% Exclusive Selectable tyre -> Rs. 1575.00
        r_tyr = self.client.post("/tyres/sales/new", data={
            "customer_name": "Tyre Customer",
            "customer_phone": "9876543214",
            "sale_date": "2027-01-02",
            "payment_mode": "Cash",
            "document_type": "GST Tax Invoice",
            "place_of_supply": "Karnataka",
            "gst_price_basis": "exclusive",
            "part_id": str(t5_id),
            "qty": "1",
            "rate": "1500",
            "line_tax_treatment": "Taxable",
            "line_tax_reason": "",
        })
        self.assertEqual(r_tyr.status_code, 302)
        with garage_app.db_conn() as conn:
            tyr_ex = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        self.assertAlmostEqual(float(tyr_ex["tax_total"]), 75.00, places=2)
        self.assertAlmostEqual(float(tyr_ex["total"]), 1575.00, places=2)


if __name__ == "__main__":
    unittest.main()
