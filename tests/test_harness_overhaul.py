"""Tests for the fail-closed harness overhaul:
- Reviewer defaults ON; director-only toggle; director & agent model configuration (local & API)
- Fail-closed vision gate (missing config, HTTP/network error, mid-batch error, unanswered still_checks)
- General quality & anatomy audit + non-empty `defects` blocking + always-on `photoreal_ok` + open director notes
- Multi-provider vision client (ollama, openai, anthropic, gemini)
- C7 takes review & quarantine via 5-frame strips
- C4 board-hash verification + non-destructive board archiving & overwrite guard
- 1-seed probe after hold & 2-consecutive-hold stop rule
- Provenance tamper detection & director `cooker resume` manual handoff
- Pre-flight check (`api.preflight` / `cooker check`)
- Standalone `review --present --quarantine`
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

from PIL import Image, ImageDraw  # noqa: E402

from media_cooker import api, blocking, decisions, gates, guards, preflight, review, shots, takes, vision  # noqa: E402
from media_cooker.project import Project  # noqa: E402

CONFIG = """name: Overhaul
fps: 24
still_style: "Lagos skyline and bridge. One person only. Warm lamp light."
blender:
  binary: /usr/bin/true
  hook: hook.py
set: set.blend
cast:
  lola:
    references:
      default: casting/lola_front.png
      back: casting/lola_back.png
    lora: lola_still.safetensors
    lora_strength: 0.55
    trigger: l0la woman,
    canon: "Picture 2 is her front face."
    canon_back: "Seen strictly from behind, face not visible."
"""

CARD = """id: '2.01'
cast: [lola]
costume: casual
route: i2v
framing: "MS interior room behind Lola, 24 mm."
face_visible: false
duration: 2
camera: {pos: [0, 0, 1], target: [0, 2, 1], lens_mm: 24}
still:
  start: Back to camera looking at the plastic mannequin in the arch.
take:
  frames: 41
  seeds: [1, 2]
  start: shots/2.01/stills/2.01_start_s1.png
  prompt: Smooth rack focus from her back to the mannequin.
  negative: push-in, turning head
"""


class FakeResp:
    def __init__(self, body):
        self._body = body if isinstance(body, str) else json.dumps(body)

    def read(self):
        return self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def _ok_continuity(**overrides):
    base = {
        "orientation_ok": True, "orientation_note": "back to camera",
        "character_likeness_ok": True, "character_likeness_note": "matches locked cast ref profile and build",
        "costume_match_ok": True, "costume_match_note": "matches locked cast ref shirt sleeves and drape",
        "costume_props_ok": True, "costume_props_note": "matches card",
        "preserve_seam_ok": True, "preserve_seam_note": "ok",
        "photoreal_ok": True, "photoreal_note": "photographic",
        "director_notes_ok": True, "director_notes_note": "resolved",
        "defects": [],
    }
    base.update(overrides)
    return json.dumps(base)


def _ok_quality(**overrides):
    base = {
        "anatomy_ok": True, "anatomy_note": "clean hands and limbs",
        "face_subject_ok": True, "face_subject_note": "photographic",
        "objects_artifacts_ok": True, "objects_artifacts_note": "clean props",
        "general_defects": [],
        "fit_to_show": True,
    }
    base.update(overrides)
    return json.dumps(base)


def _ok_take(**overrides):
    base = {
        "continuity_ok": True, "continuity_note": "consistent across frames",
        "motion_camera_ok": True, "motion_camera_note": "static rack focus",
        "anatomy_quality_ok": True, "anatomy_quality_note": "clean anatomy and mannequin",
        "defects": [],
        "fit_to_show": True,
    }
    base.update(overrides)
    return json.dumps(base)


class HarnessOverhaul(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_overhaul_"))
        (self.tmp / "project.yaml").write_text(CONFIG, encoding="utf-8", newline="\n")
        (self.tmp / "decisions.log").touch()
        (self.tmp / "hook.py").write_text("", encoding="utf-8", newline="\n")
        (self.tmp / "set.blend").write_text("", encoding="utf-8", newline="\n")
        (self.tmp / "casting").mkdir()
        Image.new("RGB", (32, 32), (100, 70, 50)).save(self.tmp / "casting" / "lola_front.png")
        Image.new("RGB", (32, 32), (40, 30, 25)).save(self.tmp / "casting" / "lola_back.png")
        d = self.tmp / "shots" / "2.01"
        (d / "blocking").mkdir(parents=True)
        (d / "stills").mkdir()
        (d / "takes").mkdir()
        (d / "shot.yaml").write_text(CARD, encoding="utf-8", newline="\n")
        board = Image.new("RGB", (64, 64), (80, 80, 80))
        ImageDraw.Draw(board).rectangle((4, 4, 24, 24), fill=(120, 120, 120))
        board.save(d / "blocking" / "2.01_start_preview.png")
        self.p = Project(self.tmp)
        self._old_actor = os.environ.get("COOKER_ACTOR")
        os.environ["COOKER_ACTOR"] = "director"

    def tearDown(self):
        if self._old_actor is None:
            os.environ.pop("COOKER_ACTOR", None)
        else:
            os.environ["COOKER_ACTOR"] = self._old_actor
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_still(self, seed=1, color=(200, 50, 40)):
        path = self.tmp / "shots" / "2.01" / "stills" / f"2.01_start_s{seed}.png"
        im = Image.new("RGB", (64, 64), color)
        ImageDraw.Draw(im).rectangle((8, 8, 30, 30), fill=(color[0] ^ 80, color[1] ^ 60, color[2] ^ 40))
        im.save(path)
        return path

    def _approve_through_c4(self):
        api.approve(self.p, "C1", "project", "ok")
        api.approve(self.p, "C2", "project", "ok")
        api.approve(self.p, "C3", "cast:lola", "ok")
        api.approve(self.p, "C4", "shot:2.01", "board ok")

    # 1. Fail-closed vision gate
    def test_vision_unconfigured_fails_closed(self):
        self._make_still(1)
        r = api.review(self.p, "2.01", present=True)
        self.assertFalse(r["may_present"])
        self.assertEqual(r["action"], "hold")
        self.assertEqual(r["show"], [])
        self.assertEqual(r["candidates"][0]["status"], "fail")
        self.assertTrue(any(f["id"] == "vision_unavailable" and f["blocks_present"] for f in r["findings"]))

    def test_vision_mid_batch_error_never_leaves_later_candidates_passing(self):
        self._make_still(1, (200, 40, 40))
        self._make_still(2, (40, 200, 40))
        api.reviewer_config(self.p, provider="ollama", model="gemma4:26b")

        calls = {"n": 0}

        def fake_urlopen(req, timeout=150):
            calls["n"] += 1
            if calls["n"] <= 2:
                msg = json.loads(req.data)["messages"][0]["content"]
                return FakeResp({"message": {"content": _ok_quality() if "general_defects" in msg else _ok_continuity()}})
            raise urllib.error.URLError("Connection refused")

        with mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_urlopen):
            r = api.review(self.p, "2.01", present=True)

        by_name = {Path(c["file"]).name: c for c in r["candidates"]}
        self.assertEqual(by_name["2.01_start_s1.png"]["status"], "pass")
        self.assertEqual(by_name["2.01_start_s2.png"]["status"], "fail")
        self.assertEqual(r["show"], ["shots/2.01/stills/2.01_start_s1.png"])

    def test_vision_unanswered_still_check_fails_closed(self):
        self._make_still(1)
        card = self.tmp / "shots" / "2.01" / "shot.yaml"
        card.write_text(CARD + "still_checks:\n  - ask: Is there one person?\n    expect: true\n", encoding="utf-8", newline="\n")
        api.reviewer_config(self.p, provider="ollama", model="gemma4:26b")

        def fake_urlopen(req, timeout=150):
            msg = json.loads(req.data)["messages"][0]["content"]
            if "Question:" in msg:
                raise TimeoutError("timed out")
            return FakeResp({"message": {"content": _ok_quality() if "general_defects" in msg else _ok_continuity()}})

        with mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_urlopen):
            r = api.review(self.p, "2.01", present=True)
        self.assertFalse(r["may_present"])
        self.assertTrue(any("unanswered" in i for i in r["candidates"][0]["issues"]))

    # 2. General defects, anatomy, photoreal always-on, and open director notes
    def test_defects_list_and_general_quality_audit_and_photoreal_block_frame(self):
        self._make_still(1, (200, 50, 40))
        api.reviewer_config(self.p, provider="ollama", model="gemma4:26b")

        # Case A: all booleans true, but `defects` contains a real defect -> FAIL!
        def fake_defect(req, timeout=150):
            msg = json.loads(req.data)["messages"][0]["content"]
            if "general_defects" in msg:
                return FakeResp({"message": {"content": _ok_quality(general_defects=["extra finger on right hand"])}})
            return FakeResp({"message": {"content": _ok_continuity(defects=["none"])}})  # trivial "none" ignored

        with mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_defect):
            r = api.review(self.p, "2.01", present=True)
        self.assertFalse(r["may_present"])
        self.assertTrue(any("extra finger" in i for i in r["candidates"][0]["issues"]))
        self.assertFalse(any("vision defect: none" in i.lower() for i in r["candidates"][0]["issues"]))

        # Case B: photoreal_ok=False blocks even when board_mad >> 24 and no "photoreal" taste theme!
        def fake_3d(req, timeout=150):
            msg = json.loads(req.data)["messages"][0]["content"]
            if "general_defects" in msg:
                return FakeResp({"message": {"content": _ok_quality()}})
            return FakeResp({"message": {"content": _ok_continuity(photoreal_ok=False, photoreal_note="plastic CG look")}})

        with mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_3d):
            r2 = api.review(self.p, "2.01", present=True)
        self.assertFalse(r2["may_present"])
        self.assertTrue(any("photoreal" in i for i in r2["candidates"][0]["issues"]))

        # Case C: open director objection injected into prompt and director_notes_ok=False blocks!
        decisions.append(self.p, "C5", "shot:2.01", "rejected", "Mannequin legs are broken", [], "director")
        seen_prompts = []

        def fake_dir_flag(req, timeout=150):
            msg = json.loads(req.data)["messages"][0]["content"]
            seen_prompts.append(msg)
            if "general_defects" in msg:
                return FakeResp({"message": {"content": _ok_quality()}})
            return FakeResp({"message": {"content": _ok_continuity(director_notes_ok=False, director_notes_note="legs still wrong")}})

        with mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_dir_flag):
            r3 = api.review(self.p, "2.01", present=True)
        self.assertFalse(r3["may_present"])
        self.assertTrue(any("Mannequin legs are broken" in p for p in seen_prompts))
        self.assertTrue(any("director flag" in i for i in r3["candidates"][0]["issues"]))

    # 3. Multi-provider vision backends (openai, anthropic, gemini)
    def test_vision_providers_openai_anthropic_gemini(self):
        img_b64 = vision.b64_image(Image.new("RGB", (16, 16), (10, 20, 30)))

        # OpenAI
        seen = {}
        def fake_openai(req, timeout=150):
            seen["url"] = req.full_url
            seen["auth"] = req.headers.get("Authorization")
            return FakeResp({"choices": [{"message": {"content": '{"ok": true}'}}]})

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            cfg = vision.resolve_config(self.p, provider="openai", model="gpt-4o")
            out = vision.chat_json(cfg, "check", [img_b64], urlopen=fake_openai)
        self.assertEqual(out, {"ok": True})
        self.assertTrue(seen["url"].endswith("/v1/chat/completions"))
        self.assertEqual(seen["auth"], "Bearer sk-test")

        # Anthropic (including ```json fence stripping)
        def fake_anthropic(req, timeout=150):
            seen["url"] = req.full_url
            seen["key"] = req.headers.get("X-api-key")
            return FakeResp({"content": [{"type": "text", "text": "```json\n{\"ok\": true}\n```"}]})

        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "ant-test"}):
            cfg = vision.resolve_config(self.p, provider="anthropic", model="claude-sonnet-4-5")
            out = vision.chat_json(cfg, "check", [img_b64], urlopen=fake_anthropic)
        self.assertEqual(out, {"ok": True})
        self.assertTrue(seen["url"].endswith("/v1/messages"))
        self.assertEqual(seen["key"], "ant-test")

        # Gemini
        def fake_gemini(req, timeout=150):
            seen["url"] = req.full_url
            seen["key"] = req.headers.get("X-goog-api-key")
            return FakeResp({"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]})

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gem-test"}):
            cfg = vision.resolve_config(self.p, provider="gemini", model="gemini-2.5-pro")
            out = vision.chat_json(cfg, "check", [img_b64], urlopen=fake_gemini)
        self.assertEqual(out, {"ok": True})
        self.assertIn("models/gemini-2.5-pro:generateContent", seen["url"])
        self.assertEqual(seen["key"], "gem-test")

        # Missing API key fails loud (causing review to fail closed)
        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = vision.resolve_config(self.p, provider="openai", model="gpt-4o")
            with self.assertRaisesRegex(RuntimeError, "OPENAI_API_KEY"):
                vision.chat_json(cfg, "check", [img_b64], urlopen=fake_openai)

    # 4. C7 takes review & quarantine
    def test_c7_takes_reviewed_via_strip_frames_and_quarantined(self):
        self._approve_through_c4()
        s1 = self._make_still(1)
        api.approve(self.p, "C5", "shot:2.01", "s1 ok", [self.p.rel(s1)])
        api.reviewer_config(self.p, provider="ollama", model="gemma4:26b")

        tdir = self.tmp / "shots" / "2.01" / "takes"
        fdir = tdir / "_frames"
        fdir.mkdir(parents=True, exist_ok=True)
        for seed in (1, 2):
            (tdir / f"2.01_s{seed}.mp4").write_bytes(b"fake-mp4")
            for pct in (0, 25, 50, 75, 100):
                im = Image.new("RGB", (64, 36), (120 + seed * 30, 80, 60))
                ImageDraw.Draw(im).rectangle((4, 4, 24, 24), fill=(30, 180, 90))
                im.save(fdir / f"2.01_s{seed}_{pct:03d}.png")

        # s1 fails continuity/defects, s2 passes
        calls = {"n": 0}
        def fake_take_vision(req, timeout=150):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeResp({"message": {"content": _ok_take(continuity_ok=False, defects=["mannequin legs morphed at 75%"])}})
            return FakeResp({"message": {"content": _ok_take()}})

        with mock.patch.object(review.urllib.request, "urlopen", side_effect=fake_take_vision):
            r = api.review(self.p, "2.01", present=True, quarantine=True)

        self.assertEqual(r["stage"], "C7")
        self.assertTrue(r["may_present"])
        self.assertEqual(r["show"], ["shots/2.01/takes/2.01_s2.mp4"])
        self.assertTrue((tdir / "_failed_gate" / "2.01_s1.mp4").is_file())
        self.assertTrue((tdir / "2.01_s2.mp4").is_file())

    # 5. C4 board-hash verification + non-destructive board overwrite guard & archive
    def test_c4_hash_drift_invalidates_c4_and_blocking_archives_and_guards(self):
        self._approve_through_c4()
        u = next(x for x in shots.load(self.p) if x.id == "2.01")
        # Auto-attached blocking preview hash on C4 approval
        c4 = gates.unit_states(self.p, u)[0]
        self.assertEqual(c4.status, "approved")
        self.assertIn("shots/2.01/blocking/2.01_start_preview.png", c4.record["files"])

        # Refuses overwriting approved board without force=True
        with self.assertRaisesRegex(gates.GateError, "already approved"):
            blocking.render(self.p, [u], passes=("grey", "preview"), force=False)

        # Auxiliary passes (id) are still allowed without force
        fake_proc = mock.MagicMock(returncode=0, stdout=f"COOKER RENDERED {u.folder / 'blocking' / '2.01_frame_id.png'}\n", stderr="")
        with mock.patch.object(blocking.subprocess, "run", return_value=fake_proc):
            blocking.render(self.p, [u], passes=("id",), force=False)

        # Overwriting the board preview flips C4 to 'changed' and blocks stills!
        preview = u.folder / "blocking" / "2.01_start_preview.png"
        Image.new("RGB", (64, 64), (250, 250, 250)).save(preview)
        c4_after = gates.unit_states(self.p, u)[0]
        self.assertEqual(c4_after.status, "changed")
        with self.assertRaisesRegex(gates.GateError, "changed"):
            gates.require(self.p, u, "C4")

        # Re-approve and test archive under blocking/_history/ with force=True
        api.approve(self.p, "C4", "shot:2.01", "new board ok")
        fake_prev = mock.MagicMock(returncode=0, stdout=f"COOKER RENDERED {u.folder / 'blocking' / '2.01_frame_preview.png'}\n", stderr="")
        # Add states: {start: {}} so _target_files matches 2.01_start_preview.png
        (u.folder / "shot.yaml").write_text(CARD + "blocking:\n  states:\n    start: {}\n", encoding="utf-8", newline="\n")
        u2 = next(x for x in shots.load(self.p) if x.id == "2.01")
        fake_start = mock.MagicMock(returncode=0, stdout=f"COOKER RENDERED {preview}\n", stderr="")
        with mock.patch.object(blocking.subprocess, "run", return_value=fake_start):
            blocking.render(self.p, [u2], passes=("preview",), force=True)
        hist = list((u.folder / "blocking" / "_history").glob("*2.01_start_preview.png"))
        self.assertEqual(len(hist), 1)

    # 6. Provenance tamper detection & director resume handoff
    def test_provenance_detects_out_of_pipeline_patch_and_director_resume_clears(self):
        u = next(x for x in shots.load(self.p) if x.id == "2.01")
        s1 = self._make_still(1, (200, 50, 40))
        guards.record_provenance(self.p, [s1], source="cooker", kind="stills", unit_id="2.01")

        # Tamper with s1 outside Cooker (simulates PIL paste-patch!)
        Image.new("RGB", (64, 64), (40, 200, 50)).save(s1)
        r = api.review(self.p, "2.01", present=True, vision=False)
        self.assertFalse(r["may_present"])
        self.assertTrue(any("modified outside Cooker" in i for i in r["candidates"][0]["issues"]))

        # Director explicitly resumes after manual editing -> updates provenance to manual_handoff
        api.resume(self.p, "2.01", by="director")
        r2 = api.review(self.p, "2.01", present=True, vision=False)
        self.assertTrue(r2["may_present"])

        # Untracked file dropped in later outside Cooker is caught!
        time.sleep(1.1)
        self._make_still(2, (50, 50, 220))
        r3 = api.review(self.p, "2.01", present=True, vision=False)
        by_name = {Path(c["file"]).name: c for c in r3["candidates"]}
        self.assertEqual(by_name["2.01_start_s2.png"]["status"], "fail")
        self.assertTrue(any("untracked candidate" in i for i in by_name["2.01_start_s2.png"]["issues"]))

    # 7. Consecutive holds stop rule (HOLD_STREAK_LIMIT)
    def test_two_consecutive_holds_block_until_director_speaks(self):
        u = next(x for x in shots.load(self.p) if x.id == "2.01")
        for _ in range(guards.HOLD_STREAK_LIMIT):
            guards.record_run(self.p, [u], "stills", held=True)
        card = u.folder / "shot.yaml"
        card.write_text(card.read_text(encoding="utf-8") + "# tweaked again\n", encoding="utf-8", newline="\n")
        u = next(x for x in shots.load(self.p) if x.id == "2.01")
        with self.assertRaisesRegex(gates.GateError, f"{guards.HOLD_STREAK_LIMIT} consecutive HELD"):
            guards.rounds(self.p, [u], "stills", [9])
        # Direct director note unlocks it, and a subsequent single hold resets streak to 1 (not 3)
        time.sleep(1.1)
        api.approve(self.p, "C5", "shot:2.01", "director diagnosis: add prop ref", verdict="note", by="director")
        guards.rounds(self.p, [u], "stills", [9])
        guards.record_run(self.p, [u], "stills", held=True)
        card.write_text(card.read_text(encoding="utf-8") + "# tweaked after reset\n", encoding="utf-8", newline="\n")
        u = next(x for x in shots.load(self.p) if x.id == "2.01")
        guards.rounds(self.p, [u], "stills", [10])

    # 8. Pre-flight check detects reference-leakage & style conflicts & open director notes
    def test_preflight_warns_reference_leakage_and_surfaces_open_notes(self):
        decisions.append(self.p, "C5", "shot:2.01", "rejected", "Mannequin turned into Lola", [], "director")
        pf = api.preflight(self.p, "2.01")
        self.assertTrue(pf["ok"])
        self.assertTrue(any("Reference-leakage risk" in w for w in pf["warnings"]))
        self.assertTrue(any("Mannequin turned into Lola" in n["note"] for n in pf["open_director_notes"]))
        pics = pf["units"][0]["stills"][0]["pictures"]
        self.assertEqual([p["slot"] for p in pics], ["Picture 1", "Picture 2"])

    # 9. Re-approving C4 makes C5 stale; review.run must review C5 stills, not C7 takes
    def test_stale_c5_after_c4_reapproval_reviews_stills_stage(self):
        s1 = self._make_still(1, (200, 50, 40))
        api.approve(self.p, "C5", "shot:2.01", "old still ok", [self.p.rel(s1)])
        # Re-approve C4 after C5 -> C5 becomes stale!
        time.sleep(1.1)
        api.approve(self.p, "C4", "shot:2.01", "updated board")
        r = api.review(self.p, "2.01", present=True, vision=False)
        self.assertEqual(r["stage"], "C5")
        self.assertEqual(r["candidates"][0]["kind"], "still")

    # 10. Auto vision routing: steering vision agent -> API -> local Ollama -> fail closed
    def test_auto_vision_fallback_chain_agent_api_local(self):
        api.reviewer_config(
            self.p,
            provider="auto",
            agent_vision=True,
            agent_model="gemini-4-neon",
            api={"provider": "openai", "model": "gpt-4o", "api_key_env": "TEST_AUTO_OPENAI_KEY"},
            local={"model": "gemma4:26b"},
            by="agent:cursor",
        )
        with mock.patch.dict(os.environ, {"TEST_AUTO_OPENAI_KEY": "sk-live"}, clear=False):
            # 1) Vision-capable steering agent gets agent vision handoff
            c_agent = vision.resolve_config(self.p, caller="agent:cursor")
            self.assertEqual(c_agent["provider"], "agent")
            self.assertEqual(c_agent["model"], "gemini-4-neon")
            # 2) Director (not an agent) falls back to API vision model when key is present
            c_dir = vision.resolve_config(self.p, caller="director")
            self.assertEqual(c_dir["provider"], "openai")
            self.assertEqual(c_dir["model"], "gpt-4o")
            # 3) Text-only agent (agent_vision=False) also falls back to API vision model
            c_novis = vision.resolve_config(self.p, caller="agent:text", agent_vision=False)
            self.assertEqual(c_novis["provider"], "openai")

        # 4) Without API key, director falls back to local Ollama
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_AUTO_OPENAI_KEY", None)
            c_local = vision.resolve_config(self.p, caller="director")
            self.assertEqual(c_local["provider"], "ollama")
            self.assertEqual(c_local["model"], "gemma4:26b")

        # 5) Without agent vision, API key, or local Ollama -> None (fails closed)
        api.reviewer_config(
            self.p,
            provider="auto",
            agent_vision=False,
            api={"provider": "openai", "model": "gpt-4o", "api_key_env": "TEST_MISSING_KEY"},
            local={"model": ""},
            reset=True,
            by="director",
        )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_MISSING_KEY", None)
            self.assertIsNone(vision.resolve_config(self.p, caller="director"))

    # 11. Steering-agent vision handoff: inspect_required -> anti-rubber-stamp -> fail/pass -> SHA-256 invalidation
    def test_steering_agent_vision_handoff_and_verdict_validation(self):
        s1 = self._make_still(1, (200, 50, 40))
        s2 = self._make_still(2, (50, 190, 60))
        api.reviewer_config(self.p, provider="auto", agent_vision=True, agent_model="gemini-4-neon", by="agent:cursor")

        # Present gate fails closed with action=inspect_required and lists image paths
        r0 = api.review(self.p, "2.01", present=True, caller="agent:cursor")
        self.assertFalse(r0["may_present"])
        self.assertEqual(r0["action"], "inspect_required")
        self.assertEqual(len(r0["agent_review_requests"]), 2)
        roles = [im["role"] for im in r0["agent_review_requests"][0]["images"]]
        self.assertIn("board", roles)
        self.assertIn("candidate", roles)

        # Self-review by steering driver (agent:cursor / agent:mcp) MUST be rejected for fit_to_show=True
        with self.assertRaisesRegex(ValueError, "Self-review forbidden"):
            api.review_verdict(self.p, "2.01", {
                "file": self.p.rel(s1),
                "orientation_note": "Subject has back to camera as blocked on the board.",
                "orientation_ok": True,
                "character_likeness_note": "Petite head, tapered curls, slender neck match locked back ref.",
                "character_likeness_ok": True,
                "costume_match_note": "Loose cream cotton-gauze shirt matches locked back reference.",
                "costume_match_ok": True,
                "costume_props_note": "Clean room and Outfitter Arch match shot rules.",
                "costume_props_ok": True,
                "photoreal_note": "Reads as a warm evening 35mm film still.",
                "photoreal_ok": True,
                "anatomy_note": "Single standing figure with proportional posture.",
                "anatomy_ok": True,
                "face_subject_note": "Back of head only, short coily hair, natural weave.",
                "face_subject_ok": True,
                "artifacts_note": "Clean walls and frame with no artefacts.",
                "objects_artifacts_ok": True,
                "defects": [],
                "fit_to_show": True,
            }, by="agent:cursor")

        # Rubber-stamped empty notes from an independent Critic are also rejected
        with self.assertRaisesRegex(ValueError, "literal observation"):
            api.review_verdict(self.p, "2.01", {
                "file": self.p.rel(s1),
                "orientation_note": "ok",
                "orientation_ok": True,
                "character_likeness_note": "ok",
                "character_likeness_ok": True,
                "costume_match_note": "ok",
                "costume_match_ok": True,
                "costume_props_note": "ok",
                "costume_props_ok": True,
                "photoreal_ok": True,
                "anatomy_note": "ok",
                "anatomy_ok": True,
                "face_subject_ok": True,
                "artifacts_note": "ok",
                "objects_artifacts_ok": True,
                "defects": [],
                "fit_to_show": True,
            }, by="agent:critic:test")

        # Submit real verdicts: s1 fails (defect), s2 passes -> s1 quarantined, sheet built from s2!
        r1 = api.review_verdict(self.p, "2.01", [
            {
                "file": self.p.rel(s1),
                "orientation_note": "Subject has back to camera as blocked on the board.",
                "orientation_ok": True,
                "character_likeness_note": "Foreground woman matches ref, but mannequin also looks like Lola.",
                "character_likeness_ok": False,
                "costume_match_note": "Cream shirt sleeves match the back reference plate.",
                "costume_match_ok": True,
                "costume_props_note": "Mannequin inside the arch turned into a second person.",
                "costume_props_ok": False,
                "photoreal_note": "Reads as a warm evening 35mm film still.",
                "photoreal_ok": True,
                "anatomy_note": "Two people present instead of one woman plus mannequin.",
                "anatomy_ok": False,
                "face_subject_note": "Back of head realistic, mannequin mutated into human.",
                "face_subject_ok": False,
                "artifacts_note": "Reference leakage copied Lola onto the mannequin.",
                "objects_artifacts_ok": False,
                "defects": ["mannequin turned into second woman"],
                "fit_to_show": False,
            },
            {
                "file": self.p.rel(s2),
                "orientation_note": "Lola is strictly back to camera facing the Outfitter.",
                "orientation_ok": True,
                "character_likeness_note": "Petite head, tapered curls, slender neck match locked back ref.",
                "character_likeness_ok": True,
                "costume_match_note": "Loose cream cotton-gauze shirt with rolled mid-forearm sleeves matches ref.",
                "costume_match_ok": True,
                "costume_props_note": "Bronze arch and bare smooth cream plastic mannequin match canon.",
                "costume_props_ok": True,
                "photoreal_note": "Natural 35mm film grain, realistic wood and skin texture.",
                "photoreal_ok": True,
                "anatomy_note": "One woman in foreground with natural posture and hands.",
                "anatomy_ok": True,
                "face_subject_note": "Natural coily curls and realistic woven fabric texture.",
                "face_subject_ok": True,
                "artifacts_note": "Clean room architecture, no floating parts or seam defects.",
                "objects_artifacts_ok": True,
                "defects": [],
                "fit_to_show": True,
            },
        ], by="agent:critic:test", model="gemini-4-neon")
        self.assertTrue(r1["may_present"])
        self.assertEqual(r1["action"], "present")
        self.assertEqual(r1["show"], [self.p.rel(s2)])
        self.assertFalse(s1.is_file())
        self.assertTrue((s1.parent / "_failed_gate" / s1.name).is_file())
        self.assertTrue(r1.get("sheet") and (self.p.root / r1["sheet"]).is_file())

        # Modifying s2 invalidates the SHA-256-bound agent verdict -> inspect_required again!
        Image.new("RGB", (64, 64), (70, 170, 90)).save(s2)
        r2 = api.review(self.p, "2.01", present=True, caller="agent:cursor")
        self.assertFalse(r2["may_present"])
        self.assertEqual(r2["action"], "inspect_required")

    # 12. Pass 2 scene context & cast_ref: false preflight behavior
    def test_pass2_includes_scene_context_and_cast_ref_false(self):
        s1 = self._make_still(1, (200, 50, 40))
        api.reviewer_config(self.p, provider="ollama", model="gemma4:26b", by="director")
        prompts_seen = []

        def fake_chat(cfg, prompt, images, **kw):
            prompts_seen.append(prompt)
            if len(prompts_seen) == 1:
                return json.loads(_ok_continuity())
            return json.loads(_ok_quality())

        with mock.patch.object(vision, "chat_json", side_effect=fake_chat):
            r = api.review(self.p, "2.01", present=True)
        self.assertTrue(r["may_present"])
        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("Intended scene context", prompts_seen[1])
        self.assertIn("mannequin", prompts_seen[1].lower())

        # cast_ref: false removes Picture 2 and flags dangling 'Picture 2' text if still present
        u_card = self.p.root / "shots" / "2.01" / "shot.yaml"
        u_card.write_text(CARD.replace("face_visible: false", "face_visible: false\ncast_ref: false") + "  # Picture 2\n", encoding="utf-8", newline="\n")
        pf = api.preflight(self.p, "2.01")
        pics = pf["units"][0]["stills"][0]["pictures"]
        self.assertEqual([x["slot"] for x in pics], ["Picture 1"])
        self.assertFalse(any("Reference-leakage risk" in w for w in pf["warnings"]))

    # 13. CLI --verdict @file loading + no stale fix_hint on inspect_required/present
    def test_cli_load_verdict_file_and_clean_fix_hint(self):
        from media_cooker import cli
        vf = self.tmp / "verdict.json"
        vf.write_text(json.dumps({"candidates": [{"file": "shots/2.01/stills/2.01_start_s1.png"}]}), encoding="utf-8", newline="\n")
        loaded = cli._load_verdict_arg(f"@{vf}")
        self.assertEqual(loaded["candidates"][0]["file"], "shots/2.01/stills/2.01_start_s1.png")

        s1 = self._make_still(1, (200, 60, 50))
        api.reviewer_config(self.p, provider="auto", agent_vision=True, agent_model="gemini-4-neon", by="director")
        r0 = api.review(self.p, "2.01", present=True, caller="agent:cursor")
        self.assertEqual(r0["action"], "inspect_required")
        self.assertIsNone(r0.get("fix_hint"))

        payload = {
            "candidates": [{
                "file": "shots/2.01/stills/2.01_start_s1.png",
                "orientation_note": "Subject back is squarely to the camera looking at arch.",
                "orientation_ok": True,
                "character_likeness_note": "Petite profile, tapered curls, slender neck match locked back ref.",
                "character_likeness_ok": True,
                "costume_match_note": "Loose cream cotton-gauze shirt with rolled cuffs matches back ref.",
                "costume_match_ok": True,
                "costume_props_note": "Bare plastic mannequin inside single bronze arch with one ring.",
                "costume_props_ok": True,
                "photoreal_note": "Crisp 35mm live-action film grain and lighting.",
                "photoreal_ok": True,
                "anatomy_note": "Natural arms, hands, posture, single foreground person.",
                "anatomy_ok": True,
                "face_subject_note": "Back-of-head curls natural; mannequin featureless.",
                "face_subject_ok": True,
                "artifacts_note": "No seams, blobs, or extra limbs anywhere in frame.",
                "objects_artifacts_ok": True,
                "defects": [],
                "fit_to_show": True,
            }]
        }
        r1 = api.review_verdict(self.p, "2.01", payload, by="agent:critic:test", model="gemini-4-neon")
        self.assertEqual(r1["action"], "present")
        self.assertIsNone(r1.get("fix_hint"))
        self.assertTrue(s1.is_file())

    # 14. Subject MAD proxy guard + 1:1 subject_compare strip + split likeness/costume fail-closed
    def test_subject_mad_and_likeness_costume_gates(self):
        # Configure subject box on shot card (left half of 64x64 frame)
        u_card = self.p.root / "shots" / "2.01" / "shot.yaml"
        u_card.write_text(
            CARD + "\nstill_subject_pass:\n  start:\n    box: [0.0, 0.0, 0.5, 1.0]\n    crop: [0.0, 0.0, 0.65, 1.0]\n    cast_ref: back\n", encoding="utf-8", newline="\n"
        )
        board = Image.open(self.p.root / "shots" / "2.01" / "blocking" / "2.01_start_preview.png").convert("RGB")
        # s1: background changed strongly (passes global board MAD) but subject box left identical to board -> MUST FAIL subject_mad!
        s1 = self.p.root / "shots" / "2.01" / "stills" / "2.01_start_s1.png"
        im1 = board.copy()
        ImageDraw.Draw(im1).rectangle((34, 0, 63, 63), fill=(220, 40, 40))
        im1.save(s1)
        api.reviewer_config(self.p, provider="auto", agent_vision=True, agent_model="gemini-4-neon", by="director")
        r_proxy = review.run(self.p, "2.01", present=True, caller="agent:cursor", only_files=[s1])
        self.assertFalse(r_proxy["may_present"])
        self.assertEqual(r_proxy["action"], "hold")
        self.assertTrue(any("subject_mad" in i for i in r_proxy["candidates"][0]["issues"]))

        # s2: both background and subject genuinely repainted -> triggers inspect_required with subject_compare strip!
        s2 = self._make_still(2, (200, 60, 50))
        r_req = review.run(self.p, "2.01", present=True, caller="agent:cursor", only_files=[s2])
        self.assertEqual(r_req["action"], "inspect_required")
        req = r_req["agent_review_requests"][0]
        roles = [im["role"] for im in req["images"]]
        self.assertIn("subject_compare", roles)
        strip_info = next(im for im in req["images"] if im["role"] == "subject_compare")
        self.assertTrue(Path(strip_info["abs_path"]).is_file())
        self.assertIn("character_likeness_ok", req["required_schema"])
        self.assertIn("costume_match_ok", req["required_schema"])

        # Rejecting costume_match_ok=False blocks presentation even when everything else is True
        r_bad_costume = api.review_verdict(self.p, "2.01", [{
            "file": self.p.rel(s2),
            "orientation_note": "Back to camera facing the Outfitter arch cleanly.",
            "orientation_ok": True,
            "character_likeness_note": "Petite head and tapered curls match locked back ref.",
            "character_likeness_ok": True,
            "costume_match_note": "Shirt kept short proxy sleeves above elbows instead of rolled mid-forearm sleeves.",
            "costume_match_ok": False,
            "costume_props_note": "Mannequin and bronze arch match canon with single ring.",
            "costume_props_ok": True,
            "photoreal_note": "Warm 35mm film grain and realistic wood textures.",
            "photoreal_ok": True,
            "anatomy_note": "One woman in foreground with natural arms and hands.",
            "anatomy_ok": True,
            "face_subject_note": "Natural hair and skin tone.",
            "face_subject_ok": True,
            "artifacts_note": "No seams, extra limbs, or melted props observed.",
            "objects_artifacts_ok": True,
            "defects": [],
            "fit_to_show": True,
        }], by="agent:critic:test", model="gemini-4-neon")
        self.assertFalse(r_bad_costume["may_present"])
        self.assertEqual(r_bad_costume["action"], "hold")
        self.assertTrue(any("vision costume" in i for i in r_bad_costume["candidates"][0]["issues"]))

    # 15. Two-stage still.subject_detail mask isolation & preflight validation
    def test_still_subject_detail_mask_isolation_and_preflight(self):
        from media_cooker.adapters import still as still_ad
        u_card = self.p.root / "shots" / "2.01" / "shot.yaml"
        u_card.write_text(
            CARD + "\ncast_ref: false\nstill_subject_pass:\n  start:\n"
                   "    box: [0.10, 0.15, 0.45, 0.95]\n"
                   "    crop: [0.05, 0.10, 0.55, 1.0]\n"
                   "    cast_ref: back\n"
                   "    feather: 8\n", encoding="utf-8", newline="\n"
        )
        pf = api.preflight(self.p, "2.01")
        self.assertTrue(pf["ok"], pf)
        self.assertIsNotNone(pf["units"][0]["stills"][0].get("subject_pass"))
        self.assertEqual(pf["units"][0]["stills"][0]["subject_pass"]["cast_ref"], "casting/lola_back.png")

        # Run subject_detail with a fake ComfyUI client that paints solid bright green everywhere in the crop
        still_path = self.p.root / "shots" / "2.01" / "stills" / "2.01_start_s5.png"
        Image.new("RGB", (160, 120), (30, 40, 180)).save(still_path)
        u = shots.load(self.p)[0]

        class FakeComfy:
            def __init__(self):
                self.staged = []
                self.graphs = []
            def stage(self, path, name):
                self.staged.append((Path(path), name))
                return name
            def free(self, unload=False):
                pass
            def run(self, g):
                self.graphs.append(g)
                return {"ok": True}
            def fetch(self, res, dst, node="16"):
                im = Image.new("RGB", (128, 128), (40, 220, 60))
                ImageDraw.Draw(im).rectangle((0, 0, 32, 32), fill=(15, 175, 35))
                im.save(dst)
                return dst

        comfy = FakeComfy()
        still_ad.subject_detail(self.p, comfy, still_path, u, "start", [("lola.safetensors", 0.55)], 5, "cooker/2.01_start_s5")
        self.assertEqual(len(comfy.graphs), 1)
        self.assertIn("34", comfy.graphs[0])  # SetLatentNoiseMask wired
        out = Image.open(still_path).convert("RGB")
        # Pixel deep inside subject box MUST be repainted green
        self.assertGreater(out.getpixel((44, 65))[1], 180)
        # Pixel outside crop (where mannequin lives, right half) MUST be bit-for-bit untouched blue!
        self.assertEqual(out.getpixel((130, 65)), (30, 40, 180))

    # 16. Stage-1 clean plate route: Stage 1 omits cast LoRA/triggers, Stage 2 paints cast ref into matte
    def test_stage1_clean_plate_route_and_validation(self):
        from media_cooker.adapters import still as still_ad
        u_card = self.p.root / "shots" / "2.01" / "shot.yaml"
        plate = self.p.root / "shots" / "2.01" / "blocking" / "2.01_start_plate_cycles.png"
        matte = self.p.root / "shots" / "2.01" / "blocking" / "2.01_start_matte.png"
        m = Image.new("L", (64, 64), 0)
        ImageDraw.Draw(m).rectangle((12, 10, 36, 63), fill=255)
        m.save(matte)

        card_plate = (
            CARD + "\ncast_ref: false\nstill_subject_pass:\n  start:\n"
                   "    stage1: plate\n"
                   "    stage1_plate: shots/2.01/blocking/2.01_start_plate_cycles.png\n"
                   "    mask_mode: matte\n"
                   "    dilate: 7\n"
                   "    feather: 4\n"
                   "    blank_proxy: grey\n"
                   "    erode_blank: 5\n"
                   "    cast_ref: back\n"
        )
        u_card.write_text(card_plate, encoding="utf-8", newline="\n")
        # Missing plate must fail preflight fast
        pf_miss = api.preflight(self.p, "2.01")
        self.assertFalse(pf_miss["ok"])
        self.assertTrue(any("plate" in e.lower() for e in pf_miss["errors"]))

        # Create clean plate and verify preflight + generate
        Image.new("RGB", (64, 64), (110, 95, 80)).save(plate)
        pf_ok = api.preflight(self.p, "2.01")
        self.assertTrue(pf_ok["ok"], pf_ok)
        self.assertEqual(pf_ok["units"][0]["stills"][0]["pictures"][0]["role"], "stage1_plate")
        self.assertNotIn("l0la", pf_ok["units"][0]["stills"][0]["prompt"])

        class FakeComfy2:
            def __init__(self):
                self.graphs = []
                self.staged = []
            def stage(self, path, name):
                self.staged.append((Path(path), name))
                return name
            def free(self):
                pass
            def run(self, g):
                self.graphs.append(g)
                return {"idx": len(self.graphs)}
            def fetch(self, res, dst, node="16"):
                if res["idx"] == 1:
                    im = Image.new("RGB", (64, 64), (120, 100, 85))
                    ImageDraw.Draw(im).rectangle((0, 0, 32, 32), fill=(180, 140, 100))
                    ImageDraw.Draw(im).rectangle((32, 32, 63, 63), fill=(60, 75, 110))
                else:
                    im = Image.new("RGB", (64, 64), (30, 210, 70))
                    ImageDraw.Draw(im).rectangle((0, 0, 20, 20), fill=(10, 160, 40))
                im.save(dst)
                return dst

        u = shots.load(self.p)[0]
        comfy = FakeComfy2()
        made, prompt = still_ad.generate(self.p, comfy, u, "start", [7], u.folder / "stills")
        self.assertEqual(len(made), 1)
        self.assertEqual(len(comfy.graphs), 2)
        # Stage 1 graph MUST NOT load cast LoRA ("70") or cast trigger ("l0la")
        self.assertNotIn("70", comfy.graphs[0])
        self.assertNotIn("l0la", comfy.graphs[0]["9"]["inputs"]["prompt"])
        # Stage 2 graph MUST wire SetLatentNoiseMask ("34") and cast prompt
        self.assertIn("34", comfy.graphs[1])
        self.assertIn("l0la", comfy.graphs[1]["9"]["inputs"]["prompt"])
        out = Image.open(made[0]).convert("RGB")
        # Inside matte center repainted green; far right background stays Stage 1 room color
        self.assertGreater(out.getpixel((24, 36))[1], 170)
        self.assertEqual(out.getpixel((58, 58)), (60, 75, 110))

    # 17. Stage-2 black/NaN void retry guard + matte box clipping
    def test_subject_detail_void_retry_and_matte_clip(self):
        from media_cooker.adapters import still as still_ad
        u_card = self.p.root / "shots" / "2.01" / "shot.yaml"
        matte = self.p.root / "shots" / "2.01" / "blocking" / "2.01_start_matte.png"
        m = Image.new("L", (160, 120), 0)
        # Wide proxy matte reaching x=120, clipped at x<=80 (0.50) via box
        ImageDraw.Draw(m).rectangle((20, 10, 120, 119), fill=255)
        m.save(matte)
        u_card.write_text(
            CARD + "\ncast_ref: false\nstill_subject_pass:\n  start:\n"
                   "    mask_mode: matte\n"
                   "    box: [0.10, 0.08, 0.50, 1.0]\n"
                   "    crop: [0.0, 0.0, 0.80, 1.0]\n"
                   "    dilate: 3\n"
                   "    feather: 2\n"
                   "    cast_ref: back\n", encoding="utf-8", newline="\n"
        )
        still_path = self.p.root / "shots" / "2.01" / "stills" / "2.01_start_s9.png"
        Image.new("RGB", (160, 120), (30, 40, 180)).save(still_path)
        u = shots.load(self.p)[0]

        class FakeComfyNaN:
            def __init__(self):
                self.calls = 0
                self.seeds = []
                self.unloaded = 0
            def stage(self, path, name):
                return name
            def free(self, unload=False):
                if unload:
                    self.unloaded += 1
            def run(self, g):
                self.calls += 1
                self.seeds.append(g["14"]["inputs"]["seed"])
                return {"call": self.calls}
            def fetch(self, res, dst, node="16"):
                if res["call"] == 1:
                    # Simulate fp8 NaN pure-black output on first attempt
                    Image.new("RGB", (128, 128), (0, 0, 0)).save(dst)
                else:
                    im = Image.new("RGB", (128, 128), (40, 220, 60))
                    ImageDraw.Draw(im).rectangle((0, 0, 40, 40), fill=(10, 170, 30))
                    im.save(dst)
                return dst

        comfy = FakeComfyNaN()
        still_ad.subject_detail(self.p, comfy, still_path, u, "start", [("lola.safetensors", 0.55)], 9, "cooker/2.01_start_s9")
        self.assertEqual(comfy.calls, 2)
        self.assertEqual(comfy.unloaded, 1)
        self.assertNotEqual(comfy.seeds[0], comfy.seeds[1])
        out = Image.open(still_path).convert("RGB")
        # Inside clipped matte (x=50) repainted green; past clip box (x=105, where wide matte was!) stays untouched blue!
        self.assertGreater(out.getpixel((50, 60))[1], 170)
        self.assertEqual(out.getpixel((105, 60)), (30, 40, 180))



    def test_dense_take_inspection_grid_and_compact_hold_by_driver(self):
        from PIL import Image
        from media_cooker import review
        frames = []
        fdir = self.p.root / "shots" / "2.01" / "takes" / "_frames"
        fdir.mkdir(parents=True, exist_ok=True)
        for i in range(9):
            fp = fdir / f"2.01_s1_{i:03d}.png"
            Image.new("RGB", (640, 360), (20 + i * 20, 40, 60)).save(fp)
            frames.append(fp)
        grid = review._make_take_strip_image(frames)
        self.assertEqual(grid.width, 1932)
        self.assertGreater(grid.height, 1000)

        # Compact hold MUST remain allowed by steering driver (agent:mcp)
        s1 = self.p.root / "shots" / "2.01" / "stills" / "2.01_start_s1.png"
        Image.new("RGB", (64, 64), (100, 120, 140)).save(s1)
        res_hold = api.review_verdict(
            self.p, "2.01",
            [{"file": self.p.rel(s1), "hold": True, "defects": ["hallucinated rug on bare floor"]}],
            by="agent:mcp", model="gemini-4-neon",
        )
        self.assertFalse(res_hold["may_present"])


if __name__ == "__main__":
    unittest.main()
