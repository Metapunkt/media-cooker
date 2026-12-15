import json
import tempfile
import unittest
from pathlib import Path

from media_cooker import api, workspace
from media_cooker.project import Project
from media_cooker.api import units_for


class WorkspaceControlTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.comfy_root = self.root / "comfy"
        self.comfy_root.mkdir()
        (self.root / "project.yaml").write_text(
            "name: test_film\n"
            "set: sets/studio.blend\n"
            "blender:\n"
            "  hook: scripts/cooker_hook.py\n"
            "layout:\n"
            "  shots: shots\n"
            "  edit: edit.blend\n"
            "comfy:\n"
            f"  root: {self.comfy_root}\n"
            "  url: http://127.0.0.1:8188\n"
            "cast:\n"
            "  hero:\n"
            "    trigger: ohwx_hero\n"
            "    lora: hero.safetensors\n", encoding="utf-8", newline="\n"
        )
        (self.root / "sets").mkdir()
        (self.root / "sets" / "studio.blend").write_bytes(b"BLENDER")
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "cooker_hook.py").write_text("# hook\n", encoding="utf-8", newline="\n")
        (self.root / "edit.blend").write_bytes(b"BLENDER")
        shot_dir = self.root / "shots" / "1.01"
        (shot_dir / "blocking").mkdir(parents=True)
        (shot_dir / "blocking" / "1.01_start_preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (shot_dir / "shot.yaml").write_text(
            "shot: '1.01'\n"
            "scene: 1\n"
            "set: studio\n"
            "route: i2v\n"
            "still:\n"
            "  start:\n"
            "    prompt: 'hero standing in studio'\n"
            "take:\n"
            "  prompt: 'hero turns slowly toward camera'\n"
            "  seeds: [1, 2]\n", encoding="utf-8", newline="\n"
        )
        self.project = Project(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_stage_files_lists_c4_to_c7_and_project(self):
        items = api.files(self.project, "1.01")
        stages = {it["stage"] for it in items}
        self.assertTrue({"C4", "C5", "C6", "C7", "project"}.issubset(stages))
        paths = {it["path"] for it in items}
        self.assertIn("sets/studio.blend", paths)
        self.assertIn("scripts/cooker_hook.py", paths)
        self.assertIn("shots/1.01/shot.yaml", paths)
        self.assertIn("edit.blend", paths)

    def test_export_toggle_and_load_custom_workflow(self):
        u = units_for(self.project, "1.01")[0]
        res = api.workflow(self.project, "1.01", "still")
        wf_path = self.root / res["path"]
        self.assertTrue(wf_path.is_file())
        self.assertFalse(res["custom"])
        self.assertIsNotNone(res["comfy_copy"])
        self.assertTrue(Path(res["comfy_copy"]).is_file())

        # Disabled override returns None
        self.assertIsNone(workspace.load_custom_workflow(self.project, u, "still", seed=77, prefix="cooker/1.01_start"))

        # Edit exported JSON and enable override
        graph = json.loads(wf_path.read_text(encoding="utf-8"))
        graph["999"] = {"class_type": "Note", "inputs": {"text": "director tweak"}}
        wf_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8", newline="\n")

        res2 = api.workflow(self.project, "1.01", "still", enable=True)
        self.assertTrue(res2["custom"])
        loaded = workspace.load_custom_workflow(self.project, u, "still", seed=77, prefix="cooker/custom_pref")
        self.assertIsNotNone(loaded)
        patched_graph, out_node = loaded
        self.assertIn("999", patched_graph)
        self.assertEqual(out_node, res2["output_node"])
        # Verify seed and prefix were patched
        seeds_seen = []
        prefixes_seen = []
        for node in patched_graph.values():
            inp = node.get("inputs") or {}
            if "seed" in inp:
                seeds_seen.append(inp["seed"])
            if "noise_seed" in inp:
                seeds_seen.append(inp["noise_seed"])
            if "filename_prefix" in inp:
                prefixes_seen.append(inp["filename_prefix"])
        self.assertTrue(any(s == 77 for s in seeds_seen))
        self.assertTrue(any(p == "cooker/custom_pref" for p in prefixes_seen))

        # Reset disables override cleanly
        res3 = api.workflow(self.project, "1.01", "still", enable=False)
        self.assertFalse(res3["custom"])
        self.assertIsNone(workspace.load_custom_workflow(self.project, u, "still", seed=77, prefix="cooker/1.01_start"))

    def test_resume_releases_claim_and_marks_dirty_board(self):
        api.claim(self.project, "1.01", by="director")
        api.workflow(self.project, "1.01", "still", enable=True)
        res = api.resume(self.project, "1.01", by="director", release=True, dirty_board=True)
        self.assertTrue(res["claim_released"])
        self.assertTrue(res["dirty_board"])
        self.assertTrue(any(w["unit"] == "1.01" and w["kind"] == "still" for w in res["custom_workflows"]))
        self.assertTrue((self.root / ".media-cooker" / "tmp" / "block_dirty_1.01").is_file())


if __name__ == "__main__":
    unittest.main()
