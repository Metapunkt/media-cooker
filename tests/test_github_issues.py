"""Regression tests for GitHub issues #2, #4, #5, #6, #8."""
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import yaml

from media_cooker import blocking, cli, project, recipes, shots, workspace
from media_cooker.adapters import i2v, still, talk
from media_cooker.comfy import Comfy


def _make_film_project(root: Path, extra_cfg: dict | None = None) -> project.Project:
    cfg = {
        "name": "TestFilm",
        "kind": "film",
        "fps": 24,
        "working_size": [1024, 576],
        "comfy": {"url": "http://127.0.0.1:8188", "root": str(root / "comfy")},
        "cast": {
            "hero": {
                "trigger": "hero_tok",
                "references": {"default": "casting/hero.png", "back": "casting/hero_back.png"},
            }
        },
    }
    if extra_cfg:
        cfg.update(extra_cfg)
    (root / "comfy" / "input").mkdir(parents=True, exist_ok=True)
    (root / "casting").mkdir(parents=True, exist_ok=True)
    (root / "casting" / "hero.png").write_bytes(b"PNGDATA_HERO")
    (root / "casting" / "hero_back.png").write_bytes(b"PNGDATA_BACK")
    (root / "project.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8", newline="\n")
    (root / "decisions.log").touch()
    shot_dir = root / "shots" / "1.01"
    (shot_dir / "blocking").mkdir(parents=True, exist_ok=True)
    (shot_dir / "blocking" / "1.01_start_preview.png").write_bytes(b"PNGDATA_BOARD")
    (shot_dir / "shot.yaml").write_text(yaml.safe_dump({
        "shot": "1.01",
        "cast": ["hero"],
        "face_visible": False,
        "still": {"start": "A quiet room."},
    }), encoding="utf-8", newline="\n")
    return project.Project(root)


class GitHubIssuesRegressionTest(unittest.TestCase):
    def test_issue2_cooker_new_film_and_video_kind(self):
        with tempfile.TemporaryDirectory() as td:
            res_film = project.create(Path(td) / "f1", kind="film", name="My Film")
            self.assertEqual(res_film["kind"], "film")
            f1 = Path(td) / "f1"
            cfg = yaml.safe_load((f1 / "project.yaml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["kind"], "film")
            self.assertTrue((f1 / "shots").is_dir())
            self.assertTrue((f1 / "casting").is_dir())
            self.assertTrue((f1 / "metaprompts").is_dir())
            self.assertFalse((f1 / "songs").exists())

            res_video = project.create(Path(td) / "v1", kind="video", name="My Video")
            self.assertEqual(res_video["kind"], "film")
            cfg_v = yaml.safe_load((Path(td) / "v1" / "project.yaml").read_text(encoding="utf-8"))
            self.assertEqual(cfg_v["kind"], "film")

        # Verify CLI parser accepts --kind film and --kind video
        parser = cli.parser()
        a_film = parser.parse_args(["new", "/tmp/x", "--kind", "film"])
        a_vid = parser.parse_args(["new", "/tmp/y", "--kind", "video"])
        self.assertEqual(a_film.kind, "film")
        self.assertEqual(a_vid.kind, "video")

    def test_issue4_project_models_override_and_gguf_loaders(self):
        with tempfile.TemporaryDirectory() as td:
            p = _make_film_project(Path(td), {
                "models": {
                    "still": {
                        "unet": "qwen-image-edit-2511-Q4_K_M.gguf",
                        "clip": "qwen25-vl-7b-Q4_K_M.gguf",
                        "vae": "custom_vae.safetensors",
                    },
                    "i2v": {
                        "unet": "wan2.2-ti2v-5b-Q4_K_M.gguf",
                        "text": "gemma-Q4_K_M.gguf",
                    },
                    "talk": {
                        "base": "custom_wan_talk_Q4.gguf",
                    },
                }
            })
            g_still = still.graph(["board.png"], "prompt", 1, "cooker/1.01", project=p)
            self.assertEqual(g_still["1"]["class_type"], "UnetLoaderGGUF")
            self.assertEqual(g_still["1"]["inputs"]["unet_name"], "qwen-image-edit-2511-Q4_K_M.gguf")
            self.assertEqual(g_still["5"]["class_type"], "CLIPLoaderGGUF")
            self.assertEqual(g_still["5"]["inputs"]["clip_name"], "qwen25-vl-7b-Q4_K_M.gguf")
            self.assertEqual(g_still["6"]["inputs"]["vae_name"], "custom_vae.safetensors")

            i2v_models = recipes.resolve_models(p, "i2v", i2v.MODELS)
            g_i2v = i2v.graph("start.png", "p", "n", 1, "cooker/1.01", 49, models=i2v_models)
            self.assertEqual(g_i2v["1"]["class_type"], "UnetLoaderGGUF")
            self.assertEqual(g_i2v["1"]["inputs"]["unet_name"], "wan2.2-ti2v-5b-Q4_K_M.gguf")
            self.assertEqual(g_i2v["2"]["class_type"], "CLIPLoaderGGUF")
            self.assertEqual(g_i2v["2"]["inputs"]["clip_name"], "gemma-Q4_K_M.gguf")

            talk_models = recipes.resolve_models(p, "talk", talk.MODELS)
            g_talk = talk.graph("s.png", "a.wav", "p", "n", 49, 1, "cooker/1.01", models=talk_models)
            self.assertEqual(g_talk["4"]["inputs"]["model"], "custom_wan_talk_Q4.gguf")

    def test_issue5_comfy_timeouts_and_error_decoding(self):
        with tempfile.TemporaryDirectory() as td:
            p = _make_film_project(Path(td), {"comfy": {"url": "http://127.0.0.1:9999", "timeout": 5}})
            c = Comfy(p)
            self.assertEqual(c.timeout, 5.0)

            captured_timeout = {}
            def fake_timeout(req, timeout=None):
                captured_timeout["t"] = timeout
                raise urllib.error.URLError("Connection refused")

            with mock.patch("urllib.request.urlopen", side_effect=fake_timeout):
                with self.assertRaises(ConnectionError) as ctx:
                    c.get("/system_stats")
            self.assertEqual(captured_timeout["t"], 5.0)
            self.assertIn("ComfyUI unreachable at http://127.0.0.1:9999", str(ctx.exception))

            err_body = json.dumps({
                "error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
                "node_errors": {
                    "14": {"class_type": "KSampler", "errors": [{"message": "Failed to convert", "details": "cfg: null"}]}
                },
            }).encode()
            http_err = urllib.error.HTTPError(
                "http://127.0.0.1:9999/prompt", 400, "Bad Request", {}, io.BytesIO(err_body)
            )
            with mock.patch("urllib.request.urlopen", side_effect=http_err):
                with self.assertRaises(RuntimeError) as ctx2:
                    c.post("/prompt", {"prompt": {}})
            msg = str(ctx2.exception)
            self.assertIn("ComfyUI HTTP 400 on /prompt", msg)
            self.assertIn("KSampler", msg)
            self.assertIn("cfg: null", msg)

    def test_issue6_custom_still_workflow_export_cfg_and_input_staging(self):
        with tempfile.TemporaryDirectory() as td:
            p = _make_film_project(Path(td))
            unit = shots.load(p)[0]
            workspace.export_workflow(p, unit, "still", enable=True, overwrite=True)
            wf_path, _ = workspace.workflow_paths(unit, "still")
            exported = json.loads(wf_path.read_text(encoding="utf-8"))
            ks = exported["14"]["inputs"]
            self.assertIsNotNone(ks["cfg"])
            self.assertEqual(ks["cfg"], 1.0)
            self.assertEqual(ks["steps"], 4)

            # Also ensure legacy exported workflows with cfg: null are safely repaired on load
            exported["14"]["inputs"]["cfg"] = None
            wf_path.write_text(json.dumps(exported), encoding="utf-8", newline="\n")
            loaded_graph, _ = workspace.load_custom_workflow(p, unit, "still", seed=7, prefix="cooker/1.01_start")
            self.assertEqual(loaded_graph["14"]["inputs"]["cfg"], 1.0)
            self.assertEqual(loaded_graph["14"]["inputs"]["seed"], 7)

            # Verify staging copies board + cast ref into ComfyUI input folder
            c = Comfy(p)
            staged = workspace.stage_custom_still_inputs(p, c, unit, "start")
            self.assertIn("fk_1.01_start_board.png", staged)
            self.assertIn("fk_cast_hero_back.png", staged)
            self.assertTrue((Path(td) / "comfy" / "input" / "fk_1.01_start_board.png").is_file())
            self.assertTrue((Path(td) / "comfy" / "input" / "fk_cast_hero_back.png").is_file())

    @unittest.skipUnless(sys.platform.startswith("linux"), "PR_SET_PDEATHSIG test is Linux-specific")
    def test_issue8_killing_runner_terminates_blender_child(self):
        with tempfile.TemporaryDirectory() as td:
            pid_file = Path(td) / "child.pid"
            child_code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
            runner_code = (
                "import sys; from media_cooker import blocking; "
                f"blocking._run_blender([sys.executable, '-c', {child_code!r}])"
            )
            env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])}
            runner = subprocess.Popen([sys.executable, "-c", runner_code], env=env)
            try:
                deadline = time.time() + 5.0
                while not pid_file.is_file() and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue(pid_file.is_file(), "child process did not start")
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                # Hard-kill the runner (SIGKILL); PR_SET_PDEATHSIG must terminate the child
                os.kill(runner.pid, signal.SIGKILL)
                runner.wait(timeout=5)
                dead = False
                for _ in range(40):
                    try:
                        os.kill(child_pid, 0)
                    except ProcessLookupError:
                        dead = True
                        break
                    time.sleep(0.05)
                self.assertTrue(dead, f"child process {child_pid} survived runner SIGKILL")
            finally:
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
