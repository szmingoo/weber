"""Deterministic pixel/region counts and masked, stripe-wise RGB SSIM regression."""
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw
from skimage.metrics import structural_similarity

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.pixel_comparison import attach_pixel_diff, compare_pixels, render_pixel_report


def png(image):
    out = BytesIO(); image.save(out, "PNG"); return out.getvalue()


class PixelComparisonChecks(unittest.TestCase):
    def test_identical_and_transparent_images(self):
        for image in (Image.new("RGB", (32, 32), "white"), Image.new("RGBA", (32, 32), (20, 50, 80, 0))):
            result, heat = compare_pixels(png(image), png(Image.new("RGB", image.size, "white")), {})
            self.assertEqual(result["diff_percent"], 0)
            self.assertEqual(result["ssim"], 1)
            self.assertEqual(result["ssim_samples"], 26 * 26)
            self.assertEqual(Image.open(BytesIO(heat)).size, image.size)

    def test_exact_patch_count_regions_and_reference_ssim_across_stripes(self):
        rng = np.random.default_rng(42)
        image = Image.fromarray(rng.integers(0, 256, (300, 100, 3), dtype=np.uint8))
        changed = image.copy()
        ImageDraw.Draw(changed).rectangle((20, 126, 29, 135), fill="red")
        design = {"nodes": [{"id": "root"}, {"id": "patch", "name": "按钮", "parent_id": "root", "x": 20, "y": 126, "width": 10, "height": 10}]}
        result, _ = compare_pixels(png(image), png(changed), design)
        self.assertEqual(result["different_pixels"], 100)
        self.assertAlmostEqual(result["diff_percent"], 100 / 30000 * 100, places=4)
        self.assertEqual(result["regions"][0]["diff_percent"], 100)
        grids = [region for region in result["regions"] if region["kind"] == "grid"]
        self.assertEqual(sum(region["different_pixels"] for region in grids), 100)
        self.assertEqual(sum(region["compared_pixels"] for region in grids), 30000)
        reference = structural_similarity(np.asarray(image), np.asarray(changed), data_range=255, channel_axis=-1, win_size=7)
        self.assertAlmostEqual(result["ssim"], reference, places=5)
        self.assertLess(result["regions"][0]["ssim"], result["ssim"])
        regional = structural_similarity(np.asarray(image.crop((20, 126, 30, 136))), np.asarray(changed.crop((20, 126, 30, 136))), data_range=255, channel_axis=-1, win_size=7)
        self.assertAlmostEqual(result["regions"][0]["ssim"], regional, places=5)

    def test_regional_ssim_is_not_polluted_by_adjacent_changes(self):
        expected = Image.new("RGB", (40, 40), "white")
        actual = expected.copy(); ImageDraw.Draw(actual).rectangle((0, 20, 39, 39), fill="black")
        design = {"nodes": [{"id": "root"}, {"id": "top", "parent_id": "root", "x": 0, "y": 0, "width": 40, "height": 20}]}
        result, _ = compare_pixels(png(expected), png(actual), design)
        self.assertEqual(result["regions"][0]["ssim"], 1)

    def test_threshold_does_not_change_ssim(self):
        white = png(Image.new("RGB", (32, 32), (255, 255, 255)))
        result, _ = compare_pixels(white, png(Image.new("RGB", (32, 32), (239, 255, 255))), {})
        self.assertEqual(result["different_pixels"], 0)
        self.assertLess(result["ssim"], 1)
        above, _ = compare_pixels(white, png(Image.new("RGB", (32, 32), (238, 255, 255))), {})
        self.assertEqual(above["diff_percent"], 100)

    def test_size_mismatch_never_resizes_or_inflates_ssim(self):
        result, _ = compare_pixels(png(Image.new("RGB", (20, 10), "white")), png(Image.new("RGB", (10, 20), "white")), {})
        self.assertEqual(result["total_pixels"], 300)
        self.assertEqual(result["compared_pixels"], 300)
        self.assertEqual(result["different_pixels"], 200)
        self.assertEqual(result["ssim_samples"], 4 * 4)
        self.assertEqual(result["ssim"], 1)
        self.assertTrue(result["warnings"])

    def test_dynamic_interiors_excluded_without_hiding_shift_or_border(self):
        expected = Image.new("RGB", (40, 40), "white")
        actual = expected.copy(); ImageDraw.Draw(actual).rectangle((6, 6, 23, 23), fill="red")
        region = {"x": 12.5, "y": 12.5, "width": 50, "height": 50}
        masks = [{"design_region": region, "actual_region": region}]
        result, heat = compare_pixels(png(expected), png(actual), {}, masks)
        self.assertEqual(result["ignored_pixels"], 18 * 18)
        self.assertEqual(result["different_pixels"], 0)
        self.assertEqual(result["ssim"], 1)
        self.assertEqual(Image.open(BytesIO(heat)).getpixel((10, 10)), (192, 202, 214))
        actual.putpixel((5, 5), (255, 0, 0))
        border, _ = compare_pixels(png(expected), png(actual), {}, masks)
        self.assertEqual(border["different_pixels"], 1)
        shifted = [{"design_region": region, "actual_region": {**region, "x": 25}}]
        moved, _ = compare_pixels(png(expected), png(actual), {}, shifted)
        self.assertLess(moved["ignored_pixels"], result["ignored_pixels"])
        self.assertGreater(moved["different_pixels"], 1)

    def test_excluded_region_and_no_valid_ssim_are_not_reported_as_perfect(self):
        a, b = png(Image.new("RGB", (40, 40), "white")), png(Image.new("RGB", (40, 40), "black"))
        region = {"x": 12.5, "y": 12.5, "width": 50, "height": 50}
        design = {"nodes": [{"id": "root"}, {"id": "masked", "parent_id": "root", "x": 6, "y": 6, "width": 18, "height": 18}]}
        result, _ = compare_pixels(a, b, design, [{"design_region": region, "actual_region": region}])
        self.assertIsNone(result["regions"][0]["diff_percent"])
        self.assertIsNone(result["regions"][0]["ssim"])
        tiny, _ = compare_pixels(png(Image.new("RGB", (4, 4))), png(Image.new("RGB", (4, 4))), {})
        self.assertIsNone(tiny["ssim"])
        self.assertEqual(tiny["ssim_samples"], 0)

    def test_immutable_artifact_and_offline_report_escaping(self):
        design = {"nodes": [{"id": "root"}, {"id": "bad", "parent_id": "root", "name": '<script>alert(1)</script>', "x": 0, "y": 0, "width": 20, "height": 20}]}
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            source = png(Image.new("RGB", (32, 32), "white"))
            (directory / "design-0.png").write_bytes(source); (directory / "screenshot-0.png").write_bytes(source)
            result = {}; attach_pixel_diff(directory, 0, design, result)
            key = result["pixel_diff"]["version"]
            heat = (directory / f"diff-0-{key}.png").read_bytes()
            html = render_pixel_report(result, heat)
            self.assertIn("SSIM", html); self.assertIn("data:image/png;base64,", html)
            self.assertNotIn('<script>', html); self.assertIn('&lt;script&gt;', html)
            (directory / "screenshot-0.png").write_bytes(png(Image.new("RGB", (32, 32), "black")))
            attach_pixel_diff(directory, 0, design, result)
            self.assertNotEqual(result["pixel_diff"]["version"], key)
            self.assertEqual((directory / f"diff-0-{key}.png").read_bytes(), heat)


if __name__ == "__main__":
    unittest.main(verbosity=2)
