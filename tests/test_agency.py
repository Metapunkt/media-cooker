"""Director agency: where, reviewer toggle, review checks, claim notes, voice pack. No GPU.

    pipeline/.venv/bin/python -m unittest pipeline.tests.test_agency
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

from PIL import Image  # noqa: E402

from media_cooker import api  # noqa: E402
from media_cooker.project import Project  # noqa: E402
from media_cooker.runtime import ClaimError, Runtime  # noqa: E402

CONFIG = """name: Agency
fps: 24
cast:
  ada:
    references: casting/ada.png
    voice_style: gritty test vocal
    voice:
      - casting/ada/voice/ref.wav
"""
CARD = """id: '1.01'
cast: [ada]
route: i2v
framing: "Close-up"
objectives:
  - no skin at the neck
duration: 2
still:
  start: She stands.
take:
  frames: 49
  seeds: [1, 2]
  prompt: She turns.
"""


class Agency(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_agency_"))
        (self.tmp / "project.yaml").write_text(CONFIG, encoding="utf-8", newline="\n")
        (self.tmp / "decisions.log").touch()
        (self.tmp / "casting" / "ada" / "voice").mkdir(parents=True)
        Image.new("RGB", (32, 32), (10, 10, 10)).save(self.tmp / "casting" / "ada.png")
        # minimal wav header-ish bytes; copy only needs a file
        (self.tmp / "casting" / "ada" / "voice" / "ref.wav").write_bytes(b"RIFF....WAVEfmt ")
        d = self.tmp / "shots" / "1.01"
        (d / "stills").mkdir(parents=True)
        (d / "takes").mkdir()
        (d / "blocking").mkdir()
        (d / "shot.yaml").write_text(CARD, encoding="utf-8", newline="\n")
        Image.new("RGB", (64, 64), (80, 80, 80)).save(d / "blocking" / "1.01_start_preview.png")
        Image.new("RGB", (64, 64), (90, 90, 90)).save(d / "stills" / "1.01_start_s1.png")
        (d / "takes" / "1.01_s1.mp4").write_bytes(b"fake")
        self.p = Project(self.tmp)
        self._old_actor = os.environ.get("COOKER_ACTOR")
        os.environ["COOKER_ACTOR"] = "director"

    def tearDown(self):
        if self._old_actor is None:
            os.environ.pop("COOKER_ACTOR", None)
        else:
            os.environ["COOKER_ACTOR"] = self._old_actor
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reviewer_defaults_on_and_director_toggles_and_anyone_configures_model(self):
        self.assertTrue(api.reviewer(self.p))
        self.assertTrue(api.status(self.p)["reviewer"])
        self.assertFalse(api.reviewer(self.p, False))
        self.assertTrue(api.reviewer(self.p, True))
        os.environ["COOKER_ACTOR"] = "agent:x"
        with self.assertRaises(ClaimError):
            api.reviewer(self.p, False, by="agent:x")
        # Both director and AI agent can configure the specific local or API vision model
        cfg = api.reviewer_config(self.p, provider="ollama", model="qwen3.8:27b", think=True, by="agent:x")
        self.assertEqual(cfg["active"]["provider"], "ollama")
        self.assertEqual(cfg["active"]["model"], "qwen3.8:27b")
        self.assertTrue(cfg["active"]["think"])
        cfg2 = api.reviewer_config(self.p, provider="openai", model="gpt-4o", by="director")
        self.assertEqual(cfg2["active"]["provider"], "openai")
        self.assertEqual(cfg2["active"]["model"], "gpt-4o")
        self.assertEqual(cfg2["active"]["url"], "https://api.openai.com")
        cfg3 = api.reviewer_config(self.p, reset=True, by="director")
        self.assertIsNone(cfg3["active"])

    def test_where_lists_paths_for_shot_and_filename(self):
        w = api.where(self.p, "1.01")
        self.assertEqual(w["shot"], "1.01")
        self.assertEqual(w["fps"], 24)
        roles = {e["role"] for e in w["look"]}
        self.assertIn("shot_card", roles)
        self.assertIn("edit_conform", roles)
        self.assertIn("polish_dir", roles)
        by_name = api.where(self.p, "1.01_s1.mp4")
        self.assertEqual(by_name["kind"], "file")
        self.assertTrue(any(e["role"] == "focus_take" for e in by_name["look"]))

    def test_review_surfaces_objectives_without_approving(self):
        r = api.review(self.p, "1.01")
        self.assertIn(r["status"], ("pass", "unsure", "fail"))
        self.assertFalse(r["may_approve"])
        self.assertIn("may_present", r)
        texts = [f["objective"] for f in r["findings"]]
        self.assertTrue(any("skin" in t.lower() or "no skin" in t.lower() for t in texts)
                        or any("no skin" in o for block in r["objectives"] for o in block["objectives"]))

    def test_present_gate_taste_memory_and_board_like_fail(self):
        from media_cooker import decisions
        decisions.append(self.p, "C5", "shot:1.01", "note",
                         "From the blocking, she must be backing the camera. Stills looked like 3D boards.")
        # still identical to board → present gate should fail board-likeness
        board = self.tmp / "shots" / "1.01" / "blocking" / "1.01_start_preview.png"
        still = self.tmp / "shots" / "1.01" / "stills" / "1.01_start_s1.png"
        still.write_bytes(board.read_bytes())
        r = api.review(self.p, "1.01", present=True, vision=False)
        self.assertFalse(r["may_approve"])
        self.assertTrue(any(m.get("source") == "decisions" for m in r["taste_memory"]))
        self.assertTrue(any(m.get("source") == "card" for m in r["taste_memory"]))
        self.assertTrue(r.get("candidates"))
        self.assertTrue(any(c.get("status") == "fail" for c in r["candidates"]))
        self.assertFalse(r["may_present"])
        self.assertTrue(r.get("fix_hint"))

    def test_present_gate_allows_distinct_still(self):
        from PIL import Image as Im
        Im.new("RGB", (64, 64), (200, 40, 40)).save(
            self.tmp / "shots" / "1.01" / "stills" / "1.01_start_s1.png"
        )
        r = api.review(self.p, "1.01", present=True, vision=False)
        self.assertFalse(r["may_approve"])
        self.assertTrue(r["may_present"])
        self.assertEqual(r.get("action"), "present")
        self.assertTrue(any(c.get("status") == "pass" for c in r["candidates"]))
        self.assertTrue(r.get("show"))

    def test_present_gate_latest_batch_only_and_preserve_source(self):
        """Older seeds must not rescue may_present; wrong preserve source hard-blocks."""
        from PIL import Image as Im
        from media_cooker import decisions

        d = self.tmp / "shots" / "1.01"
        # five distinct stills; gate should only score the latest 4
        for i, color in enumerate([(200, 40, 40), (40, 200, 40), (40, 40, 200), (200, 200, 40), (200, 40, 200)], start=1):
            Im.new("RGB", (64, 64), color).save(d / "stills" / f"1.01_start_s{i}.png")
        r = api.review(self.p, "1.01", present=True, vision=False)
        seeds = [int(Path(c["file"]).stem.rsplit("_s", 1)[-1]) for c in r["candidates"]]
        self.assertEqual(seeds, [2, 3, 4, 5])

        # locked plate + wrong preserve source → hold
        (self.tmp / "set" / "plates").mkdir(parents=True)
        Im.new("RGB", (32, 48), (30, 30, 30)).save(self.tmp / "set" / "plates" / "locked_plate.png")
        id_im = Im.new("RGB", (64, 64), (0, 0, 0))
        for y in range(10, 50):
            for x in range(10, 30):
                id_im.putpixel((x, y), (0, 255, 0))
        id_im.save(d / "blocking" / "1.01_photo_id.png")
        # source is flat white — not the locked plate
        Im.new("RGB", (64, 64), (255, 255, 255)).save(d / "stills" / "_hold_src.png")
        decisions.append(
            self.p, "C5", "shot:1.01", "note",
            "Framed photograph must be the locked plate.",
        )
        card = (d / "shot.yaml").read_text(encoding="utf-8")
        (d / "shot.yaml").write_text(
            card
            + "\nstill_preserve:\n  start:\n    id: shots/1.01/blocking/1.01_photo_id.png\n"
            "    source: shots/1.01/stills/_hold_src.png\n"
            "    canon: set/plates/locked_plate.png\n", encoding="utf-8", newline="\n"
        )
        # reload project units from disk
        self.p = Project(self.tmp)
        r2 = api.review(self.p, "1.01", present=True, vision=False)
        self.assertFalse(r2["may_present"])
        self.assertEqual(r2.get("action"), "hold")
        self.assertTrue(any(f.get("id", "").startswith("preserve_source") for f in r2["findings"]))
        self.assertIn("plate", r2.get("taste_themes") or [])

    def test_claim_note_and_media_lineage(self):
        c = api.claim(self.p, "1.01", note="fixing still in Krita")
        self.assertEqual(c["note"], "fixing still in Krita")
        m = api.media(self.p, "1.01")
        self.assertEqual(m["lineage"][0]["unit"], "1.01")
        self.assertIn("polish", m["lineage"][0]["polish"])
        self.assertEqual(m["where"], "cooker where 1.01")

    def test_voice_pack_copies_refs(self):
        out = api.voice_pack(self.p, "ada")
        self.assertTrue((self.tmp / out["out"] / "voice.json").is_file())
        self.assertTrue(any(Path(f).name == "ref.wav" for f in out["files"]))
        self.assertEqual(out["style"], "gritty test vocal")

    def test_status_still_has_next_after_agency_fields(self):
        s = api.status(self.p)
        self.assertIn("next", s)
        self.assertIn("autopilot", s)
        self.assertIn("reviewer", s)
        self.assertIn("fps", s)


if __name__ == "__main__":
    unittest.main()
