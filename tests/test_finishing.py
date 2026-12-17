"""Tests for Part 2 finishing pipeline: ACE-Step 1.5 film score, declarative cards in cut, and deliver mastering."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from media_cooker import api, blocking, deliver, film_score, project
from media_cooker.adapters import acestep


class FinishingPipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_finish_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_acestep_graph_and_api_score(self):
        project.create(self.tmp, kind="film", name="ScoreFilm")
        p = project.Project(self.tmp)
        g = acestep.graph("warm cello and felt piano, sparse winter mood", 34.0, 3, "cooker/score", bpm=72)
        self.assertEqual(g["1"]["class_type"], "UNETLoader")
        self.assertEqual(g["2"]["class_type"], "DualCLIPLoader")
        self.assertEqual(g["2"]["inputs"]["type"], "ace")
        self.assertEqual(g["4"]["class_type"], "TextEncodeAceStepAudio1.5")
        self.assertEqual(g["4"]["inputs"]["bpm"], 72)
        self.assertEqual(g["6"]["inputs"]["seconds"], 34.0)
        self.assertEqual(g["10"]["class_type"], "SaveAudio")

        class FakeComfy:
            def __init__(self, _p):
                self.graphs = []
            def run(self, graph):
                self.graphs.append(graph)
                return {"outputs": {}}
            def fetch(self, _hist, dst, node="10"):
                Path(dst).write_bytes(b"RIFF....WAVEfmt ")
                return Path(dst)

        with mock.patch.object(film_score, "Comfy", FakeComfy):
            res = api.score(p, tags="warm cello", duration=34, seeds=[1, 2], name="what_grows", by="director")
        self.assertEqual(res["files"], ["music/what_grows_s1.wav", "music/what_grows_s2.wav"])
        self.assertTrue((self.tmp / "music" / "what_grows_s1.wav").is_file())

    def test_cut_passes_declarative_cards_and_score_audio_to_manifest(self):
        project.create(self.tmp, kind="film", name="CardFilm")
        p = project.Project(self.tmp)
        p.config["blender"] = {"binary": "blender"}
        p.config["cut"] = {
            "title": {"text": "WHAT GROWS", "seconds": 3.0},
            "intertitles": [{"before": "2.01", "text": "W E E K S   L A T E R", "seconds": 2.5}],
            "end_card": {"text": "THE END", "seconds": 3.0, "hold_black_seconds": 1.5},
            "audio": "music/score_s3.wav",
        }
        (self.tmp / "music").mkdir(exist_ok=True)
        (self.tmp / "music" / "score_s3.wav").write_bytes(b"WAVE")
        for sid in ("1.01", "2.01"):
            sd = self.tmp / "shots" / sid
            (sd / "edit").mkdir(parents=True)
            (sd / "shot.yaml").write_text(f"shot: {sid}\ncamera: Cam1\nduration: 2.0\nstill:\n  start: x\n", encoding="utf-8")
            (sd / "edit" / f"{sid}.mp4").write_bytes(b"MP4")

        seen_manifest = {}

        def fake_run(cmd):
            mp = Path(cmd[cmd.index("--manifest") + 1])
            seen_manifest.update(json.loads(mp.read_text(encoding="utf-8")))
            Path(seen_manifest["edit_blend"]).write_bytes(b"BLENDER")
            return subprocess.CompletedProcess(cmd, 0, "COOKER EDIT_BLEND ok\n", "")

        with mock.patch.object(blocking, "_run_blender", side_effect=fake_run):
            api.cut(p, render=False, by="director")

        self.assertEqual(seen_manifest["cards"]["title"]["text"], "WHAT GROWS")
        self.assertEqual(seen_manifest["cards"]["intertitles"][0]["before"], "2.01")
        self.assertEqual(seen_manifest["cards"]["end_card"]["hold_black_seconds"], 1.5)
        self.assertTrue(seen_manifest["audio"].endswith("score_s3.wav"))

    def test_deliver_master_grain_upscale_and_ebur128(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not on PATH")
        project.create(self.tmp, kind="film", name="MasterFilm")
        p = project.Project(self.tmp)
        cut_mp4 = self.tmp / "edit" / "edit_cut.mp4"
        # Create a 1-second 320x180 test clip with a 440 Hz tone
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error",
             "-f", "lavfi", "-i", "color=c=0x446688:s=320x180:d=1:r=24",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(cut_mp4)],
            check=True,
        )
        res = api.deliver(p, grain=6, upscale=2, target_lufs=-16.0, true_peak=-1.0, by="director")
        out_file = self.tmp / res["output"]
        self.assertTrue(out_file.is_file())
        self.assertEqual(res["grain"], 6)
        self.assertEqual(res["upscale"], 2.0)
        self.assertIsNotNone(res["loudness"])
        self.assertIsNotNone(res["loudness"]["integrated_lufs"])
        # Confirm 2x upscaled dimensions (640x360)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(out_file)],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(probe.stdout.strip(), "640x360")


if __name__ == "__main__":
    unittest.main()
