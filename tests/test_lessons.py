"""The video lessons enforced in code: identity text, close-ups from the wide frame, black-frame voids, stop rules,
paid-node and download guards, canon versions, and the inpaint box check. No GPU or ComfyUI.

    pipeline/.venv/bin/python -m unittest discover -s pipeline/tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

from PIL import Image  # noqa: E402

from media_cooker import api, gates, guards, identity, shots  # noqa: E402
from media_cooker.adapters import inpaint, still  # noqa: E402
from media_cooker.project import Project  # noqa: E402

CONFIG = """name: Lessons
fps: 24
cast:
  ada:
    references: casting/ada.png
    canon: Picture 2 is Ada.
    identity: a tall woman in a white beaded mask with a red cowrie fringe
    identity_wide: the woman in the white mask
    silhouette: [tall white mask crest, red fringe at the shoulders]
"""
CARD = """id: '{id}'
cast: [ada]
route: i2v
framing: "{framing}"
duration: 2
still:
  start: She stands still.
take:
  frames: 49
  seeds: [1, 2, 3, 4]
  start: shots/{id}/stills/{id}_start_s1.png
  prompt: She turns her head.
"""


class FakeComfy:
    def __init__(self, info):
        self.info = info

    def node_info(self, cls):
        return self.info.get(cls, {})


class Lessons(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_lessons_"))
        (self.tmp / "project.yaml").write_text(CONFIG, encoding="utf-8", newline="\n")
        (self.tmp / "decisions.log").touch()
        (self.tmp / "casting").mkdir()
        Image.new("RGB", (64, 64), (120, 90, 60)).save(self.tmp / "casting" / "ada.png")
        for sid, framing in (("1.01", "Wide, static, 24 mm: the yard."), ("1.02", "Close-up, 85 mm: her mask.")):
            d = self.tmp / "shots" / sid
            (d / "stills").mkdir(parents=True)
            (d / "takes").mkdir()
            (d / "shot.yaml").write_text(CARD.format(id=sid, framing=framing), encoding="utf-8", newline="\n")
        self.p = Project(self.tmp)
        os.environ["COOKER_ACTOR"] = "director"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def unit(self, uid):
        return next(u for u in shots.load(self.p) if u.id == uid)

    def test_identity_text_wide_is_short_with_the_silhouette(self):
        wide, close = self.unit("1.01"), self.unit("1.02")
        self.assertEqual(identity.size(wide), "wide")
        self.assertEqual(identity.size(close), "near")
        self.assertEqual(identity.prompt(self.p, close, "She turns  her head."),
                         "She turns her head. a tall woman in a white beaded mask with a red cowrie fringe")
        w = identity.prompt(self.p, wide, "She turns her head.")
        self.assertIn("the woman in the white mask", w)
        self.assertIn("Always visible: tall white mask crest, red fringe at the shoulders.", w)
        self.assertNotIn("cowrie", w)

    def test_no_identity_fields_means_the_prompt_is_unchanged(self):
        (self.tmp / "project.yaml").write_text(CONFIG.split("    identity:")[0], encoding="utf-8", newline="\n")
        self.p = Project(self.tmp)
        self.assertEqual(identity.prompt(self.p, self.unit("1.02"), "She turns her head."), "She turns her head.")

    def test_black_and_flat_results_are_voided(self):
        d = self.tmp / "shots" / "1.01" / "stills"
        Image.new("RGB", (32, 32), (0, 0, 0)).save(d / "1.01_start_s1.png")
        Image.new("RGB", (32, 32), (128, 128, 128)).save(d / "1.01_start_s2.png")
        im = Image.new("RGB", (32, 32), (10, 10, 10))
        im.paste((200, 150, 90), (8, 8, 24, 24))
        im.save(d / "1.01_start_s3.png")
        guards.voided.clear()
        self.assertTrue(guards.void(d / "1.01_start_s1.png"))
        self.assertTrue(guards.void(d / "1.01_start_s2.png"))
        self.assertFalse(guards.void(d / "1.01_start_s3.png"))
        self.assertTrue((d / "_void" / "1.01_start_s1.png").is_file())
        self.assertIn("restart ComfyUI", guards.void_note())
        video = self.tmp / "shots" / "1.01" / "takes" / "1.01_s1.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=64x64:d=1",
                        "-pix_fmt", "yuv420p", str(video)], check=True)
        self.assertTrue(guards.void(video))

    def test_four_per_run_and_eight_without_a_pick_means_diagnose(self):
        u = self.unit("1.01")
        with self.assertRaisesRegex(gates.GateError, "at most 4"):
            guards.rounds(self.p, [u], "stills", [1, 2, 3, 4, 5])
        d = u.folder / "stills"
        for s in range(1, 9):
            Image.new("RGB", (8, 8)).save(d / f"1.01_start_s{s}.png")
        Image.new("RGB", (8, 8)).save(d / "1.01_start_s1_raw.png")
        with self.assertRaisesRegex(gates.GateError, "diagnose"):
            guards.rounds(self.p, [u], "stills", [9])
        guards.rounds(self.p, [self.unit("1.02")], "stills", [1])
        time.sleep(1.1)
        api.approve(self.p, "C5", "shot:1.01", "the mask reads as plastic: change the light, nothing else",
                    verdict="note")
        guards.rounds(self.p, [u], "stills", [9, 10, 11, 12])

    def test_paid_nodes_and_downloads_are_refused(self):
        comfy = FakeComfy({"Paid": {"api_node": True}})
        with self.assertRaisesRegex(gates.GateError, "paid"):
            guards.graph(comfy, {"1": {"class_type": "Paid", "inputs": {}}}, self.p)
        with self.assertRaisesRegex(gates.GateError, "download"):
            guards.graph(comfy, {"1": {"class_type": "Opt", "inputs": {"download": "auto"}}}, self.p)
        guards.graph(comfy, {"1": {"class_type": "Opt", "inputs": {"download": "off", "model": ["2", 0]}}}, self.p)
        self.p.config["allow_downloads"] = True
        guards.graph(comfy, {"1": {"class_type": "Opt", "inputs": {"download": "auto"}}}, self.p)
        self.p.config["allow_paid_nodes"] = ["Other"]
        with self.assertRaisesRegex(gates.GateError, "paid"):
            guards.graph(comfy, {"1": {"class_type": "Paid", "inputs": {}}}, self.p)
        self.p.config["allow_paid_nodes"] = ["Paid"]
        guards.graph(comfy, {"1": {"class_type": "Paid", "inputs": {}}}, self.p)
        self.p.config["allow_paid_nodes"] = True
        guards.graph(comfy, {"1": {"class_type": "Paid", "inputs": {}}}, self.p)

    def test_canon_version_is_recorded_and_a_change_reopens_c3(self):
        rec = api.approve(self.p, "C3", "cast:ada", "that is her")
        self.assertTrue(rec["canon"])
        self.assertEqual(gates.state(self.p, "C3", cast="ada").status, "approved")
        Image.new("RGB", (64, 64), (1, 2, 3)).save(self.tmp / "casting" / "ada.png")
        s = gates.state(self.p, "C3", cast="ada")
        self.assertEqual(s.status, "changed")
        self.assertIn("canon changed", s.detail)

    def test_old_c3_records_without_a_version_are_unchanged(self):
        from media_cooker import decisions
        decisions.append(self.p, "C3", "cast:ada", "approved", "that is her")
        Image.new("RGB", (64, 64), (1, 2, 3)).save(self.tmp / "casting" / "ada.png")
        self.assertEqual(gates.state(self.p, "C3", cast="ada").status, "approved")

    def test_close_up_is_an_edit_of_the_approved_wide_still(self):
        card = self.tmp / "shots" / "1.02" / "shot.yaml"
        card.write_text(card.read_text(encoding="utf-8") + "still_from: '1.01'\n", encoding="utf-8", newline="\n")
        close = self.unit("1.02")
        with self.assertRaisesRegex(gates.GateError, "C5 still approved"):
            still.from_still(self.p, close, "start")
        wide = self.tmp / "shots" / "1.01" / "stills" / "1.01_start_s2.png"
        Image.new("RGB", (32, 32), (90, 90, 90)).save(wide)
        api.approve(self.p, "C5", "shot:1.01", "two", [self.p.rel(wide)])
        self.assertEqual(still.from_still(self.p, close, "start"), wide.resolve())
        self.assertIsNone(still.from_still(self.p, self.unit("1.01"), "start"))

    def test_inpaint_checks_boxes_and_pastes_only_changed_pixels(self):
        with self.assertRaisesRegex(ValueError, "outside the 100x50"):
            inpaint.check_boxes((100, 50), [(0, 0, 120, 40)])
        inpaint.check_boxes((100, 50), [(0, 0, 100, 50)])
        orig = Image.new("RGB", (40, 40), (100, 100, 100))
        gen = orig.copy()
        gen.paste((250, 0, 0), (5, 5, 15, 15))
        gen.paste((103, 101, 99), (25, 25, 35, 35))
        full = Image.new("L", (40, 40), 255)
        m = inpaint.changed(gen, orig, full)
        self.assertEqual(m.getpixel((10, 10)), 255)
        self.assertEqual(m.getpixel((30, 30)), 0)


if __name__ == "__main__":
    unittest.main()
