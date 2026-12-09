"""take.preserve helpers: frame indexing and plate composite (no Comfy)."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from media_cooker.adapters import preserve


class PreserveTests(unittest.TestCase):
    def test_frame_index_fraction(self):
        self.assertEqual(preserve.frame_index(0.0, 81), 0)
        self.assertEqual(preserve.frame_index(1.0, 81), 80)
        self.assertEqual(preserve.frame_index(0.5, 81), 40)
        self.assertEqual(preserve.frame_index(-1, 81), 80)

    def test_frame_index_int(self):
        self.assertEqual(preserve.frame_index(12, 81), 12)
        with self.assertRaises(ValueError):
            preserve.frame_index(99, 81)

    def test_plate_composites_id_region(self):
        start = Image.new("RGB", (64, 64), (10, 10, 10))
        end = Image.new("RGB", (64, 64), (200, 200, 200))
        source = Image.new("RGB", (64, 64), (10, 10, 10))
        ImageDraw.Draw(source).ellipse((8, 8, 28, 28), fill=(180, 90, 40))
        mask = Image.new("L", (64, 64), 0)
        ImageDraw.Draw(mask).ellipse((8, 8, 28, 28), fill=255)
        guide = preserve.build_guide(start, end, source, mask, 0.5, mode="plate")
        # Mid lerp is greyish; prop pixels should stay the source orange.
        self.assertEqual(guide.getpixel((18, 18)), (180, 90, 40))
        # Outside the matte follows the lerp, not the source orange.
        self.assertNotEqual(guide.getpixel((50, 50)), (180, 90, 40))

    def test_build_writes_guides(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            stills = root / "stills"
            stills.mkdir()
            start = stills / "start.png"
            end = stills / "end.png"
            id_path = stills / "prop_id.png"
            Image.new("RGB", (32, 32), (30, 30, 30)).save(start)
            Image.new("RGB", (32, 32), (80, 80, 80)).save(end)
            id_im = Image.new("RGB", (32, 32), (0, 0, 0))
            ImageDraw.Draw(id_im).rectangle((2, 2, 12, 12), fill=(0, 255, 0))
            id_im.save(id_path)

            class P:
                pass

            project = P()
            project.root = root
            unit = P()
            unit.id = "1.06"
            take = {
                "start": "stills/start.png",
                "end": "stills/end.png",
                "preserve": [{"id": "stills/prop_id.png", "at": [0.25, 0.5], "strength": 0.8}],
            }
            guides = preserve.build(project, unit, take, 81, root / "out")
            self.assertEqual(len(guides), 2)
            self.assertEqual(guides[0][1], 20)
            self.assertEqual(guides[1][1], 40)
            self.assertTrue(guides[0][0].is_file())


if __name__ == "__main__":
    unittest.main()
