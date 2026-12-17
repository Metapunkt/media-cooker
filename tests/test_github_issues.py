"""Regression tests for GitHub issues #9, #10, #11, #12, #13, #14."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from media_cooker import api, blocking, book, cut, decisions, handoff, jobs, project, review, shots, workspace
from media_cooker.adapters import i2v
from media_cooker.runtime import Runtime


class GitHubIssuesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_issues_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # Issue #14: malformed project.yaml raises ProjectError, not raw yaml.YAMLError
    def test_issue14_malformed_project_yaml_raises_project_error(self):
        (self.tmp / "project.yaml").write_text("name: [unterminated\n", encoding="utf-8")
        with self.assertRaises(project.ProjectError) as ctx:
            project.Project(self.tmp)
        self.assertIn("malformed project.yaml", str(ctx.exception))

        (self.tmp / "project.yaml").write_text("- just\n- a\n- list\n", encoding="utf-8")
        with self.assertRaises(project.ProjectError) as ctx2:
            project.Project(self.tmp)
        self.assertIn("YAML mapping", str(ctx2.exception))

    # Issue #14: default Blender hook fallback when blender.hook is omitted
    def test_issue14_default_blender_hook_fallback(self):
        project.create(self.tmp, kind="film", name="HookTest")
        p = project.Project(self.tmp)
        p.config["blender"] = {"binary": "blender"}
        shot_dir = self.tmp / "shots" / "1.01"
        shot_dir.mkdir(parents=True)
        (shot_dir / "shot.yaml").write_text(
            "shot: 1.01\ncamera: Cam1\nduration: 2.0\nstill:\n  start: wide room\n",
            encoding="utf-8",
        )
        u = shots.load(p)[0]
        m = blocking.manifest(p, [u], ["grey", "preview"])
        self.assertTrue(Path(m["hook"]).is_file())
        self.assertEqual(Path(m["hook"]).name, "default_hook.py")

    # Issue #14: cooker stop message reflects cancelled running Blender block job
    def test_issue14_stop_all_reports_cancelled_blender_job(self):
        project.create(self.tmp, kind="film", name="StopTest")
        p = project.Project(self.tmp)
        rt = Runtime(p)
        fake_job = {"id": "job-1", "kind": "block", "status": "running", "by": "agent:mcp"}
        with mock.patch.object(jobs, "all_jobs", return_value=[fake_job]), \
             mock.patch.object(jobs, "cancel", return_value={"id": "job-1"}), \
             mock.patch.object(jobs.stop, "everything", return_value=["ComfyUI: queue cleared", "Blender: no background renders"]):
            cancelled, lines = jobs.stop_all(rt, "director")
        self.assertEqual(cancelled, ["job-1"])
        self.assertTrue(any("stopped background render(s) via cancelled job(s) job-1" in ln for ln in lines))

    # Issue #12: edit/edit.blend consistency & cooker cut build/render
    def test_issue12_edit_blend_path_and_cut_command(self):
        project.create(self.tmp, kind="film", name="CutTest")
        p = project.Project(self.tmp)
        self.assertEqual(p.config.get("edit"), "edit/edit.blend")
        self.assertTrue((self.tmp / "edit").is_dir())
        shot_dir = self.tmp / "shots" / "1.01"
        (shot_dir / "edit").mkdir(parents=True)
        (shot_dir / "shot.yaml").write_text(
            "shot: 1.01\ncamera: Cam1\nduration: 2.0\nstill:\n  start: wide room\n",
            encoding="utf-8",
        )
        (shot_dir / "edit" / "1.01.mp4").write_bytes(b"fake-mp4")
        where = handoff.where(p, "1.01")
        self.assertEqual(where["edit_blend"]["path"], "edit/edit.blend")

        p.config["blender"] = {"binary": "blender"}
        captured_cmds = []

        def fake_run(cmd):
            captured_cmds.append(cmd)
            mp = Path(cmd[cmd.index("--manifest") + 1])
            m = json.loads(mp.read_text(encoding="utf-8"))
            Path(m["edit_blend"]).write_bytes(b"BLENDER")
            if m.get("render_out"):
                Path(m["render_out"]).write_bytes(b"MP4")
            return subprocess.CompletedProcess(cmd, 0, "COOKER EDIT_BLEND ok\nCOOKER CUT ok\n", "")

        with mock.patch.object(blocking, "_run_blender", side_effect=fake_run):
            res = api.cut(p, render=True, excerpt=30, by="director")
        self.assertEqual(res["edit_blend"], "edit/edit.blend")
        self.assertEqual(res["rendered"], "edit/edit_excerpt_30s.mp4")
        self.assertEqual(res["strips"], ["shots/1.01/edit/1.01.mp4"])
        self.assertTrue(captured_cmds)

    # Issue #11: Wan 2.2 GGUF take graph, custom workflow prompt patching, and book resolution/model
    def test_issue11_wan_i2v_graph_book_and_custom_prompt_patching(self):
        project.create(self.tmp, kind="film", name="WanTest")
        (self.tmp / "project.yaml").write_text(
            "name: WanTest\nkind: film\nfps: 24\nmodels:\n  i2v:\n    unet: wan2.2-ti2v-5b-Q4_K_M.gguf\n",
            encoding="utf-8",
        )
        p = project.Project(self.tmp)
        m = i2v.resolve_models(p)
        self.assertEqual(i2v.family(m), "wan")
        self.assertEqual(i2v.size_for(p, {}, m), (704, 384))
        g = i2v.graph("fk_1.01_start.png", "woman turns head", "blurry", 7, "cooker/1.01", 73, 24, models=m)
        self.assertEqual(g["1"]["class_type"], "UnetLoaderGGUF")
        self.assertEqual(g["10"]["class_type"], "WanImageToVideo")
        self.assertEqual(g["10"]["inputs"]["width"], 704)
        self.assertEqual(g["10"]["inputs"]["height"], 384)
        self.assertEqual(g["33"]["class_type"], "SaveVideo")

        # Custom workflow prompt patching
        shot_dir = self.tmp / "shots" / "1.01"
        (shot_dir / "stills").mkdir(parents=True)
        still_p = shot_dir / "stills" / "1.01_start_s1.png"
        Image.new("RGB", (64, 64), (100, 120, 140)).save(still_p)
        (shot_dir / "shot.yaml").write_text(
            "shot: 1.01\ncamera: Cam1\nduration: 3.0\nstill:\n  start: wide room\n"
            "take:\n  start: shots/1.01/stills/1.01_start_s1.png\n  prompt: original prompt\n",
            encoding="utf-8",
        )
        u = shots.load(p)[0]
        workspace.export_workflow(p, u, "take", enable=True, overwrite=True)
        loaded = workspace.load_custom_workflow(
            p, u, "take", seed=9, prefix="cooker/1.01", prompt="updated live prompt", negative="updated neg"
        )
        self.assertIsNotNone(loaded)
        cg, _ = loaded
        self.assertEqual(cg["5"]["inputs"]["text"], "updated live prompt")
        self.assertEqual(cg["6"]["inputs"]["text"], "updated neg")

        # Book shows Wan model & 704x384 instead of hardcoded 1280x704 LTX
        api.approve(p, "C1", "project", "ok", ["project.yaml"], by="director")
        api.approve(p, "C2", "project", "ok", ["project.yaml"], by="director")
        api.approve(p, "C4", "shot:1.01", "ok", ["shots/1.01/shot.yaml"], by="director")
        api.approve(p, "C5", "shot:1.01", "ok", [str(p.rel(still_p))], by="director")
        book_path = book.write(p, [u])
        md = book_path.read_text(encoding="utf-8")
        self.assertIn("704x384", md)
        self.assertIn("wan2.2-ti2v-5b-Q4_K_M.gguf", md)

    # Issue #13 & #9: washout detection, scene_context sanitization, and deterministic + vision stand-in checks
    def test_issue13_and_9_washout_sanitize_and_standin(self):
        # 13b: sanitize replacement meta-instructions without breaking intentional tailor's mannequin
        s_clean = review._sanitize_scene_text("Replace the grey mannequin with a real woman in a red coat.")
        self.assertNotIn("mannequin", s_clean.lower())
        self.assertIn("real woman in a red coat", s_clean.lower())
        s_prop = review._sanitize_scene_text("A vintage tailor's mannequin stands by the window.")
        self.assertIn("tailor's mannequin", s_prop.lower())

        # 13a: take frame washed out to near-white fails deterministically
        project.create(self.tmp, kind="film", name="RevTest")
        p = project.Project(self.tmp)
        shot_dir = self.tmp / "shots" / "1.01"
        (shot_dir / "takes" / "_frames").mkdir(parents=True)
        (shot_dir / "blocking").mkdir(parents=True)
        (shot_dir / "stills").mkdir(parents=True)
        (shot_dir / "shot.yaml").write_text(
            "shot: 1.01\ncamera: Cam1\nduration: 2.0\nstill:\n  start: Replace the grey mannequin with a woman.\n"
            "take:\n  start: shots/1.01/stills/1.01_start_s1.png\n  prompt: subtle breath\n",
            encoding="utf-8",
        )
        u = shots.load(p)[0]
        vid = shot_dir / "takes" / "1.01_s1.mp4"
        vid.write_bytes(b"fake-video")
        from media_cooker import guards
        guards.record_provenance(p, [vid], source="cooker", kind="takes", unit_id=u.id)
        for pct in (0, 25, 50, 75):
            im = Image.new("RGB", (64, 64), (70, 80, 90))
            im.putpixel((0, 0), (140, 150, 160))
            im.save(shot_dir / "takes" / "_frames" / f"1.01_s1_{pct:03d}.png")
        # 100% frame washes out to near-white (still has slight variance so blank_image alone wouldn't catch it)
        washed = Image.new("RGB", (64, 64), (252, 252, 252))
        for x in range(10):
            washed.putpixel((x, 0), (200, 200, 200))
        washed.save(shot_dir / "takes" / "_frames" / "1.01_s1_100.png")
        _, per = review._check_takes_present(p, u, only_files=[vid], require_vision=False)
        self.assertEqual(per[0]["status"], "fail")
        self.assertTrue(any("washed out to near-white" in iss for iss in per[0]["issues"]))

        # #9: deterministic grey clay stand-in survival check
        grey = Image.new("RGB", (64, 64), (40, 40, 40))
        for y in range(10, 50):
            for x in range(20, 44):
                v = 110 + ((x + y) % 40)
                grey.putpixel((x, y), (v, v, v))
        grey.save(shot_dir / "blocking" / "1.01_start_grey.png")
        preview = Image.new("RGB", (64, 64), (20, 30, 80))
        preview.save(shot_dir / "blocking" / "1.01_start_preview.png")
        matte = Image.new("L", (64, 64), 0)
        for y in range(10, 50):
            for x in range(20, 44):
                matte.putpixel((x, y), 255)
        matte.save(shot_dir / "blocking" / "1.01_start_matte.png")
        # Candidate has colorful background (passes board_mad) but leaves the grey clay stand-in intact!
        cand = Image.new("RGB", (64, 64), (200, 140, 60))
        for y in range(10, 50):
            for x in range(20, 44):
                v = 110 + ((x + y) % 40)
                cand.putpixel((x, y), (v, v, v))
        cand_path = shot_dir / "stills" / "1.01_start_s1.png"
        cand.save(cand_path)
        guards.record_provenance(p, [cand_path], source="cooker", kind="stills", unit_id=u.id)
        _, still_per = review._check_candidates_present(p, u, only_files=[cand_path], require_vision=False)
        self.assertEqual(still_per[0]["status"], "fail")
        self.assertTrue(any("stand-in" in iss.lower() for iss in still_per[0]["issues"]))



    # Findings #7, #9, #10, #11 + Vision model tier warning + Critic prescription
    def test_findings_critic_tier_preflight_and_silent_book(self):
        from media_cooker import preflight, vision

        # Vision tier warning flags small local VLMs, allows frontier API models
        self.assertIsNotNone(vision.model_tier_warning("ollama", "gemma4:e2b"))
        self.assertIsNotNone(vision.model_tier_warning("ollama", "gemma4:26b"))
        self.assertIsNone(vision.model_tier_warning("anthropic", "claude-sonnet-4"))
        self.assertIsNone(vision.model_tier_warning("gemini", "gemini-2.5-pro"))

        # Preflight warns on 1-seed take, empty negative, Wan drift wording, and sub-tier ollama reviewer
        project.create(self.tmp, kind="film", name="TierTest")
        (self.tmp / "project.yaml").write_text(
            "name: TierTest\nkind: film\nfps: 24\n"
            "models:\n  i2v:\n    unet: wan2.2-ti2v-5b-Q4_K_M.gguf\n"
            "cast:\n  mara:\n    ref: casting/mara.png\n"
            "ollama:\n  model: gemma4:e2b\n",
            encoding="utf-8",
        )
        p = project.Project(self.tmp)
        shot_dir = self.tmp / "shots" / "1.01"
        (shot_dir / "stills").mkdir(parents=True)
        (self.tmp / "casting").mkdir(exist_ok=True)
        Image.new("RGB", (64, 64), (100, 100, 100)).save(self.tmp / "casting" / "mara.png")
        still_p = shot_dir / "stills" / "1.01_start_s1.png"
        Image.new("RGB", (64, 64), (90, 110, 130)).save(still_p)
        (shot_dir / "shot.yaml").write_text(
            "shot: 1.01\ncamera: Cam1\nduration: 2.0\nroute: i2v\ncast: [mara]\n"
            "still:\n  start: wide room\n"
            "take:\n  start: shots/1.01/stills/1.01_start_s1.png\n  seeds: [1]\n  prompt: subtle breath\n",
            encoding="utf-8",
        )
        pf = preflight.check(p, "1.01")
        joined = "\n".join(pf["warnings"])
        self.assertIn("Wan i2v may drift", joined)
        self.assertIn("only 1 seed", joined)
        self.assertIn("take.negative is empty", joined)
        self.assertIn("below the recommended frontier multimodal tier", joined)

        # Silent film book does not claim "keeps the film's own dialogue"
        u = shots.load(p)[0]
        api.approve(p, "C1", "project", "ok", ["project.yaml"], by="director")
        api.approve(p, "C2", "project", "ok", ["project.yaml"], by="director")
        api.approve(p, "C3", "cast:mara", "ok", ["casting/mara.png"], by="director")
        api.approve(p, "C4", "shot:1.01", "ok", ["shots/1.01/shot.yaml"], by="director")
        api.approve(p, "C5", "shot:1.01", "ok", [str(p.rel(still_p))], by="director")
        md = book.write(p, [u]).read_text(encoding="utf-8")
        self.assertNotIn("keeps the film's own dialogue", md)
        self.assertIn("add score or room tone at the C8 cut", md)

        # Critic prescription is preserved on hold verdicts
        _, _, details = review._evaluate_agent_take_verdict(
            {
                "continuity_ok": False,
                "continuity_note": "envelope vanishes at 75%",
                "motion_camera_ok": True,
                "anatomy_quality_ok": True,
                "fit_to_show": False,
                "defects": ["envelope disappears"],
                "prescription": "Lock camera and add negative: disappearing props, glowing sill.",
            },
            by="agent:critic",
            model="claude-sonnet-4",
        )
        self.assertEqual(details["prescription"], "Lock camera and add negative: disappearing props, glowing sill.")


if __name__ == "__main__":
    unittest.main()
