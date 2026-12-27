"""Tests for Branding & Visual Asset Integration (Branding Prompt 1)."""
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app as garage  # noqa: E402
from desktop.paths import get_resource_root  # noqa: E402
from invoice_pdf import generate_invoice_pdf  # noqa: E402


class BrandingAssetsTests(unittest.TestCase):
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

    def test_1_9_10_11_ui_branding_pages(self):
        dash = self.client.get("/").get_data(as_text=True)
        self.assertIn("images/logo_god_thumb.jpg", dash)
        self.assertIn("images/design_cutout.png", dash)

        svc = self.client.get("/services/new").get_data(as_text=True)
        self.assertIn("images/service_banner.jpg", svc)

        parts = self.client.get("/parts").get_data(as_text=True)
        self.assertIn("images/spare_parts_banner.jpg", parts)

        tyre = self.client.get("/tyres/dashboard").get_data(as_text=True)
        self.assertIn("images/tyre_management_banner.jpg", tyre)

    def test_2_to_7_invoice_pdf_logo_multipage_watermark_and_readability(self):
        # Verify faded watermark is genuinely light (subtle 10-18% opacity on white)
        wm_path = get_resource_root() / "static" / "images" / "bill_background_faded.jpg"
        self.assertTrue(wm_path.exists())
        with Image.open(wm_path) as wm:
            px = list(wm.convert("L").getdata())
            mean_luma = sum(px) / len(px)
            self.assertGreater(mean_luma, 225.0)

        # Generate a multi-page invoice with long customer & part names
        bill = {
            "invoice_no": "INV-2026-9001",
            "job_card_no": "JOB-2026-9001",
            "service_date": "2026-12-27",
            "customer_name": "Sri Venkateshwara Swamy Automobiles Long Customer Name Test",
            "customer_phone": "9845012345",
            "vehicle_no": "KA16EX4663",
            "vehicle_model": "Honda Activa 6G Deluxe",
            "last_km": "24500",
            "parts_cost": 4500.0,
            "service_cost": 500.0,
            "discount": 0.0,
            "advance": 0.0,
            "total": 5000.0,
            "payment_mode": "Cash",
            "notes": "Multi-page branding watermark & logo verification.",
        }
        items = [
            {
                "item_type": "part",
                "item_name": f"Genuine Spare Part Item #{i} Long Description For Wrapping",
                "qty": 1,
                "rate": 100.0,
                "amount": 100.0,
            }
            for i in range(1, 46)
        ]
        pdf_path = generate_invoice_pdf("service", bill, items, garage.get_shop_dict(), garage.PDF_DIR, revision_count=1)
        self.assertTrue(pdf_path.exists())
        reader = PdfReader(str(pdf_path))
        self.assertGreaterEqual(len(reader.pages), 2)
        # Page 1 has both logo + watermark (>= 2 images); subsequent pages have watermark (>= 1 image)
        self.assertGreaterEqual(len(reader.pages[0].images), 2)
        self.assertGreaterEqual(len(reader.pages[1].images), 1)
        extracted = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("INV-2026-9001", extracted)
        self.assertIn("Genuine Spare Part Item #45", extracted)

    def test_8_design_cutout_has_genuine_transparency(self):
        cutout_path = get_resource_root() / "static" / "images" / "design_cutout.png"
        self.assertTrue(cutout_path.exists())
        with Image.open(cutout_path) as im:
            self.assertEqual(im.mode, "RGBA")
            # Corner pixel must be transparent; center subject pixel must be opaque
            self.assertEqual(im.getpixel((0, 0))[3], 0)
            self.assertGreater(im.getpixel((im.width // 2, im.height // 2))[3], 200)

    def test_12_resource_paths_and_no_hardcoded_mac_paths(self):
        root = get_resource_root()
        required = [
            "static/app_icon.ico",
            "static/images/logo_god.jpg",
            "static/images/logo_god_thumb.jpg",
            "static/images/bill_background.jpg",
            "static/images/bill_background_faded.jpg",
            "static/images/design_source.jpg",
            "static/images/design_cutout.png",
            "static/images/service_banner.jpg",
            "static/images/spare_parts_banner.jpg",
            "static/images/tyre_management_banner.jpg",
        ]
        for rel in required:
            self.assertTrue((root / rel).exists(), f"Missing asset: {rel}")
        for code_file in [root / "app.py", root / "invoice_pdf.py"]:
            self.assertNotIn("/Users/", code_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
