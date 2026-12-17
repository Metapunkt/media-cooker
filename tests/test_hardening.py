"""Phase 1 harness hardening tests: generation traps, state-machine loopholes, and mechanical present-gate enforcement.
No GPU or ComfyUI required.

    pipeline/.venv/bin/python -m unittest pipeline.tests.test_hardening
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

from PIL import Image, ImageDraw  # noqa: E402

from media_cooker import api, book, chat, cli, decisions, gates, guards, review, runtime, sheets, shots, stills  # noqa: E402
from media_cooker.adapters import still as still_ad  # noqa: E402
from media_cooker.project import Project  # noqa: E402

CONFIG = """name: Hardening
fps: 24
still_style: "Lagos exterior skyline and bridge. Warm lamp light."
still_style_insert: "Interior evening lamp light, photographic textures, no text."
cast:
  lola:
    references:
      default: casting/lola_front.png
      back: casting/lola_back.png
    lora: lola_still.safetensors
    lora_strength: 0.55
    trigger: l0la woman,
    tokens:
      casual: c4sual,
    canon: "Picture 2 is her front face (eyes, nose, lips)."
    canon_back: "Seen from behind, short black coily hair, face not visible."
    costumes:
      casual: "Cream shirt with narrow V at the throat and left chest pocket."
    costumes_back:
      casual: "Cream shirt seen from behind, smooth plain back drape."
"""

CARD_BACK = """id: '2.01'
cast: [lola]
costume: casual
route: i2v
framing: "MS behind Lola, 35 mm."
face_visible: false
duration: 2
still:
  start: Back to camera looking at the mannequin.
take:
  frames: 49
  seeds: [1, 2]
  start: shots/2.01/stills/2.01_start_s1.png
  prompt: She stands still.
"""

CARD_INSERT = """id: '1.09'
cast: []
route: i2v
framing: "ECU insert, 85 mm: framed photograph on shelf."
duration: 2
still:
  start: Framed black and white photograph on the wooden shelf.
take:
  frames: 49
  seeds: [1, 2]
  start: shots/1.09/stills/1.09_start_s1.png
  prompt: Hold still.
"""


class FakeComfy:
    def __init__(self, out_colors=None):
        self.staged = []
        self.out_colors = list(out_colors or [])
        self._idx = 0

    def stage(self, path, name):
        self.staged.append((Path(path).name, name))
        return name

    def free(self, unload=False):
        pass

    def run(self, graph):
        return {"ok": True}

    def fetch(self, result, dst, node="16"):
        color = self.out_colors[self._idx] if self._idx < len(self.out_colors) else (200, 40, 40)
        self._idx += 1
        im = Image.new("RGB", (64, 64), color)
        # ensure non-flat so guards.void doesn't void it
        ImageDraw.Draw(im).rectangle((8, 8, 28, 28), fill=(color[0] ^ 90, color[1] ^ 60, color[2] ^ 30))
        im.save(dst)
        return dst


class Hardening(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_harden_"))
        (self.tmp / "project.yaml").write_text(CONFIG, encoding="utf-8", newline="\n")
        (self.tmp / "decisions.log").touch()
        (self.tmp / "casting").mkdir()
        Image.new("RGB", (32, 32), (100, 70, 50)).save(self.tmp / "casting" / "lola_front.png")
        Image.new("RGB", (32, 32), (40, 30, 25)).save(self.tmp / "casting" / "lola_back.png")
        for sid, card in (("2.01", CARD_BACK), ("1.09", CARD_INSERT)):
            d = self.tmp / "shots" / sid
            (d / "blocking").mkdir(parents=True)
            (d / "stills").mkdir()
            (d / "takes").mkdir()
            (d / "shot.yaml").write_text(card, encoding="utf-8", newline="\n")
            board = Image.new("RGB", (64, 64), (80, 80, 80))
            ImageDraw.Draw(board).rectangle((4, 4, 24, 24), fill=(120, 120, 120))
            board.save(d / "blocking" / f"{sid}_start_preview.png")
            Image.new("L", (64, 64), 0).save(d / "blocking" / f"{sid}_start_matte.png")
        self.p = Project(self.tmp)
        self._old_actor = os.environ.get("COOKER_ACTOR")
        os.environ["COOKER_ACTOR"] = "director"

    def tearDown(self):
        if self._old_actor is None:
            os.environ.pop("COOKER_ACTOR", None)
        else:
            os.environ["COOKER_ACTOR"] = self._old_actor
        shutil.rmtree(self.tmp, ignore_errors=True)

    def unit(self, uid):
        return next(u for u in shots.load(self.p) if u.id == uid)

    def approve_basics(self, sid="2.01"):
        api.approve(self.p, "C1", "project", "ok")
        api.approve(self.p, "C2", "project", "ok")
        api.approve(self.p, "C3", "cast:lola", "ok")
        api.approve(self.p, "C4", f"shot:{sid}", "ok")

    # --- 1. Pipeline generation traps ---

    def test_back_view_skips_front_portrait_and_front_canon(self):
        u = self.unit("2.01")
        comfy = FakeComfy()
        render = u.folder / "blocking" / "2.01_start_preview.png"
        images, loras, face_anchor, prompt = still_ad._authored(self.p, comfy, u, "start", render, render)
        self.assertIsNone(face_anchor)
        self.assertEqual(len(loras), 1)
        staged_names = [src for src, _ in comfy.staged]
        self.assertNotIn("lola_front.png", staged_names)
        self.assertIn("lola_back.png", staged_names)
        self.assertIn("smooth plain back drape", prompt)
        self.assertIn("face not visible", prompt)
        self.assertNotIn("eyes, nose, lips", prompt)
        self.assertNotIn("narrow V at the throat", prompt)
        self.assertNotIn("left chest pocket", prompt)

    def test_back_view_without_back_ref_stages_only_board(self):
        # Remove back reference; still must NOT fall back to front portrait!
        (self.tmp / "project.yaml").write_text(CONFIG.replace("      back: casting/lola_back.png\n", ""), encoding="utf-8", newline="\n")
        self.p = Project(self.tmp)
        u = self.unit("2.01")
        comfy = FakeComfy()
        render = u.folder / "blocking" / "2.01_start_preview.png"
        images, _, face_anchor, prompt = still_ad._authored(self.p, comfy, u, "start", render, render)
        self.assertIsNone(face_anchor)
        self.assertEqual(len(images), 1)
        self.assertNotIn("lola_front.png", [src for src, _ in comfy.staged])

    def test_front_view_keeps_front_portrait_and_canon(self):
        card = self.tmp / "shots" / "2.01" / "shot.yaml"
        card.write_text(CARD_BACK.replace("face_visible: false", "face_visible: true"), encoding="utf-8", newline="\n")
        u = self.unit("2.01")
        comfy = FakeComfy()
        render = u.folder / "blocking" / "2.01_start_preview.png"
        images, _, face_anchor, prompt = still_ad._authored(self.p, comfy, u, "start", render, render)
        self.assertIsNotNone(face_anchor)
        self.assertEqual(face_anchor.name, "lola_front.png")
        self.assertIn("eyes, nose, lips", prompt)
        self.assertIn("narrow V at the throat", prompt)

    def test_qwen_three_image_cap_fails_fast(self):
        with self.assertRaisesRegex(ValueError, "at most 3"):
            still_ad.graph(["a.png", "b.png", "c.png", "d.png"], "prompt", 1, "p")
        ref1 = self.tmp / "r1.png"
        ref2 = self.tmp / "r2.png"
        Image.new("RGB", (16, 16), (1, 2, 3)).save(ref1)
        Image.new("RGB", (16, 16), (4, 5, 6)).save(ref2)
        card = self.tmp / "shots" / "2.01" / "shot.yaml"
        card.write_text(CARD_BACK + "still_refs: [r1.png, r2.png]\n", encoding="utf-8", newline="\n")
        u = self.unit("2.01")
        render = u.folder / "blocking" / "2.01_start_preview.png"
        # Picture 1 (board) + lola_back + r1 + r2 = 4 > 3
        with self.assertRaisesRegex(ValueError, "3-image limit"):
            still_ad._authored(self.p, FakeComfy(), u, "start", render, render)

    def test_insert_uses_still_style_insert_and_override_false(self):
        u = self.unit("1.09")
        render = u.folder / "blocking" / "1.09_start_preview.png"
        _, _, _, prompt = still_ad._authored(self.p, FakeComfy(), u, "start", render, render)
        self.assertIn("Interior evening lamp light", prompt)
        self.assertNotIn("skyline", prompt)
        card = self.tmp / "shots" / "1.09" / "shot.yaml"
        card.write_text(CARD_INSERT + "still_style: false\n", encoding="utf-8", newline="\n")
        _, _, _, prompt2 = still_ad._authored(self.p, FakeComfy(), self.unit("1.09"), "start", render, render)
        self.assertNotIn("Interior evening lamp light", prompt2)
        self.assertNotIn("skyline", prompt2)

    def test_still_preserve_rejects_hold_and_missing_id(self):
        u_dir = self.tmp / "shots" / "2.01"
        id_im = Image.new("RGB", (64, 64), (0, 0, 0))
        ImageDraw.Draw(id_im).rectangle((10, 10, 30, 30), fill=(0, 255, 0))
        id_im.save(u_dir / "blocking" / "2.01_start_id.png")
        (u_dir / "stills" / "_hold").mkdir()
        Image.new("RGB", (64, 64), (50, 50, 50)).save(u_dir / "stills" / "_hold" / "bad.png")
        (u_dir / "shot.yaml").write_text(
            CARD_BACK
            + "still_preserve:\n  start:\n    id: shots/2.01/blocking/2.01_start_id.png\n"
            "    source: shots/2.01/stills/_hold/bad.png\n", encoding="utf-8", newline="\n"
        )
        u = self.unit("2.01")
        render = u_dir / "blocking" / "2.01_start_preview.png"
        with self.assertRaisesRegex(ValueError, "_hold"):
            still_ad._validate_preserve(self.p, u, "start", render)

        # Default source (board preview) passes validation
        (u_dir / "shot.yaml").write_text(
            CARD_BACK + "still_preserve:\n  start:\n    id: shots/2.01/blocking/2.01_start_id.png\n", encoding="utf-8", newline="\n"
        )
        still_ad._validate_preserve(self.p, self.unit("2.01"), "start", render)

        # Missing id fails loud
        (u_dir / "blocking" / "2.01_start_id.png").unlink()
        with self.assertRaises(FileNotFoundError):
            still_ad._validate_preserve(self.p, self.unit("2.01"), "start", render)

    # --- 2. State-machine & guard loopholes ---

    def test_actor_default_non_tty_is_agent_cli(self):
        os.environ.pop("COOKER_ACTOR", None)
        fake_non_tty = mock.MagicMock()
        fake_non_tty.isatty.return_value = False
        with mock.patch.object(sys, "stdin", fake_non_tty):
            self.assertEqual(runtime.actor_default(), "agent:cli")
        fake_tty = mock.MagicMock()
        fake_tty.isatty.return_value = True
        with mock.patch.object(sys, "stdin", fake_tty):
            self.assertEqual(runtime.actor_default(), "director")
        os.environ["COOKER_ACTOR"] = "agent:mcp"
        self.assertEqual(runtime.actor_default(), "agent:mcp")

    def test_agent_notes_do_not_reset_eight_candidate_stop_rule(self):
        u = self.unit("2.01")
        qdir = u.folder / "stills" / "_failed_gate"
        qdir.mkdir(parents=True)
        # 4 active + 4 quarantined = 8 total
        for s in range(1, 5):
            Image.new("RGB", (8, 8)).save(u.folder / "stills" / f"2.01_start_s{s}.png")
        for s in range(5, 9):
            Image.new("RGB", (8, 8)).save(qdir / f"2.01_start_s{s}.png")
        with self.assertRaisesRegex(gates.GateError, "8 stills"):
            guards.rounds(self.p, [u], "stills", [9])

        # Agent writes a note — MUST NOT reset the counter!
        time.sleep(1.1)
        api.approve(self.p, "C5", "shot:2.01", "agent excuse note", verdict="note", by="agent:cli")
        with self.assertRaisesRegex(gates.GateError, "8 stills"):
            guards.rounds(self.p, [u], "stills", [9])

        # Director writes a note — DOES reset the counter!
        api.approve(self.p, "C5", "shot:2.01", "director diagnosis", verdict="note", by="director")
        guards.rounds(self.p, [u], "stills", [9, 10])

    def test_unchanged_inputs_refused_after_held_run(self):
        u = self.unit("2.01")
        guards.record_run(self.p, [u], "stills", held=True)
        with self.assertRaisesRegex(gates.GateError, "inputs have not changed"):
            guards.rounds(self.p, [u], "stills", [5, 6])
        # Editing shot.yaml changes the fingerprint: multi-seed still requires 1-seed probe first
        card = u.folder / "shot.yaml"
        card.write_text(card.read_text(encoding="utf-8") + "# tweaked\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(gates.GateError, "1 seed"):
            guards.rounds(self.p, [self.unit("2.01")], "stills", [5, 6])
        # 1-seed probe is allowed!
        guards.rounds(self.p, [self.unit("2.01")], "stills", [5])

    def test_c6_hash_drift_and_takes_verify_c5_hashes(self):
        self.approve_basics("2.01")
        u = self.unit("2.01")
        s1 = u.folder / "stills" / "2.01_start_s1.png"
        Image.new("RGB", (32, 32), (10, 20, 30)).save(s1)
        api.approve(self.p, "C5", "shot:2.01", "s1", [self.p.rel(s1)])
        pb = book.write(self.p, [u])
        api.approve(self.p, "C6", "shot:2.01", "go", [self.p.rel(pb), self.p.rel(u.folder / "shot.yaml")])
        api.gate_for_job(self.p, "takes", "2.01")

        # Tampering with prompt_book.md invalidates C6 while C7 is pending
        pb.write_text(pb.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8", newline="\n")
        c6_state = next(s for s in gates.unit_states(self.p, u) if s.checkpoint == "C6")
        self.assertEqual(c6_state.status, "changed")
        with self.assertRaises(gates.GateError):
            api.gate_for_job(self.p, "takes", "2.01")

        # Re-approve legacy C6 with empty files -> stays approved, BUT swapping take.start still fails verify_take_inputs!
        api.approve(self.p, "C6", "shot:2.01", "legacy empty files", [])
        c6_state2 = next(s for s in gates.unit_states(self.p, u) if s.checkpoint == "C6")
        self.assertEqual(c6_state2.status, "approved")
        # Swap take.start to unapproved still
        s2 = u.folder / "stills" / "2.01_start_s2.png"
        Image.new("RGB", (32, 32), (90, 90, 90)).save(s2)
        (u.folder / "shot.yaml").write_text(CARD_BACK.replace("2.01_start_s1.png", "2.01_start_s2.png"), encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(gates.GateError, "not the unchanged still approved at C5"):
            api.gate_for_job(self.p, "takes", "2.01")
        # Re-approve C6 with prompt_book + approve C7 -> delivered shot stays approved even if prompt_book touched later
        (u.folder / "shot.yaml").write_text(CARD_BACK, encoding="utf-8", newline="\n")
        api.approve(self.p, "C6", "shot:2.01", "go", [self.p.rel(pb)])
        t1 = u.folder / "takes" / "2.01_s1.mp4"
        t1.write_bytes(b"fake-video")
        api.approve(self.p, "C7", "shot:2.01", "take ok", [self.p.rel(t1)])
        pb.write_text(pb.read_text(encoding="utf-8") + "\n# post-delivery note\n", encoding="utf-8", newline="\n")
        states = {s.checkpoint: s.status for s in gates.unit_states(self.p, self.unit("2.01"))}
        self.assertEqual(states, {"C4": "approved", "C5": "approved", "C6": "approved", "C7": "approved"})

    # --- 3. Mechanical present-gate enforcement ---

    def test_sheets_max_cols_wraps_grid(self):
        imgs = []
        for i in range(4):
            p = self.tmp / f"c{i}.png"
            Image.new("RGB", (64, 36), (40 * i, 80, 120)).save(p)
            imgs.append((p, f"s{i}"))
        out_wide = self.tmp / "wide.png"
        out_wrap = self.tmp / "wrap.png"
        sheets.grid([("row", imgs)], out_wide, cell_w=100)
        sheets.grid([("row", imgs)], out_wrap, cell_w=100, max_cols=2)
        with Image.open(out_wide) as im1, Image.open(out_wrap) as im2:
            w1, h1 = im1.size
            w2, h2 = im2.size
        self.assertLess(w2, w1)
        self.assertGreater(h2, h1)

    def test_stills_run_hold_quarantines_and_withholds_sheet_and_status_media_honor_hold(self):
        self.approve_basics("2.01")
        api.reviewer(self.p, True)
        u = self.unit("2.01")
        # Plant a stale contact sheet from an earlier round — HOLD must remove/move it!
        stale_sheet = u.folder / "stills" / "2.01_stills.png"
        Image.new("RGB", (32, 32), (10, 10, 10)).save(stale_sheet)

        # Fake ComfyUI returning exact board copy -> board_mad = 0 -> FAIL -> HOLD
        board_bytes = (u.folder / "blocking" / "2.01_start_preview.png").read_bytes()

        class BoardCopyComfy(FakeComfy):
            def fetch(self, result, dst, node="16"):
                dst.write_bytes(board_bytes)
                return dst

        with mock.patch.object(stills, "Comfy", return_value=BoardCopyComfy()), \
             mock.patch.object(review, "_vision_available", return_value=None):
            sheet, index, report = stills.run(self.p, [u], [1, 2])

        self.assertIsNone(sheet)
        self.assertEqual(index, {})
        self.assertFalse(stale_sheet.is_file())
        self.assertTrue((u.folder / "stills" / "_hold" / "held_2.01_stills.png").is_file())
        self.assertFalse(report["may_present"])
        self.assertEqual(len(report["quarantined"]), 2)
        self.assertTrue((u.folder / "stills" / "_failed_gate" / "2.01_start_s1.png").is_file())
        self.assertFalse((u.folder / "stills" / "2.01_start_s1.png").is_file())

        # status() and media() and job_outcome() ALL honor the HOLD!
        st = api.status(self.p, "2.01")
        self.assertTrue(st["next"].get("held"))
        self.assertIn("HELD", st["next"]["action"])
        self.assertNotIn("2.01_stills.png", st["next"]["action"])

        m = api.media(self.p, "2.01")
        self.assertIsNone(m["look"])
        self.assertFalse(m["review_hold"]["may_present"])
        self.assertTrue(any("_failed_gate" in a["path"] for a in m["aside"]))

        outcome = api.job_outcome(self.p, {"status": "done", "result": {"sheet": None, "candidates": {}, "review": report}})
        self.assertIn("HELD", outcome)
        self.assertNotIn("Open", outcome)

        # Unchanged retry immediately blocked by guards.rounds
        with self.assertRaisesRegex(gates.GateError, "inputs have not changed"):
            guards.rounds(self.p, [u], "stills", [3, 4])

    def test_stills_run_mixed_quarantines_only_bad_and_builds_sheet_for_pass(self):
        self.approve_basics("2.01")
        api.reviewer(self.p, True)
        u = self.unit("2.01")
        board_bytes = (u.folder / "blocking" / "2.01_start_preview.png").read_bytes()

        class MixedComfy(FakeComfy):
            def fetch(self, result, dst, node="16"):
                self._idx += 1
                if self._idx == 1:
                    dst.write_bytes(board_bytes)  # fails board_mad
                    return dst
                im = Image.new("RGB", (64, 64), (210, 40, 30))
                ImageDraw.Draw(im).rectangle((10, 10, 36, 36), fill=(20, 180, 90))
                im.save(dst)
                return dst

        class FakeResp:
            def __init__(self, body):
                self._body = body
            def read(self):
                return self._body.encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        pass_v1 = json.dumps({
            "orientation_ok": True, "orientation_note": "ok",
            "character_likeness_ok": True, "character_likeness_note": "ok",
            "costume_match_ok": True, "costume_match_note": "ok",
            "costume_props_ok": True, "costume_props_note": "ok",
            "preserve_seam_ok": True, "preserve_seam_note": "ok",
            "photoreal_ok": True, "photoreal_note": "ok",
            "director_notes_ok": True, "director_notes_note": "n/a",
            "defects": [],
        })
        pass_v2 = json.dumps({
            "anatomy_ok": True, "anatomy_note": "ok",
            "face_subject_ok": True, "face_subject_note": "ok",
            "objects_artifacts_ok": True, "objects_artifacts_note": "ok",
            "general_defects": [], "fit_to_show": True,
        })

        def fake_vision_ok(req, timeout=150):
            msg = json.loads(req.data)["messages"][0]["content"]
            body = pass_v2 if "general_defects" in msg else pass_v1
            return FakeResp(json.dumps({"message": {"content": body}}))

        with mock.patch.object(stills, "Comfy", return_value=MixedComfy()), \
             mock.patch.object(review, "_vision_available", return_value=("http://127.0.0.1:11434", "gemma4:26b")), \
             mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_vision_ok):
            sheet, index, report = stills.run(self.p, [u], [1, 2])

        self.assertTrue(report["may_present"])
        self.assertIsNotNone(sheet)
        self.assertTrue(sheet.is_file())
        self.assertEqual(list(index.values()), ["shots/2.01/stills/2.01_start_s2.png"])
        self.assertTrue((u.folder / "stills" / "_failed_gate" / "2.01_start_s1.png").is_file())
        self.assertTrue((u.folder / "stills" / "2.01_start_s2.png").is_file())

    def test_stills_run_reviewer_off_keeps_existing_behavior(self):
        self.approve_basics("2.01")
        self.assertTrue(api.reviewer(self.p))
        api.reviewer(self.p, False)
        self.assertFalse(api.reviewer(self.p))
        u = self.unit("2.01")
        board_bytes = (u.folder / "blocking" / "2.01_start_preview.png").read_bytes()

        class BoardCopyComfy(FakeComfy):
            def fetch(self, result, dst, node="16"):
                dst.write_bytes(board_bytes)
                return dst

        with mock.patch.object(stills, "Comfy", return_value=BoardCopyComfy()):
            sheet, index, report = stills.run(self.p, [u], [1, 2])

        self.assertIsNone(report)
        self.assertIsNotNone(sheet)
        self.assertTrue(sheet.is_file())
        self.assertEqual(len(index), 2)
        self.assertFalse((u.folder / "stills" / "_failed_gate").exists())

    def test_cli_follow_exits_5_on_present_hold(self):
        fake_job = {
            "id": "j1",
            "status": "done",
            "exit": 0,
            "result": {"sheet": None, "candidates": {}, "review": {"may_present": False, "fix_hint": "raise denoise"}},
        }
        ns = mock.MagicMock(detach=False, json=False, cmd="stills", shot="2.01")
        with mock.patch.object(cli.jobs, "wait", return_value=fake_job):
            with self.assertRaises(RuntimeError) as ctx:
                cli._follow(self.p, ns, {"id": "j1"})
        self.assertEqual(getattr(ctx.exception, "exit_code", None), 5)
        self.assertIn("COOKER HOLD", str(ctx.exception))

    def test_chat_has_present_check_without_shadowing_sequencer_review(self):
        names = [t["function"]["name"] for t in chat.TOOLS]
        self.assertIn("review", names)
        self.assertIn("present_check", names)
        txt, actions, imgs = chat._call(self.p, "present_check", {"shot": "2.01"}, "director", None)
        data = json.loads(txt)
        self.assertEqual(data["shot"], "2.01")
        self.assertFalse(data["may_approve"])
        self.assertEqual(actions, [])

    # --- 4. Phase 2: non-circular deterministic checks & atomic cropped vision ---

    def test_preserve_id_mismatch_and_bad_dir_hold(self):
        u_dir = self.tmp / "shots" / "2.01"
        # Blender's true id pass has green box on the right (x=36..56)
        real_id = Image.new("RGB", (64, 64), (0, 0, 0))
        ImageDraw.Draw(real_id).rectangle((36, 20, 56, 44), fill=(0, 255, 0))
        real_id.save(u_dir / "blocking" / "2.01_start_id.png")
        # Hand-drawn misplaced mask has green box on the left (x=4..24) -> IoU = 0.0
        bad_id = Image.new("RGB", (64, 64), (0, 0, 0))
        ImageDraw.Draw(bad_id).rectangle((4, 20, 24, 44), fill=(0, 255, 0))
        bad_id.save(u_dir / "blocking" / "2.01_photo_id.png")
        (u_dir / "stills" / "_hold").mkdir()
        Image.new("RGB", (64, 64), (200, 50, 50)).save(u_dir / "stills" / "_hold" / "src.png")
        Image.new("RGB", (64, 64), (200, 40, 40)).save(u_dir / "stills" / "2.01_start_s1.png")
        (u_dir / "shot.yaml").write_text(
            CARD_BACK
            + "still_preserve:\n  start:\n    id: shots/2.01/blocking/2.01_photo_id.png\n"
            "    source: shots/2.01/stills/_hold/src.png\n", encoding="utf-8", newline="\n"
        )
        r = api.review(self.p, "2.01", present=True, vision=False)
        self.assertFalse(r["may_present"])
        ids = {f["id"] for f in r["findings"]}
        self.assertIn("preserve_id_mismatch_start", ids)
        self.assertIn("preserve_source_bad_dir_start", ids)

    def test_preserve_seam_detects_floating_box_over_smooth_wall(self):
        u_dir = self.tmp / "shots" / "2.01"
        # Smooth beige wall board (board perimeter jump = 0)
        board = Image.new("RGB", (128, 128), (120, 110, 100))
        board.save(u_dir / "blocking" / "2.01_start_preview.png")
        id_im = Image.new("RGB", (128, 128), (0, 0, 0))
        ImageDraw.Draw(id_im).rectangle((20, 20, 60, 70), fill=(0, 255, 0))
        id_im.save(u_dir / "blocking" / "2.01_start_id.png")
        # Candidate has distinct dark room (passes board_mad) + bright pasted rectangle matching board inside mask -> huge seam jump!
        cand = Image.new("RGB", (128, 128), (20, 20, 20))
        ImageDraw.Draw(cand).rectangle((20, 20, 60, 70), fill=(120, 110, 100))
        cand.save(u_dir / "stills" / "2.01_start_s1.png")
        (u_dir / "shot.yaml").write_text(
            CARD_BACK + "still_preserve:\n  start:\n    id: shots/2.01/blocking/2.01_start_id.png\n", encoding="utf-8", newline="\n"
        )
        r = api.review(self.p, "2.01", present=True, vision=False)
        self.assertFalse(r["may_present"])
        self.assertTrue(any("floating/paste seam" in i for i in r["candidates"][0]["issues"]))

    def test_tile_median_mad_and_layout_corr_catch_3d_room_and_hallucinated_layout(self):
        u_dir = self.tmp / "shots" / "2.01"
        # High-contrast board: dark left half, bright right half (std >> 12)
        board = Image.new("RGB", (128, 72), (30, 30, 30))
        ImageDraw.Draw(board).rectangle((64, 0, 127, 71), fill=(210, 200, 190))
        board.save(u_dir / "blocking" / "2.01_start_preview.png")
        (u_dir / "shot.yaml").write_text(CARD_BACK + "still_denoise: 0.85\n", encoding="utf-8", newline="\n")

        # s1: identical to board on 14/16 tiles, giant red blob on 2 tiles (global MAD > 18, tile median = 0!)
        s1 = board.copy()
        ImageDraw.Draw(s1).rectangle((0, 0, 48, 36), fill=(255, 0, 0))
        s1.save(u_dir / "stills" / "2.01_start_s1.png")

        # s2: inverted layout (bright left, dark right) -> luma_corr = -1.0 < 0.50!
        s2 = Image.new("RGB", (128, 72), (210, 200, 190))
        ImageDraw.Draw(s2).rectangle((64, 0, 127, 71), fill=(30, 30, 30))
        s2.save(u_dir / "stills" / "2.01_start_s2.png")

        r = api.review(self.p, "2.01", present=True, vision=False)
        self.assertFalse(r["may_present"])
        by_name = {Path(c["file"]).name: c for c in r["candidates"]}
        self.assertEqual(by_name["2.01_start_s1.png"]["status"], "fail")
        self.assertTrue(any("tile_median" in i for i in by_name["2.01_start_s1.png"]["issues"]))
        self.assertEqual(by_name["2.01_start_s2.png"]["status"], "fail")
        self.assertTrue(any("layout drifted" in i for i in by_name["2.01_start_s2.png"]["issues"]))

    def test_atomic_cropped_vision_filters_per_candidate_and_holds_if_all_fail(self):
        u_dir = self.tmp / "shots" / "2.01"
        for s, col in ((1, (200, 40, 40)), (2, (40, 180, 90))):
            im = Image.new("RGB", (64, 64), col)
            ImageDraw.Draw(im).rectangle((8, 8, 28, 28), fill=(col[0] ^ 80, col[1] ^ 50, col[2] ^ 40))
            im.save(u_dir / "stills" / f"2.01_start_s{s}.png")

        # s1 fails costume_props_ok, s2 passes continuity + quality audit -> s1 fails, s2 shows!
        qual_ok = json.dumps({
            "anatomy_ok": True, "anatomy_note": "ok",
            "face_subject_ok": True, "face_subject_note": "ok",
            "objects_artifacts_ok": True, "objects_artifacts_note": "ok",
            "general_defects": [], "fit_to_show": True,
        })
        responses = [
            json.dumps({
                "orientation_ok": True, "orientation_note": "back to camera",
                "costume_props_ok": False, "costume_props_note": "mannequin wearing woman's white V-neck shirt",
                "preserve_seam_ok": True, "preserve_seam_note": "ok",
                "photoreal_ok": True, "photoreal_note": "photographic",
                "defects": ["mannequin wearing shirt"],
            }),
            qual_ok,
            json.dumps({
                "orientation_ok": True, "orientation_note": "back to camera",
                "character_likeness_ok": True, "character_likeness_note": "matches ref",
                "costume_match_ok": True, "costume_match_note": "matches ref",
                "costume_props_ok": True, "costume_props_note": "clean matte mannequin",
                "preserve_seam_ok": True, "preserve_seam_note": "clean frame on shelf",
                "photoreal_ok": True, "photoreal_note": "photographic",
                "defects": [],
            }),
            qual_ok,
        ]
        idx = {"i": 0}

        class FakeResp:
            def __init__(self, body):
                self._body = body
            def read(self):
                return self._body.encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        def fake_urlopen(req, timeout=150):
            payload = json.dumps({"message": {"content": responses[idx["i"]]}})
            idx["i"] += 1
            return FakeResp(payload)

        with mock.patch.object(review, "_vision_available", return_value=("http://127.0.0.1:11434", "gemma4:26b")), \
             mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_urlopen):
            r = api.review(self.p, "2.01", present=True, vision=True)

        self.assertTrue(r["may_present"])
        self.assertEqual(r["show"], ["shots/2.01/stills/2.01_start_s2.png"])
        by_name = {Path(c["file"]).name: c for c in r["candidates"]}
        self.assertEqual(by_name["2.01_start_s1.png"]["status"], "fail")
        self.assertTrue(any("mannequin wearing" in i for i in by_name["2.01_start_s1.png"]["issues"]))
        self.assertEqual(by_name["2.01_start_s2.png"]["status"], "pass")

        # Now ALL candidates fail preserve_seam_ok -> COOKER HOLD!
        bad_all = json.dumps({
            "orientation_ok": True, "orientation_note": "ok",
            "costume_props_ok": True, "costume_props_note": "ok",
            "preserve_seam_ok": False, "preserve_seam_note": "floating grey box above photo",
            "photoreal_ok": True, "photoreal_note": "ok",
            "defects": ["floating grey box"],
        })
        (u_dir / "shot.yaml").write_text(CARD_BACK + "still_preserve:\n  start:\n    id: shots/2.01/blocking/2.01_start_preview.png\n", encoding="utf-8", newline="\n")
        with mock.patch.object(review, "_vision_available", return_value=("http://127.0.0.1:11434", "gemma4:26b")), \
             mock.patch.object(review.urllib.request, "urlopen", return_value=FakeResp(json.dumps({"message": {"content": bad_all}}))):
            r2 = api.review(self.p, "2.01", present=True, vision=True)
        self.assertFalse(r2["may_present"])
        self.assertEqual(r2["action"], "hold")
        self.assertEqual(r2["show"], [])

    def test_still_checks_fail_candidate_whose_mannequin_became_a_person(self):
        u_dir = self.tmp / "shots" / "2.01"
        for s, col in ((1, (200, 40, 40)), (2, (40, 180, 90))):
            Image.new("RGB", (64, 64), col).save(u_dir / "stills" / f"2.01_start_s{s}.png")
        (u_dir / "shot.yaml").write_text(
            CARD_BACK + "still_checks:\n  - ask: Is the figure in the arch a bare plastic dress form?\n    expect: true\n", encoding="utf-8", newline="\n"
        )
        all_ok = json.dumps({"orientation_ok": True, "character_likeness_ok": True, "costume_match_ok": True,
                             "costume_props_ok": True, "preserve_seam_ok": True,
                             "photoreal_ok": True, "defects": []})
        qual_ok = json.dumps({"anatomy_ok": True, "face_subject_ok": True, "objects_artifacts_ok": True,
                              "general_defects": [], "fit_to_show": True})
        seen = []

        class FakeResp:
            def __init__(self, body):
                self._body = body
            def read(self):
                return self._body.encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        def fake_urlopen(req, timeout=150):
            msg = json.loads(req.data)["messages"][0]
            if "general_defects" in msg["content"]:
                return FakeResp(json.dumps({"message": {"content": qual_ok}}))
            if "Question:" not in msg["content"]:
                return FakeResp(json.dumps({"message": {"content": all_ok}}))
            seen.append(msg["content"])
            first = len(seen) == 1
            answer = {"note": "dark hair, white shirt, trousers" if first else "smooth plastic form", "answer": not first}
            return FakeResp(json.dumps({"message": {"content": json.dumps(answer)}}))

        with mock.patch.object(review, "_vision_available", return_value=("http://127.0.0.1:11434", "gemma4:26b")), \
             mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_urlopen):
            r = api.review(self.p, "2.01", present=True, vision=True)

        by_name = {Path(c["file"]).name: c for c in r["candidates"]}
        self.assertEqual(by_name["2.01_start_s1.png"]["status"], "fail")
        self.assertTrue(any("vision check" in i and "white shirt" in i for i in by_name["2.01_start_s1.png"]["issues"]))
        self.assertEqual(by_name["2.01_start_s2.png"]["status"], "pass")
        self.assertEqual(r["show"], ["shots/2.01/stills/2.01_start_s2.png"])

    def test_preserve_locked_print_registers_radial_zoom_shift(self):
        """preserve_locked_print registers small (-14, -8) Qwen zoom shifts so off-center frames never double-print."""
        u_dir = self.p.root / "shots" / "2.01"
        (u_dir / "blocking").mkdir(parents=True, exist_ok=True)
        (u_dir / "stills").mkdir(parents=True, exist_ok=True)
        (u_dir / "shot.yaml").write_text(
            CARD_BACK + "still_preserve:\n  start:\n    id: shots/2.01/blocking/2.01_start_id.png\n", encoding="utf-8", newline="\n"
        )
        # Board has a dark oak frame + bright inner print + shelf bar at (120..180, 120..180)
        board = Image.new("RGB", (320, 240), (140, 130, 120))
        d = ImageDraw.Draw(board)
        d.rectangle((116, 116, 184, 184), fill=(70, 50, 35))
        d.rectangle((124, 124, 176, 176), fill=(210, 200, 185))
        d.rectangle((144, 144, 156, 156), fill=(30, 25, 20))  # distinctive portrait center dot
        d.rectangle((90, 185, 210, 194), fill=(95, 70, 45))
        board.save(u_dir / "blocking" / "2.01_start_preview.png")
        id_im = Image.new("RGB", (320, 240), (0, 0, 0))
        ImageDraw.Draw(id_im).rectangle((116, 116, 184, 184), fill=(0, 255, 0))
        id_im.save(u_dir / "blocking" / "2.01_start_id.png")
        # Simulated Qwen still shifted by (-14, -8) with slightly warmer wall and altered interior face
        still_im = Image.new("RGB", (320, 240), (148, 134, 122))
        ds = ImageDraw.Draw(still_im)
        ds.rectangle((102, 108, 170, 176), fill=(65, 45, 30))
        ds.rectangle((110, 116, 162, 168), fill=(190, 170, 155))
        ds.rectangle((76, 177, 196, 186), fill=(90, 65, 40))
        still_p = u_dir / "stills" / "2.01_start_s1.png"
        still_im.save(still_p)

        unit = next(u for u in shots.load(self.p) if u.id == "2.01")
        still_ad.preserve_locked_print(self.p, unit, "start", still_p, u_dir / "blocking" / "2.01_start_preview.png")
        out = Image.open(still_p).convert("RGB")
        # Registered paste lands the board's dark center dot at shifted (136, 142) = (150-14, 150-8)
        cx, _, _ = out.getpixel((136, 142))
        self.assertLess(cx, 60)
        # And old unshifted right edge (178, 150) remains smooth wall, NOT a ghosted second frame!
        wx, _, _ = out.getpixel((178, 150))
        self.assertGreater(wx, 130)

    def test_held_batch_moves_passing_stills_to_hold_dir(self):
        self.approve_basics("2.01")
        api.reviewer(self.p, True)
        u = self.unit("2.01")

        class CleanComfy(FakeComfy):
            def fetch(self, result, dst, node="16"):
                im = Image.new("RGB", (64, 64), (210, 40, 30))
                ImageDraw.Draw(im).rectangle((10, 10, 36, 36), fill=(20, 180, 90))
                im.save(dst)
                return dst

        # Simulate a shot-level blocking finding while the candidate itself passed
        def fake_after_gen(project, unit_list, *, candidates=None, vision=True):
            cand_rel = project.rel(candidates[0])
            return {
                "shot": "2.01",
                "may_present": False,
                "candidates": [{"file": cand_rel, "status": "pass", "checks": {}}],
                "findings": [{"id": "void_stills", "status": "fail", "blocks_present": True}],
                "fix_hint": "restart Comfy",
            }

        with mock.patch.object(stills, "Comfy", return_value=CleanComfy()), \
             mock.patch.object(review, "after_generation", side_effect=fake_after_gen):
            sheet, index, report = stills.run(self.p, [u], [1])

        self.assertFalse(report["may_present"])
        self.assertIsNone(sheet)
        self.assertEqual(index, {})
        # The passing still MUST NOT remain in stills/; it must be moved to stills/_hold/
        self.assertFalse((u.folder / "stills" / "2.01_start_s1.png").exists())
        self.assertTrue((u.folder / "stills" / "_hold" / "2.01_start_s1.png").is_file())
        self.assertEqual(report.get("held_files"), ["shots/2.01/stills/_hold/2.01_start_s1.png"])

    def test_void_check_ignores_prior_voids_during_clean_new_batch(self):
        self.approve_basics("2.01")
        u = self.unit("2.01")
        void_dir = u.folder / "stills" / "_void"
        void_dir.mkdir(parents=True, exist_ok=True)
        old_void = void_dir / "2.01_start_s1.png"
        Image.new("RGB", (64, 64), (0, 0, 0)).save(old_void)

        fresh = u.folder / "stills" / "2.01_start_s9.png"
        Image.new("RGB", (64, 64), (210, 40, 30)).save(fresh)

        # Standalone review (only_files=None) still blocks on _void/ files
        standalone = review._check_void(self.p, u, only_files=None)
        self.assertTrue(any(f["id"] == "void_stills" and f["blocks_present"] for f in standalone))

        # Batch review (only_files=[fresh]) with empty guards.voided does NOT block on stale _void/
        guards.voided.clear()
        clean_batch = review._check_void(self.p, u, only_files=[fresh])
        self.assertFalse(any(f.get("blocks_present") for f in clean_batch))
        self.assertTrue(any(f["id"] == "void_stills_prior" for f in clean_batch))

        # Batch review when THIS run voided a file DOES block
        guards.voided.append(str(old_void))
        try:
            bad_batch = review._check_void(self.p, u, only_files=[fresh])
            self.assertTrue(any(f["id"] == "void_stills" and f["blocks_present"] for f in bad_batch))
        finally:
            guards.voided.clear()


if __name__ == "__main__":
    unittest.main()
