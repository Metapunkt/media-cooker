"""Automated architectural invariant & governance regression tests (ADR 0001–0005).

Enforces:
- REQ-PIPE-001 / REQ-REV-006 / REQ-GOV-004: Zero film-project hardcoding in engine or skills.
- REQ-PIPE-002: Explicit opt-in only for specialized still recipes (no implicit mannequin hijack).
- REQ-PIPE-003 / REQ-PIPE-005: Project-owned `<project>/metaprompts/stills.yaml` recipes, crops, slots, locked_fields.
- REQ-PIPE-004: Versioned ComfyUI workflow recipes (`media_cooker/recipes/*.json` + `<project>/recipes/*.json`).
- REQ-PIPE-006 / REQ-REV-006: Parameterized non-green `still_preserve` color hex end-to-end.
- REQ-REV-006: Declarative `<project>/metaprompts/review.yaml` themes, thresholds, and vision rubric notes.
- REQ-GOV-001..005: Consistent ADR index, PRD index, SYSTEM_MAP, and modular skill library.
"""
from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from media_cooker import api, decisions, metaprompts, project, recipes, review, shots
from media_cooker.adapters import still as still_ad

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PROJECT_RE = re.compile(
    r"(seam allowance|\blola\b|l0la|outfitter|outfit_hero_faceless|gèlè|gele_plate|"
    r"àdìrẹ|adire|iya\s+a|abeokuta|native_woman|native-woman|locked_outfit|"
    r"mannequin_prompt|faceless_mannequin|twin-rail|concentric ring)",
    re.I,
)


class _DummyComfy:
    """Offline ComfyUI stub recording staged images and graphs built by Cooker."""

    def __init__(self, out_color=(180, 120, 70)):
        self.staged: list[tuple[Path, str]] = []
        self.graphs: list[dict] = []
        self.out_color = out_color

    def free(self, unload: bool = False):
        return None

    def stage(self, src, name):
        src_p = Path(src)
        assert src_p.is_file(), f"staged file missing: {src_p}"
        self.staged.append((src_p, name))
        return name

    def run(self, graph):
        self.graphs.append(graph)
        return {"ok": True}

    def fetch(self, result, dst, node="16"):
        dst = Path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        im = Image.new("RGB", (64, 64), self.out_color)
        for y in range(64):
            for x in range(64):
                im.putpixel((x, y), ((self.out_color[0] + x * 2) % 256, (self.out_color[1] + y * 2) % 256, self.out_color[2]))
        im.save(dst)
        return dst


class ArchitectureInvariantsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_arch_"))
        (self.tmp / "shots" / "1.01" / "blocking").mkdir(parents=True)
        (self.tmp / "shots" / "1.01" / "stills").mkdir(parents=True)
        (self.tmp / "project.yaml").write_text(
            "name: Blank Film\n"
            "working_size: [64, 64]\n"
            "fps: 24\n"
            "still_style: 'Live-action 35mm film still.'\n"
            "cast: {}\n"
        )
        Image.new("RGB", (64, 64), (30, 35, 40)).save(
            self.tmp / "shots" / "1.01" / "blocking" / "1.01_start_preview.png"
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # 1. Zero project hardcoding in media_cooker/ engine or skills/ (ADR 0002)
    def test_zero_project_hardcoding_in_engine_and_skills(self):
        hits = []
        for folder, suffix in ((REPO_ROOT / "media_cooker", "*.py"), (REPO_ROOT / "skills", "*.md")):
            for fp in sorted(folder.rglob(suffix)):
                text = fp.read_text(encoding="utf-8", errors="ignore")
                m = FORBIDDEN_PROJECT_RE.search(text)
                if m:
                    hits.append(f"{fp.relative_to(REPO_ROOT)}: matched {m.group(0)!r}")
        self.assertEqual(hits, [], "Project-specific tokens leaked into media_cooker:\n" + "\n".join(hits))

    # 2. Explicit opt-in only — empty-cast face_visible:false shot uses authored route (ADR 0002)
    def test_explicit_opt_in_no_implicit_mannequin_hijack(self):
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "framing: 'MS empty studio table, 35 mm.'\n"
            "still:\n"
            "  start: 'Photoreal wooden table lit by a brass desk lamp.'\n"
        )
        p = project.Project(self.tmp)
        pf = api.preflight(p, "1.01")
        self.assertTrue(pf["ok"], pf)
        plan = pf["units"][0]["stills"][0]
        self.assertEqual(plan["route"], "authored")
        self.assertEqual([pic["slot"] for pic in plan["pictures"]], ["Picture 1"])
        self.assertNotIn("outfit_hero", plan["prompt"])

        # api.shot_set must NOT reject editing still.start or still_denoise when no project recipe locks them
        res = api.shot_set(p, "1.01", "still.start", "Photoreal steel table under warm lamplight.")
        self.assertTrue(res["changed"])
        res2 = api.shot_set(p, "1.01", "still_denoise", "0.95")
        self.assertTrue(res2["changed"])

    # 3. Project metaprompt recipe with crop + locked_fields + explicit opt-out (ADR 0003)
    def test_project_metaprompt_recipe_crop_and_locked_fields(self):
        (self.tmp / "lookdev").mkdir()
        asset = Image.new("RGB", (100, 100), (20, 40, 140))
        asset.save(self.tmp / "lookdev" / "hero_prop.png")
        (self.tmp / "metaprompts").mkdir()
        (self.tmp / "metaprompts" / "stills.yaml").write_text(
            "recipes:\n"
            "  hero_prop_route:\n"
            "    when:\n"
            "      cast_empty: true\n"
            "      face_visible: false\n"
            "      not_unit_flag: still_keep\n"
            "    workflow: qwen_edit_v1\n"
            "    denoise: 1.0\n"
            "    steps: 18\n"
            "    cfg: 3.2\n"
            "    lightning: false\n"
            "    require_any_field: [framing, picture]\n"
            "    locked_fields: [still_denoise, still_refs, still]\n"
            "    images:\n"
            "      - role: blocking\n"
            "      - role: hero_asset\n"
            "        path: lookdev/hero_prop.png\n"
            "      - role: detail_crop\n"
            "        path: lookdev/hero_prop.png\n"
            "        crop: [0.20, 0.10, 0.70, 0.50]\n"
            "        tmp_name: hero_detail.png\n"
            "    prompt_template: 'Room plate. {framing} Copy Picture 2 and Picture 3 detail.'\n"
        )
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "framing: 'MS bronze statue on stone plinth.'\n"
            "still:\n"
            "  start: 'Ignored while hero_prop_route is active.'\n"
        )
        p = project.Project(self.tmp)
        pf = api.preflight(p, "1.01")
        self.assertTrue(pf["ok"], pf)
        plan = pf["units"][0]["stills"][0]
        self.assertEqual(plan["route"], "recipe:hero_prop_route")
        self.assertEqual(len(plan["pictures"]), 3)
        self.assertIn("MS bronze statue on stone plinth.", plan["prompt"])

        # Locked fields enforced generically via recipe declaration
        with self.assertRaises(ValueError):
            api.shot_set(p, "1.01", "still.start", "Override attempt")

        # Still generation stages the cropped image + passes recipe params into the graph
        unit = shots.load(p)[0]
        comfy = _DummyComfy()
        made, prompt = still_ad.generate(p, comfy, unit, "start", [1], unit.folder / "stills")
        self.assertEqual(len(made), 1)
        self.assertIn("Copy Picture 2 and Picture 3 detail.", prompt)
        cropped = self.tmp / ".media-cooker" / "tmp" / "hero_detail.png"
        self.assertTrue(cropped.is_file())
        with Image.open(cropped) as cim:
            self.assertEqual(cim.size, (50, 40))
        ksampler = comfy.graphs[0]["14"]["inputs"]
        self.assertEqual(ksampler["steps"], 18)
        self.assertAlmostEqual(ksampler["cfg"], 3.2)
        self.assertNotIn("2", comfy.graphs[0])  # lightning=False

        # Explicit opt-out via still_recipe: authored
        unit.data["still_recipe"] = "authored"
        self.assertIsNone(metaprompts.resolve_still_recipe(p, unit, "start"))

    # 4. Versioned recipes + custom project graph_template JSON (ADR 0003)
    def test_versioned_recipe_override_and_custom_graph_template(self):
        p = project.Project(self.tmp)
        g1 = recipes.build(
            "qwen_edit_v1", project=p, images=["p1.png", "p2.png"], prompt="test",
            seed=7, prefix="cooker/t", size=(128, 128), denoise=0.85, steps=6, cfg=2.0, lightning=True,
        )
        self.assertEqual(g1["14"]["inputs"]["seed"], 7)
        self.assertEqual(g1["14"]["inputs"]["steps"], 6)
        self.assertIn("18", g1)  # denoise < 1 encodes Picture 1

        g2 = recipes.build(
            "qwen_masked_inpaint_v1", project=p, images=["p1.png", "p2.png"], mask_image="m.png",
            prompt="inpaint", seed=3, prefix="cooker/m", size=(128, 128), denoise=1.0, steps=10, cfg=3.0, lightning=False,
        )
        self.assertEqual(g2["33"]["inputs"]["image"], "m.png")
        self.assertEqual(g2["34"]["class_type"], "SetLatentNoiseMask")
        self.assertEqual(g2["35"]["class_type"], "DifferentialDiffusion")

        # Project custom graph_template JSON recipe
        (self.tmp / "recipes").mkdir()
        (self.tmp / "recipes" / "custom_flux_v1.json").write_text(
            '{"name": "custom_flux_v1", "max_images": 2, "defaults": {"steps": 12}, '
            '"graph_template": {"1": {"class_type": "CustomSampler", "inputs": '
            '{"image": "{{image1}}", "prompt": "{{prompt}}", "seed": "{{seed}}", "steps": "{{steps}}", "w": "{{width}}"}}}}'
        )
        gc = recipes.build("custom_flux_v1", project=p, images=["a.png"], prompt="hello", seed=42, size=(512, 512))
        self.assertEqual(gc["1"]["inputs"]["image"], "a.png")
        self.assertEqual(gc["1"]["inputs"]["prompt"], "hello")
        self.assertEqual(gc["1"]["inputs"]["seed"], 42)
        self.assertEqual(gc["1"]["inputs"]["steps"], 12)
        self.assertEqual(gc["1"]["inputs"]["w"], 512)

    # 5. Parameterized non-green (#FF00FF) still_preserve matte end-to-end (ADR 0002 / ADR 0004)
    def test_parameterized_preserve_color_non_green(self):
        # Board preview has a distinct dark-red wall painting inside a 64x64 box on a 128x128 frame
        board = Image.new("RGB", (128, 128), (30, 35, 40))
        for y in range(32, 96):
            for x in range(32, 96):
                board.putpixel((x, y), (160, 40, 30))
        board.save(self.tmp / "shots" / "1.01" / "blocking" / "1.01_start_preview.png")

        # ID matte uses magenta (#FF00FF), NOT #00FF00!
        id_im = Image.new("RGB", (128, 128), (0, 0, 0))
        for y in range(32, 96):
            for x in range(32, 96):
                id_im.putpixel((x, y), (255, 0, 255))
        id_im.save(self.tmp / "shots" / "1.01" / "blocking" / "1.01_start_id.png")

        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "still_preserve:\n"
            "  start:\n"
            "    id: shots/1.01/blocking/1.01_start_id.png\n"
            "    color: '#FF00FF'\n"
            "still:\n"
            "  start: 'Photoreal room preserving the framed crimson print.'\n"
        )
        p = project.Project(self.tmp)
        unit = shots.load(p)[0]
        # Candidate has warm background (distinct from board so board_mad passes), and wrong color inside painting
        cand = unit.folder / "stills" / "1.01_start_s1.png"
        Image.new("RGB", (128, 128), (170, 140, 100)).save(cand)
        still_ad.preserve_locked_print(p, unit, "start", cand, unit.folder / "blocking" / "1.01_start_preview.png")

        # Center pixel inside the magenta matte must now match the preserved crimson region (grade-matched)
        with Image.open(cand) as cand_im:
            r, g, b = cand_im.getpixel((64, 64))
        self.assertGreater(r, b + 50, f"expected preserved crimson pixel, got {(r, g, b)}")

        # Register provenance & verify review.run honors #FF00FF preserve color
        from media_cooker import guards
        guards.record_provenance(p, [cand], kind="stills", unit_id=unit.id)
        rep = review.run(p, "1.01", present=True, vision=False)
        self.assertTrue(rep["may_present"], rep)
        self.assertIn("preserve_mad", rep["candidates"][0])
        self.assertLess(rep["candidates"][0]["preserve_mad"], 12.0)

    # 6. Declarative project review rubric: custom themes, thresholds, vision_rubric_notes (ADR 0004)
    def test_declarative_project_review_rubric_themes_and_vision_notes(self):
        (self.tmp / "metaprompts").mkdir()
        (self.tmp / "metaprompts" / "review.yaml").write_text(
            "thresholds:\n"
            "  board_like_mad: 4.0\n"
            "themes:\n"
            "  bronze_obelisk:\n"
            "    keywords: [obelisk, twin spire]\n"
            "    objective: 'Verify single bronze obelisk canon'\n"
            "    require_still_refs_or_prompt_groups:\n"
            "      - [bronze obelisk]\n"
            "      - [single spire, one spire]\n"
            "    fail_note: 'add still_refs or explicit obelisk canon rules'\n"
            "    fix_hint: 'lock bronze obelisk to single spire'\n"
            "vision_rubric_notes:\n"
            "  - 'The bronze obelisk must have exactly one spire.'\n"
        )
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "still:\n"
            "  start: 'Wide view of the studio room.'\n"
        )
        p = project.Project(self.tmp)
        decisions.append(p, "C5", "shot:1.01", "rejected", "Do not invent twin spires on the obelisk", [], "director")
        unit = shots.load(p)[0]
        # Slightly distinct from board (MAD ~6.0 > custom 4.0, < default 10.0)
        cand = unit.folder / "stills" / "1.01_start_s1.png"
        Image.new("RGB", (64, 64), (36, 41, 46)).save(cand)
        from media_cooker import guards
        guards.record_provenance(p, [cand], kind="stills", unit_id=unit.id)

        # Theme rule should fire and fail because still.start lacks bronze obelisk rules & still_refs
        rep = review.run(p, "1.01", present=True, vision=False)
        self.assertIn("bronze_obelisk", rep["taste_themes"])
        self.assertFalse(rep["may_present"])
        self.assertTrue(any(f["id"] == "taste_bronze_obelisk_needs_refs" and f["status"] == "fail" for f in rep["findings"]))
        # Custom board_like_mad=4.0 let MAD=6.0 pass board check!
        self.assertEqual(rep["candidates"][0]["status"], "pass")

        # Now check steering-agent inspect_required carries project_rubric_notes
        api.reviewer_config(p, provider="auto", agent_vision=True, agent_model="gemini-4-neon", by="director")
        rep2 = review.run(p, "1.01", present=True, caller="agent:gemini-4-neon")
        self.assertEqual(rep2["action"], "inspect_required")
        pkt = rep2["agent_review_requests"][0]
        self.assertIn("The bronze obelisk must have exactly one spire.", pkt["project_rubric_notes"])

    # 7. Governance consistency: SYSTEM_MAP, ADR index, PRD index + REQ IDs, modular skills (ADR 0001 / 0005)
    def test_adr_prd_and_skill_governance_consistency(self):
        sys_map = REPO_ROOT / "docs" / "SYSTEM_MAP.md"
        self.assertTrue(sys_map.is_file(), "docs/SYSTEM_MAP.md missing")
        sys_txt = sys_map.read_text()
        self.assertIn("architectural-decisions", sys_txt)
        self.assertIn("product-requirements", sys_txt)

        adr_dir = REPO_ROOT / "docs" / "architectural-decisions"
        adr_index = (adr_dir / "README.md").read_text()
        adrs = sorted(p for p in adr_dir.glob("[0-9][0-9][0-9][0-9]-*.md"))
        self.assertGreaterEqual(len(adrs), 5)
        for adr in adrs:
            self.assertIn(adr.name, adr_index, f"ADR {adr.name} missing from architectural-decisions/README.md")

        prd_dir = REPO_ROOT / "docs" / "product-requirements"
        prd_index = (prd_dir / "README.md").read_text()
        prds = sorted(p for p in prd_dir.glob("PRD-*.md"))
        self.assertGreaterEqual(len(prds), 3)
        for prd in prds:
            self.assertIn(prd.name, prd_index, f"PRD {prd.name} missing from product-requirements/README.md")
            self.assertRegex(prd.read_text(), r"\bREQ-[A-Z]+-\d{3}\b", f"PRD {prd.name} missing REQ-* identifiers")

        for skill_name in (
            "film-pipeline",
            "film-review",
            "record-decision",
            "cooker-visual-qc",
            "cooker-diagnose",
            "cooker-project-authoring",
        ):
            self.assertTrue(
                (REPO_ROOT / "skills" / skill_name / "SKILL.md").is_file(),
                f"modular skill skills/{skill_name}/SKILL.md missing",
            )


if __name__ == "__main__":
    unittest.main()
