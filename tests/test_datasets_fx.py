"""Dataset screening (D1) and the beat effects. The effects run pipeline/fx/ with ComfyUI's venv if it is here.

    pipeline/.venv/bin/python -m unittest discover -s pipeline/tests
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))
sys.path.insert(0, str(PIPELINE / "tests"))

from PIL import Image  # noqa: E402

from media_cooker import api, datasets, gates, songs  # noqa: E402
from media_cooker.compat import venv_python  # noqa: E402
from media_cooker.project import Project, create  # noqa: E402
from test_songs import SCORE, tone  # noqa: E402

COMFY = Path(os.environ.get("COOKER_COMFY_ROOT", ""))
FX_PY = venv_python(COMFY / "comfyVenv") if str(COMFY) else Path("")
CAST = """cast:
  ada:
    references: casting/ada.png
    canon: Picture 2 is Ada.
"""


class Datasets(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_ds_"))
        (self.tmp / "project.yaml").write_text("name: DS\n" + CAST, encoding="utf-8", newline="\n")
        (self.tmp / "decisions.log").touch()
        (self.tmp / "casting").mkdir()
        Image.new("RGB", (32, 32), (120, 90, 60)).save(self.tmp / "casting" / "ada.png")
        self.p = Project(self.tmp)
        os.environ["COOKER_ACTOR"] = "director"
        api.approve(self.p, "C3", "cast:ada", "that is her")
        api.dataset(self.p, "new", "ada", cast="ada", trigger="ADA")
        cfg = datasets.root(self.p) / "ada" / "dataset.yaml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace("control: null", "control: casting/ada.png")
                       .replace("always: []", "always: [[eyes dark, eyes red]]").replace("fixed: []", "fixed: [mask]"), encoding="utf-8", newline="\n")
        self.b = api.dataset(self.p, "batch", "ada")["made"][0]
        d = self.p.root / self.b
        for n, cap in (("01_closeup_front", "ADA, close-up, front, grey studio, eyes dark."),
                       ("02_full_back", "full body, back, stage, the white mask, eyes dark."),
                       ("03_wide_profile", "ADA, wide, profile, street at night.")):
            Image.new("RGB", (48, 64), (40 * int(n[:2]), 80, 90)).save(d / f"{n}.png")
            (d / f"{n}.txt").write_text(cap, encoding="utf-8", newline="\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rel(self, n):
        return f"{self.b}/{n}.png"

    def test_sheet_check_screen_reject_and_export(self):
        sheet = api.dataset(self.p, "sheet", "ada", batch="b01")["made"][0]
        self.assertTrue((self.p.root / sheet).is_file())
        w = " ".join(api.dataset(self.p, "check", "ada")["warnings"])
        self.assertIn("02_full_back.png: the caption should start with ADA", w)
        self.assertIn("02_full_back.png: repeats canon words (mask)", w)
        self.assertIn("03_wide_profile.png: names none of eyes dark, eyes red", w)
        with self.assertRaises(gates.GateError):
            api.approve(self.p, "D1", "dataset:ada", "ok", [self.rel("01_closeup_front")])
        api.approve(self.p, "D1", "dataset:ada/b01", "fine", [self.rel("01_closeup_front"), self.rel("03_wide_profile")])
        api.approve(self.p, "D1", "dataset:ada/b01", "the hood is gone", [self.rel("02_full_back")], "rejected")
        rej = datasets.root(self.p) / "ada" / "rejected"
        self.assertTrue((rej / "02_full_back.png").is_file() and (rej / "02_full_back.txt").is_file())
        st = api.status(self.p)["datasets"][0]
        self.assertEqual(st["counts"], {"approved": 2, "rejected": 1})
        chk = api.dataset(self.p, "check", "ada")
        self.assertEqual(chk["coverage"]["distance"]["close-up"], 1)
        self.assertIn("angle: back", chk["gaps"])
        out = self.tmp / "export"
        r = api.dataset(self.p, "export", "ada", out=str(out))
        self.assertEqual(r["images"], 2)
        self.assertTrue((out / "images" / "01_closeup_front.txt").is_file())
        self.assertTrue((out / "control" / "01_closeup_front.png").is_file())
        self.assertEqual(json.loads((out / "manifest.json").read_text(encoding="utf-8"))["images"][0]["screened"], "fine")

    def test_a_new_canon_holds_back_images_screened_under_the_old_one(self):
        api.approve(self.p, "D1", "dataset:ada/b01", "fine", [self.rel("01_closeup_front")])
        Image.new("RGB", (32, 32), (1, 2, 3)).save(self.tmp / "casting" / "ada.png")
        api.approve(self.p, "C3", "cast:ada", "canon v1.1: the new anchor")
        self.assertEqual(api.status(self.p)["datasets"][0]["counts"], {"old canon": 1})
        with self.assertRaisesRegex(ValueError, "no approved images"):
            api.dataset(self.p, "export", "ada", out=str(self.tmp / "export"))
        api.approve(self.p, "D1", "dataset:ada/b01", "still her", [self.rel("01_closeup_front")])
        self.assertEqual(api.dataset(self.p, "export", "ada", out=str(self.tmp / "export"))["images"], 1)

    def test_export_needs_the_canon_approved(self):
        Image.new("RGB", (32, 32), (1, 2, 3)).save(self.tmp / "casting" / "ada.png")
        with self.assertRaisesRegex(gates.GateError, "canon changed"):
            api.dataset(self.p, "export", "ada", out=str(self.tmp / "export"))


class BeatFx(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_fx_"))
        create(self.tmp / "proj", "music_video", "FX")
        self.p = Project(self.tmp / "proj")
        cfg = self.p.root / "project.yaml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace("url: http://127.0.0.1:8188", "url: http://127.0.0.1:9")
                       + f"video:\n  fx_python: {FX_PY}\n", encoding="utf-8", newline="\n")
        self.p = Project(self.p.root)
        os.environ["COOKER_ACTOR"] = "director"
        api.song(self.p, "new", "demo", "director", title="Demo")
        s = songs.get(self.p, "demo")
        (s.folder / "song.yaml").write_text('title: Demo\nstyle: "rock, 96 BPM"\nlyrics: lyrics.txt\nseed: 5\n', encoding="utf-8", newline="\n")
        s.lyrics_path.write_text("[Verse]\nline one\n", encoding="utf-8", newline="\n")
        d = s.round_dir(1)
        (d / "scores").mkdir(parents=True, exist_ok=True)
        (d / "scores" / "score_0.abc").write_text(SCORE, encoding="utf-8", newline="\n")
        tone(d / "take_A.flac", seconds=8.0)
        tone(d / "take_A_vocals.flac", seconds=8.0, freq=440)
        (d / "take_A.json").write_text(json.dumps({"take": "A", "round": 1, "op": "render",
                                                   "score": self.p.rel(d / "scores" / "score_0.abc"), "index": 0}), encoding="utf-8", newline="\n")
        self.take = self.p.rel(d / "take_A.flac")
        self.d, self.s = d, s
        shot = self.p.root / "shots" / "1.01"
        (shot / "takes").mkdir(parents=True)
        (shot / "shot.yaml").write_text("id: '1.01'\ncast: []\nroute: i2v\nduration: 2\nsong_at: 2.5\n", encoding="utf-8", newline="\n")
        self.video = shot / "takes" / "1.01_s1.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=0x202020:s=160x96:d=2:r=24,drawbox=x=60:y=30:w=40:h=30:color=white:t=fill",
                        "-pix_fmt", "yuv420p", str(self.video)], check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pick_song(self):
        p, s = self.p, self.s
        api.approve(p, "M1", "song:demo", "ok", [p.rel(s.folder / "song.yaml"), p.rel(s.lyrics_path)])
        api.approve(p, "M2", "song:demo/r01", "go", [p.rel(self.d / "round.yaml"), p.rel(self.d / "scores" / "score_0.abc")])
        api.approve(p, "M3", "song:demo/r01", "close", [self.take])
        api.approve(p, "M4", "song:demo", "that one", [self.take])
        songs.run(p, "archive", "demo", "director")
        songs.run(p, "barmap", "demo", "director")

    def test_glow_is_polish_on_the_picked_take_of_a_picked_song(self):
        with self.assertRaisesRegex(gates.GateError, "C7 is pending"):
            api.fx(self.p, "glow", "1.01")
        api.approve(self.p, "C7", "shot:1.01", "that take", [self.p.rel(self.video)])
        with self.assertRaisesRegex(gates.GateError, "no M4 pick"):
            api.fx(self.p, "glow", "1.01")

    @unittest.skipUnless(FX_PY.is_file(), "ComfyUI's venv (cv2, numpy, scipy) is not on this machine")
    def test_glow_runs_and_the_result_is_a_take_of_the_unit(self):
        self.pick_song()
        api.approve(self.p, "C7", "shot:1.01", "that take", [self.p.rel(self.video)])
        r = api.fx(self.p, "glow", "1.01", gain=1.5)
        out = self.p.root / r["made"][0]
        self.assertEqual(out.name, "1.01_s1_glow.mp4")
        self.assertIn("approve it at C7", r["note"])
        frames = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                 "stream=nb_read_frames", "-of", "csv=p=0", str(out)], capture_output=True, text=True)
        self.assertEqual(frames.stdout.strip(), "48")
        api.approve(self.p, "C7", "shot:1.01", "with the glow", [r["made"][0]])
        self.assertEqual(api.conform(self.p, "1.01")[0]["take"], r["made"][0])

    @unittest.skipUnless(FX_PY.is_file(), "ComfyUI's venv (cv2, numpy, scipy) is not on this machine")
    def test_warp_lands_reference_accents_on_the_beat(self):
        self.pick_song()
        ref = self.p.root / "ref.mp4"
        move = "120*floor(t/0.5)+400*min(mod(t\\,0.5)\\,0.3)"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:d=6:r=24",
                        "-f", "lavfi", "-i", "color=c=white:s=40x40:d=6:r=24", "-filter_complex",
                        f"[0][1]overlay=x='mod({move}\\,560)':y=160", "-pix_fmt", "yuv420p", str(ref)], check=True)
        r = api.fx(self.p, "warp", "1.01", ref="ref.mp4", start=0.5, frames=33, fps=16)
        self.assertTrue((self.p.root / r["made"][0]).is_file())
        self.assertGreater(len(r["anchors"]), 1)
        beat = 60.0 / 96
        for out_t, _ in r["anchors"]:
            self.assertAlmostEqual(out_t / beat, round(out_t / beat), places=3)


if __name__ == "__main__":
    unittest.main()
