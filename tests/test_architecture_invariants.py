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

import os
import sys
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from media_cooker import api, decisions, metaprompts, project, recipes, review, shots
from media_cooker.adapters import still as still_ad

REPO_ROOT = Path(__file__).resolve().parent.parent

# bin/cooker is a POSIX shell script; on Windows start the same server with this interpreter.
MCP_CMD = ([sys.executable, "-m", "media_cooker", "mcp"] if os.name == "nt"
           else [str(REPO_ROOT / "bin" / "cooker"), "mcp"])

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
            "cast: {}\n", encoding="utf-8", newline="\n"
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
            "  start: 'Photoreal wooden table lit by a brass desk lamp.'\n", encoding="utf-8", newline="\n"
        )
        p = project.Project(self.tmp)
        pf = api.preflight(p, "1.01")
        self.assertTrue(pf["ok"], pf)
        plan = pf["units"][0]["stills"][0]
        self.assertEqual(plan["route"], "authored")
        self.assertEqual([pic["slot"] for pic in plan["pictures"]], ["Picture 1"])
        self.assertNotIn("outfit_hero", plan["prompt"])

        # api.shot_set must NOT reject editing still.start or (for director) still_denoise when no project recipe locks them
        res = api.shot_set(p, "1.01", "still.start", "Photoreal steel table under warm lamplight.")
        self.assertTrue(res["changed"])
        res2 = api.shot_set(p, "1.01", "still_denoise", "0.95", by="director")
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
            "    prompt_template: 'Room plate. {framing} Copy Picture 2 and Picture 3 detail.'\n", encoding="utf-8", newline="\n"
        )
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "framing: 'MS bronze statue on stone plinth.'\n"
            "still:\n"
            "  start: 'Ignored while hero_prop_route is active.'\n", encoding="utf-8", newline="\n"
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
            api.shot_set(p, "1.01", "still.start", "Override attempt", by="agent:mcp")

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
            '{"image": "{{image1}}", "prompt": "{{prompt}}", "seed": "{{seed}}", "steps": "{{steps}}", "w": "{{width}}"}}}}', encoding="utf-8", newline="\n"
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
            "  start: 'Photoreal room preserving the framed crimson print.'\n", encoding="utf-8", newline="\n"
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
            "  - 'The bronze obelisk must have exactly one spire.'\n", encoding="utf-8", newline="\n"
        )
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "still:\n"
            "  start: 'Wide view of the studio room.'\n", encoding="utf-8", newline="\n"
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
        sys_txt = sys_map.read_text(encoding="utf-8")
        self.assertIn("architectural-decisions", sys_txt)
        self.assertIn("product-requirements", sys_txt)

        adr_dir = REPO_ROOT / "docs" / "architectural-decisions"
        adr_index = (adr_dir / "README.md").read_text(encoding="utf-8")
        adrs = sorted(p for p in adr_dir.glob("[0-9][0-9][0-9][0-9]-*.md"))
        self.assertGreaterEqual(len(adrs), 6)
        for adr in adrs:
            self.assertIn(adr.name, adr_index, f"ADR {adr.name} missing from architectural-decisions/README.md")

        prd_dir = REPO_ROOT / "docs" / "product-requirements"
        prd_index = (prd_dir / "README.md").read_text(encoding="utf-8")
        prds = sorted(p for p in prd_dir.glob("PRD-*.md"))
        self.assertGreaterEqual(len(prds), 3)
        for prd in prds:
            self.assertIn(prd.name, prd_index, f"PRD {prd.name} missing from product-requirements/README.md")
            self.assertRegex(prd.read_text(encoding="utf-8"), r"\bREQ-[A-Z]+-\d{3}\b", f"PRD {prd.name} missing REQ-* identifiers")
        gov_prd = (prd_dir / "PRD-AGENT-SKILLS-AND-GOVERNANCE.md").read_text(encoding="utf-8")
        for req_id in ("REQ-GOV-006", "REQ-GOV-007", "REQ-GOV-008", "REQ-GOV-009"):
            self.assertIn(req_id, gov_prd)

        for skill_name in (
            "film-pipeline",
            "film-review",
            "record-decision",
            "cooker-visual-qc",
            "cooker-diagnose",
            "cooker-project-authoring",
            "cooker-retrospective",
        ):
            self.assertTrue(
                (REPO_ROOT / "skills" / skill_name / "SKILL.md").is_file(),
                f"modular skill skills/{skill_name}/SKILL.md missing",
            )

    # 8. Deterministic C1 baseline hash & Ring-2 shot_set locks across MCP and Studio Chat (ADR 0006)
    def test_c1_baseline_digest_and_ring2_shot_set_locks(self):
        from media_cooker import gates, guards
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\ncast: []\nface_visible: false\nstill:\n  start: 'Studio table.'\n", encoding="utf-8", newline="\n"
        )
        p = project.Project(self.tmp)
        api.approve(p, "C1", "project", "Lock film baseline", ["project.yaml"], "approved", "director")
        st = {g["checkpoint"]: g["status"] for g in api.status(p)["gates"]}
        self.assertEqual(st["C1"], "approved")

        # Mutating metaprompts/ or recipes/ after C1 approval flips C1 to 'changed' with zero OS locks
        (self.tmp / "metaprompts").mkdir(exist_ok=True)
        (self.tmp / "metaprompts" / "stills.yaml").write_text("recipes: {}\n", encoding="utf-8", newline="\n")
        p = project.Project(self.tmp)
        g_c1 = next(g for g in api.status(p)["gates"] if g["checkpoint"] == "C1")
        self.assertEqual(g_c1["status"], "changed")
        self.assertIn("changed since C1", g_c1["detail"])

        # Director re-approval re-locks the new baseline digest; recipe mutation also flips C1
        api.approve(p, "C1", "project", "Accept updated metaprompts", ["project.yaml"], "approved", "director")
        self.assertEqual(next(g for g in api.status(p)["gates"] if g["checkpoint"] == "C1")["status"], "approved")
        (self.tmp / "recipes").mkdir(exist_ok=True)
        (self.tmp / "recipes" / "custom.json").write_text('{"defaults": {"negative_prompt": "cg"}}\n', encoding="utf-8", newline="\n")
        self.assertEqual(next(g for g in api.status(p)["gates"] if g["checkpoint"] == "C1")["status"], "changed")

        # Ring-2 locks: MCP agents and Studio Chat's LLM cannot change structural pipeline/style keys per shot
        for locked_key, val in (("still_workflow", "custom"), ("still_style", "neon anime"), ("still_size", [512, 512])):
            with self.assertRaises(ValueError):
                api.shot_set(p, "1.01", locked_key, val, by="agent:mcp")
            with self.assertRaises(ValueError):
                api.shot_set(p, "1.01", locked_key, val, by="director (via agent:studio-chat)")

        # Routine technical steering knobs (ADR 0009) ARE autonomously tunable without director proposals
        for knob, val in (("still_cfg", 2.5), ("still_lightning", True), ("still_steps", 4), ("still_denoise", 0.9)):
            res_knob = api.shot_set(p, "1.01", knob, val, by="agent:mcp")
            self.assertEqual(res_knob["new"], val)

        # Studio Chat CAN still edit normal shot-local prompts even if Studio user turned autopilot off
        api.autopilot(p, False, by="director (studio)")
        res = api.shot_set(p, "1.01", "still.start", "Updated shot-local framing note.", by="director (via agent:studio-chat)")
        self.assertTrue(res["changed"])
        api.autopilot(p, True, by="director (studio)")

        # Human director (CLI or Blender Studio UI button) retains full authority over structural keys
        res_dir = api.shot_set(p, "1.01", "still_style", "35mm tungsten drama.", by="director (studio)")
        self.assertEqual(res_dir["new"], "35mm tungsten drama.")

    # 9. Proposal inbox, retrospective escalation, and Blender Studio Chat parity (ADR 0006 / REQ-GOV-007..009)
    def test_proposals_retrospective_and_studio_chat_parity(self):
        import json
        from media_cooker import chat, guards
        from media_cooker.runtime import ClaimError

        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\ncast: []\nface_visible: false\nstill:\n  start: 'Studio table.'\n", encoding="utf-8", newline="\n"
        )
        p = project.Project(self.tmp)
        prop = api.propose(
            p, "recipe", "Promote masked cast-repaint + depth-guided 35mm finish recipe",
            target="metaprompts/stills.yaml", shot="1.01", evidence=["s104 flat", "s105 framing drift"], by="agent:mcp",
        )
        self.assertEqual(prop["status"], "open")
        self.assertEqual(api.status(p)["open_proposals"], 1)

        with self.assertRaises(ClaimError):
            api.proposal_resolve(p, prop["id"], "accepted", by="agent:mcp")
        with self.assertRaises(ClaimError):
            api.proposal_resolve(p, prop["id"], "accepted", by="director (via agent:studio-chat)")
        resolved = api.proposal_resolve(p, prop["id"], "accepted", note="Approved for C1 update", by="director")
        self.assertEqual(resolved["status"], "accepted")
        self.assertEqual(api.status(p)["open_proposals"], 0)

        # Simulate HOLD_STREAK_LIMIT consecutive held runs -> retrospective_required surfaces in status & preflight
        unit = shots.load(p)[0]
        guards._run_state_path(p).parent.mkdir(parents=True, exist_ok=True)
        guards._run_state_path(p).write_text(json.dumps({
            f"stills:{unit.id}": {"time": 9999999999.0, "held": True, "hold_streak": guards.HOLD_STREAK_LIMIT}
        }), encoding="utf-8", newline="\n")
        self.assertTrue(api.status(p)["retrospective_required"])
        pf = api.preflight(p, "1.01")
        self.assertTrue(pf["retrospective_required"])
        self.assertTrue(any("retrospective_required" in w for w in pf["warnings"]))

        # Studio Chat tool parity & locked-key enforcement when `by="director (studio)"`
        tool_names = {t["function"]["name"] for t in chat.TOOLS}
        self.assertIn("preflight", tool_names)
        self.assertIn("propose", tool_names)
        with self.assertRaises(ValueError):
            chat._call(p, "shot_set", {"unit": "1.01", "key": "still_workflow", "value": "hack"}, "director (studio)", None)
        out_txt, _, _ = chat._call(
            p, "propose",
            {"kind": "skill", "summary": "Document multi-element denoise trap in diagnose skill", "shot": "1.01"},
            "director (studio)", None,
        )
        self.assertIn("prop-", out_txt)

    # 10. Compact fail-closed hold verdict vs strict pass verdict (ADR 0006)
    def test_compact_hold_verdict_and_strict_pass_gate(self):
        from media_cooker import guards

        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\ncast: []\nface_visible: false\nstill:\n  start: 'Studio table.'\n", encoding="utf-8", newline="\n"
        )
        p = project.Project(self.tmp)
        api.reviewer_config(p, provider="auto", agent_vision=True, agent_model="gemini-4-carbon", by="director")
        unit = shots.load(p)[0]
        c1 = unit.folder / "stills" / "1.01_start_s105.png"
        c2 = unit.folder / "stills" / "1.01_start_s106.png"
        Image.new("RGB", (64, 64), (80, 75, 70)).save(c1)
        Image.new("RGB", (64, 64), (85, 80, 75)).save(c2)
        guards.record_provenance(p, [c1, c2], kind="stills", unit_id=unit.id)

        rep = api.review(p, "1.01", present=True, caller="agent:mcp")
        self.assertEqual(rep["action"], "inspect_required")

        # Passing candidate WITHOUT full notes must still be strictly rejected!
        with self.assertRaises(ValueError):
            api.review_verdict(p, "1.01", [{"file": "s106", "fit_to_show": True}], by="agent:mcp")

        # Compact hold (`file: "s105"`, `hold: True`, `defects: [...]`) succeeds and quarantines s105!
        res = api.review_verdict(
            p, "1.01",
            [
                {"file": "s105", "hold": True, "defects": ["camera angle drifted toward ref; tumbler missing"]},
                {"file": "s106", "hold": True, "defects": ["cast identity leaked onto secondary mannequin"]},
            ],
            by="agent:mcp",
        )
        self.assertFalse(res["may_present"])
        self.assertFalse(c1.exists())
        self.assertTrue((unit.folder / "stills" / "_failed_gate" / "1.01_start_s105.png").is_file())

    # 11. Preflight sampler/exposure diagnostics, MCP skill delivery, inspect_crop, & board setup_grey restore
    def test_preflight_sampler_exposure_skills_and_board_restore(self):
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\ncast: []\nface_visible: false\nstill:\n  start: 'Studio table in warm daylight.'\n", encoding="utf-8", newline="\n"
        )
        # Create a dark cool board vs bright warm still_ref to trigger built-in exposure_check warning
        ref_img = self.tmp / "shots" / "1.01" / "warm_ref.png"
        Image.new("RGB", (64, 64), (170, 130, 95)).save(ref_img)
        p = project.Project(self.tmp)
        api.shot_set(p, "1.01", "still_refs", ["shots/1.01/warm_ref.png"], by="director")
        pf = api.preflight(p, "1.01")
        sp = pf["units"][0]["stills"][0]
        self.assertIn("sampler", sp)
        self.assertEqual(sp["sampler"]["workflow"], "qwen_edit_v1")
        self.assertGreater(sp["prompt_words"], 5)
        self.assertIsNotNone(sp["exposure_check"])
        self.assertTrue(any("lighting mismatch" in w for w in pf["warnings"]))

        # Built-in skill listing & reading without filesystem path leaks
        skills = api.skills_list()
        self.assertTrue(any(s["name"] == "cooker-retrospective" for s in skills))
        sk = api.skill_get("cooker-retrospective")
        self.assertIn("propose", sk["content"])
        with self.assertRaises(LookupError):
            api.skill_get("../../etc/passwd")

        # Built-in 1:1 inspect_crop + path containment
        jpg, meta = api.inspect_crop(
            p, "shots/1.01/blocking/1.01_start_preview.png",
            box=[0.25, 0.25, 0.75, 0.75],
            compare_to="shots/1.01/warm_ref.png",
        )
        self.assertTrue(jpg.startswith(b"\xff\xd8"))
        self.assertEqual(meta["pixel_box"], [16, 16, 48, 48])
        with self.assertRaises(ValueError):
            api.inspect_crop(p, "../outside.png")

        # board.py setup_grey returns a restore() callback that leaves live .blend state untouched
        import importlib.util
        import sys
        import types
        had_bpy = "bpy" in sys.modules
        old_bpy = sys.modules.get("bpy")
        sys.modules["bpy"] = types.ModuleType("bpy")
        try:
            spec = importlib.util.spec_from_file_location("cooker_board_test", REPO_ROOT / "blender" / "board.py")
            board_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(board_mod)
        finally:
            if had_bpy:
                sys.modules["bpy"] = old_bpy
            else:
                sys.modules.pop("bpy", None)

        class _Obj:
            pass

        scn = _Obj()
        scn.render = _Obj()
        scn.render.engine = "CYCLES"
        scn.display = _Obj()
        scn.display.shading = _Obj()
        scn.view_settings = _Obj()
        scn.view_settings.view_transform = "AgX"
        scn.view_settings.look = "Medium High Contrast"
        scn.view_settings.exposure = 0.65
        scn.world = _Obj()
        scn.world.use_nodes = False
        scn.world.color = [0.75, 0.62, 0.50]

        restore = board_mod.setup_grey(scn)
        self.assertEqual(list(scn.world.color), [0.05, 0.05, 0.05])
        self.assertEqual(scn.view_settings.exposure, 0.0)
        restore()
        self.assertEqual(scn.render.engine, "CYCLES")
        self.assertEqual(scn.view_settings.view_transform, "AgX")
        self.assertEqual(scn.view_settings.look, "Medium High Contrast")
        self.assertEqual(scn.view_settings.exposure, 0.65)
        self.assertEqual(list(scn.world.color), [0.75, 0.62, 0.50])

    # 12. Live MCP stdio JSON-RPC handshake & global zero-config project resolution (mcp 1.x / 2.x)
    def test_mcp_stdio_handshake_without_project_cwd(self):
        import json
        import subprocess
        (self.tmp / "shots" / "1.01" / "shot.yaml").write_text(
            "id: '1.01'\ncast: []\nface_visible: false\nstill:\n  start: 'Studio table.'\n", encoding="utf-8", newline="\n"
        )
        proc = subprocess.Popen(
            MCP_CMD,
            cwd=tempfile.gettempdir(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        try:
            def rpc(msg):
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline()) if "id" in msg else None

            r_init = rpc({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}},
            })
            self.assertEqual(r_init["result"]["serverInfo"]["name"], "media-cooker")
            rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
            r_tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            tool_names = {t["name"] for t in r_tools["result"]["tools"]}
            for expected in ("status", "preflight", "propose", "proposals", "skill_list", "skill_get", "inspect_crop", "view"):
                self.assertIn(expected, tool_names)
            r_pf = rpc({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "preflight", "arguments": {"shot": "1.01", "project": str(self.tmp)}},
            })
            self.assertFalse(r_pf["result"].get("isError"), r_pf)
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream:
                    stream.close()

    # 13. ADR 0007: MCP tool contract parity, C4 locked_keys anti-StrReplace, CLI --as director guard,
    #     clean-plate Stage-2 board compositing + LoRAs + Lightning NaN fallback, and strict preflight schema
    def test_adr0007_mcp_parity_anti_bypass_and_clean_plate_stage2(self):
        import json
        import os
        import subprocess
        from pathlib import Path
        import yaml
        from PIL import Image, ImageDraw
        from media_cooker import cli, gates, guards, shots
        from media_cooker.adapters import still as still_ad

        # Configure a cast member with a still LoRA and back reference
        cast_dir = self.tmp / "casting"
        cast_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), (110, 85, 65)).save(cast_dir / "hero_back.png")
        (self.tmp / "project.yaml").write_text(
            yaml.safe_dump({
                "name": "synth_test",
                "working_size": [128, 128],
                "still_style": "Clean photographic lighting.",
                "comfy": {"url": "http://127.0.0.1:8188"},
                "cast": {
                    "hero": {
                        "trigger": "h3ro person",
                        "lora": "hero_still_v1.safetensors",
                        "lora_strength": 0.85,
                        "references": {"back": "casting/hero_back.png"},
                    }
                },
            }), encoding="utf-8", newline="\n"
        )
        mp_dir = self.tmp / "metaprompts"
        mp_dir.mkdir(parents=True, exist_ok=True)
        (mp_dir / "stills.yaml").write_text(
            yaml.safe_dump({
                "recipes": {
                    "room_cycles": {
                        "workflow": "qwen_edit_v1",
                        "blocking_pass": "plate_cycles",
                        "steps": 4,
                        "cfg": 1.0,
                        "lightning": True,
                        "prompt_template": "Render clean room from Picture 1. {still}",
                    }
                }
            }), encoding="utf-8", newline="\n"
        )

        shot_dir = self.tmp / "shots" / "1.01"
        blk = shot_dir / "blocking"
        blk.mkdir(parents=True, exist_ok=True)
        # Clean room plate is warm orange; board preview has bright cyan actor inside matte [32..96, 24..120]
        board_im = Image.new("RGB", (128, 128), (180, 110, 60))
        ImageDraw.Draw(board_im).rectangle((40, 28, 88, 120), fill=(20, 210, 240))
        board_im.save(blk / "1.01_start_preview.png")
        Image.new("RGB", (128, 128), (180, 110, 60)).save(blk / "1.01_start_plate_cycles.png")
        matte_im = Image.new("L", (128, 128), 0)
        ImageDraw.Draw(matte_im).rectangle((40, 28, 88, 120), fill=255)
        matte_im.save(blk / "1.01_start_matte.png")

        shot_yaml = shot_dir / "shot.yaml"
        shot_yaml.write_text(
            yaml.safe_dump({
                "id": "1.01",
                "cast": ["hero"],
                "face_visible": False,
                "still_recipe": "room_cycles",
                "still_subject_pass": {
                    "matte": "shots/1.01/blocking/1.01_start_matte.png",
                },
                "still": {"start": "Warm room."},
            }), encoding="utf-8", newline="\n"
        )

        p = api.project(self.tmp)
        api.autopilot(p, True, by="director")
        api.approve(p, "C1", "project", "brief locked", by="director")
        api.approve(p, "C2", "project", "script locked", by="director")
        api.approve(p, "C3", "cast:hero", "hero locked", by="director")
        api.approve(p, "C4", "shot:1.01", "board locked", by="director")

        # (a) Strict preflight: valid config is green, Stage-2 defaults to Lightning + loads cast LoRA + composite_board
        pf = api.preflight(p, "1.01")
        self.assertTrue(pf["ok"], pf)
        sp_info = pf["units"][0]["stills"][0]["subject_pass"]
        self.assertTrue(sp_info["composite_board"])
        self.assertTrue(sp_info["stage2_sampler"]["lightning"])
        self.assertEqual(sp_info["stage2_sampler"]["loras"], ["hero_still_v1.safetensors"])

        # Unknown key inside still_subject_pass -> preflight fails (ok=False) AND gate_for_job refuses before GPU
        raw_text = shot_yaml.read_text(encoding="utf-8")
        shot_yaml.write_text(raw_text.replace("matte:", "unknown_typo_key: 1\n  matte:"), encoding="utf-8", newline="\n")
        p_bad = api.project(self.tmp)
        pf_bad = api.preflight(p_bad, "1.01")
        self.assertFalse(pf_bad["ok"])
        self.assertTrue(any("unknown key(s) in still_subject_pass" in e for e in pf_bad["errors"]))
        shot_yaml.write_text(raw_text, encoding="utf-8", newline="\n")

        # (b) Out-of-band StrReplace edit to a locked structural Ring-2 key on shot.yaml flips C4 to `changed`
        p = api.project(self.tmp)
        u0 = shots.load(p)[0]
        self.assertEqual({s.checkpoint: s.status for s in gates.unit_states(p, u0)}["C4"], "approved")
        shot_yaml.write_text(raw_text + "still_workflow: custom_hack\n", encoding="utf-8", newline="\n")
        p_tampered = api.project(self.tmp)
        u_tampered = shots.load(p_tampered)[0]
        c4_state = {s.checkpoint: s for s in gates.unit_states(p_tampered, u_tampered)}["C4"]
        self.assertEqual(c4_state.status, "changed")
        self.assertIn("locked pipeline keys", c4_state.detail)
        with self.assertRaises(gates.GateError):
            api.gate_for_job(p_tampered, "stills", "1.01")
        shot_yaml.write_text(raw_text, encoding="utf-8", newline="\n")

        # Legitimate direct-director shot_set on a locked key refreshes C4 shot_locked automatically
        p = api.project(self.tmp)
        api.shot_set(p, "1.01", "still_subject_pass.cfg", 1.0, by="director")
        p_after = api.project(self.tmp)
        self.assertEqual({s.checkpoint: s.status for s in gates.unit_states(p_after, shots.load(p_after)[0])}["C4"], "approved")

        # (c) CLI `--as director` is refused when invoked inside an agent environment (COOKER_ACTOR=agent:*)
        old_actor = os.environ.get("COOKER_ACTOR")
        os.environ["COOKER_ACTOR"] = "agent:cursor"
        try:
            rc = cli.main(["--project", str(self.tmp), "--json", "--as", "director", "approve", "C1", "project", "--note", "spoof"])
            self.assertNotEqual(rc, 0)
        finally:
            if old_actor is None:
                os.environ.pop("COOKER_ACTOR", None)
            else:
                os.environ["COOKER_ACTOR"] = old_actor

        # (d) Clean-plate Stage-1 + Stage-2 subject_detail composites 3D proxy onto Stage-1 crop & falls back on fp8 NaN
        staged_crops = []
        stage2_graphs = []

        class _FakeComfy:
            def __init__(self):
                self.calls = 0

            def free(self, unload=False):
                pass

            def stage(self, src, name):
                if "scrop" in name:
                    staged_crops.append(Image.open(src).convert("RGB"))
                return name

            def run(self, g):
                self.calls += 1
                if self.calls >= 2:
                    stage2_graphs.append(g)
                return {"call": self.calls}

            def fetch(self, res, dst, node="16"):
                c = res["call"]
                if c == 1:
                    # Stage 1 outputs clean warm room with non-flat gradient/detail (no cyan actor)
                    im1 = Image.new("RGB", (128, 128), (190, 120, 70))
                    ImageDraw.Draw(im1).rectangle((0, 0, 128, 32), fill=(150, 90, 50))
                    im1.save(dst)
                elif c == 2:
                    # First Stage-2 attempt simulates fp8 NaN black output
                    Image.new("RGB", (256, 256), (0, 0, 0)).save(dst)
                else:
                    # Lightning fallback retry succeeds with repainted non-flat subject
                    im2 = Image.new("RGB", (256, 256), (95, 70, 55))
                    ImageDraw.Draw(im2).rectangle((40, 40, 216, 216), fill=(140, 105, 85))
                    im2.save(dst)
                return Path(dst)

        api.shot_set(p_after, "1.01", "still_subject_pass.lightning", False, by="director")
        api.shot_set(p_after, "1.01", "still_subject_pass.cfg", 3.5, by="director")
        p_run = api.project(self.tmp)
        u_run = shots.load(p_run)[0]
        out_stills = shot_dir / "stills"
        out_stills.mkdir(parents=True, exist_ok=True)
        made, _ = still_ad.generate(p_run, _FakeComfy(), u_run, "start", [1], out_stills)
        self.assertEqual(len(made), 1)
        # Verify Stage 2 received the cyan 3D proxy composited onto Stage 1's crop (high blue channel in center)
        self.assertTrue(staged_crops)
        sc = staged_crops[0]
        center_px = sc.getpixel((sc.width // 2, sc.height // 2))
        self.assertGreater(center_px[2], 150, f"expected 3D board proxy composited into Stage-2 guide, got {center_px}")
        # Verify Stage 2 loaded cast LoRA even though Stage 1 used project recipe `room_cycles`, and retry fell back to cfg=1.0
        self.assertEqual(len(stage2_graphs), 2)
        g_json_first = json.dumps(stage2_graphs[0])
        self.assertIn("hero_still_v1.safetensors", g_json_first)
        ks_retry = next(v["inputs"] for v in stage2_graphs[1].values() if v.get("class_type") == "KSampler")
        self.assertEqual(float(ks_retry["cfg"]), 1.0)
        self.assertEqual(int(ks_retry["steps"]), 4)

        # (e) Double-void Stage-2 moves partial file into _void/ (never leaving half-rendered Stage-1 file in stills/)
        class _AlwaysVoidComfy(_FakeComfy):
            def fetch(self, res, dst, node="16"):
                if res["call"] == 1:
                    im1 = Image.new("RGB", (128, 128), (190, 120, 70))
                    ImageDraw.Draw(im1).rectangle((0, 0, 128, 32), fill=(150, 90, 50))
                    im1.save(dst)
                else:
                    Image.new("RGB", (256, 256), (0, 0, 0)).save(dst)
                return Path(dst)

        made_void, _ = still_ad.generate(p_run, _AlwaysVoidComfy(), u_run, "start", [2], out_stills)
        self.assertEqual(made_void, [])
        self.assertFalse((out_stills / "1.01_start_s2.png").exists())
        self.assertTrue((out_stills / "_void" / "1.01_start_s2.png").is_file())

        # (f) Live MCP calls on repaired wrappers: shot_set(expected_rev=...), note, claim, release, events(limit=...), review_inspect
        proc = subprocess.Popen(
            MCP_CMD,
            cwd=tempfile.gettempdir(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        try:
            def rpc(msg):
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline()) if "id" in msg else None

            rpc({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}},
            })
            rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
            sg = api.shot_get(p_run, "1.01")
            for idx, (tname, targs) in enumerate([
                ("shot_set", {"shot": "1.01", "key": "still.start", "value": "Updated warm room.", "expected_rev": sg["hash"], "project": str(self.tmp)}),
                ("claim", {"shot": "1.01", "note": "testing mcp", "project": str(self.tmp)}),
                ("release", {"shot": "1.01", "project": str(self.tmp)}),
                ("note", {"checkpoint": "C5", "scope": "shot:1.01", "text": "mcp note works", "project": str(self.tmp)}),
                ("events", {"since": 0, "limit": 5, "project": str(self.tmp)}),
                ("review_inspect", {"shot": "1.01", "project": str(self.tmp)}),
            ], start=10):
                resp = rpc({"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": {"name": tname, "arguments": targs}})
                self.assertFalse(resp["result"].get("isError"), f"MCP tool {tname} failed: {resp}")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream:
                    stream.close()

    def test_adr0008_recipe_owned_stages_refine_and_web_proposal_approval(self):
        """ADR 0008 (REQ-PIPE-011 / REQ-GOV-011):
        - Recipes declaring `subject_pass: false` bypass shot-level `still_subject_pass` in preflight and generate.
        - Unlocked `still_refine_from` + `shot_field` / `cast_ref` / `use_cast_loras` enables single-pass refinement.
        - Structured `propose(..., patch=...)` + IDE-agnostic localhost approval UI applies patches as `director (web)`,
          re-stamps C1/C4 locks automatically, refuses agent self-apply, and invalidates single-use tokens.
        """
        import json
        import re
        import urllib.parse
        import urllib.request
        from pathlib import Path
        from PIL import Image, ImageDraw
        from media_cooker import api, approval_web, gates, preflight
        from media_cooker.adapters import still as still_ad

        # Set up project with cast, back ref, board preview, candidate still, and locked still_subject_pass
        (self.tmp / "casting").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), (160, 110, 80)).save(self.tmp / "casting" / "hero_back.png")
        (self.tmp / "project.yaml").write_text(
            "name: ADR0008 Test\n"
            "kind: film\n"
            "working_size: [128, 128]\n"
            "cast:\n"
            "  hero:\n"
            "    trigger: h3ro woman,\n"
            "    tokens: {casual: c4sual,}\n"
            "    lora: hero_still_v1.safetensors\n"
            "    lora_strength: 0.55\n"
            "    references:\n"
            "      back: casting/hero_back.png\n"
            "    canon_back: Picture 2 is the back reference.\n"
            "    costumes_back:\n"
            "      casual: Loose cream woven shirt.\n", encoding="utf-8", newline="\n"
        )
        (self.tmp / "metaprompts").mkdir(parents=True, exist_ok=True)
        (self.tmp / "metaprompts" / "stills.yaml").write_text(
            "recipes:\n"
            "  two_stage:\n"
            "    workflow: qwen_edit_v1\n"
            "    lightning: true\n"
            "    steps: 4\n"
            "    cfg: 1.0\n"
            "    prompt_template: '{still}'\n", encoding="utf-8", newline="\n"
        )
        shot_dir = self.tmp / "shots" / "2.01"
        (shot_dir / "blocking").mkdir(parents=True, exist_ok=True)
        (shot_dir / "stills").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (128, 128), (180, 120, 70)).save(shot_dir / "blocking" / "2.01_start_preview.png")
        Image.new("L", (128, 128), 0).save(shot_dir / "blocking" / "2.01_start_matte.png")
        cand = shot_dir / "stills" / "2.01_start_s109.png"
        im_cand = Image.new("RGB", (128, 128), (190, 130, 85))
        ImageDraw.Draw(im_cand).rectangle((10, 10, 80, 80), fill=(90, 60, 40))
        im_cand.save(cand)
        (shot_dir / "shot.yaml").write_text(
            "id: '2.01'\n"
            "cast: [hero]\n"
            "costume: casual\n"
            "face_visible: false\n"
            "cast_ref: back\n"
            "still_recipe: two_stage\n"
            "still_subject_pass:\n"
            "  matte: shots/2.01/blocking/2.01_start_matte.png\n"
            "  lightning: true\n"
            "  steps: 4\n"
            "  cfg: 1.0\n"
            "still:\n"
            "  start: Warm evening room.\n", encoding="utf-8", newline="\n"
        )

        p = api.project(self.tmp)
        api.autopilot(p, True, by="director")
        api.approve(p, "C1", "project", "lock c1", verdict="approved", by="director")
        api.approve(p, "C2", "project", "lock c2", verdict="approved", by="director")
        api.approve(p, "C3", "cast:hero", "lock c3", verdict="approved", by="director")
        api.approve(p, "C4", "shot:2.01", "lock c4", files=["shots/2.01/blocking/2.01_start_preview.png"], verdict="approved", by="director")

        try:
            # (a) Agent proposes adding `still_refine` recipe + disabling locked still_subject_pass
            refine_spec = {
                "workflow": "qwen_edit_v1",
                "lightning": True,
                "steps": 4,
                "cfg": 1.0,
                "denoise": 0.65,
                "subject_pass": False,
                "use_cast_loras": True,
                "max_images": 2,
                "images": [
                    {"role": "shot_field", "field": "still_refine_from"},
                    {"role": "cast_ref"},
                ],
                "prompt_template": "{triggers} Refine Picture 1 using Picture 2. {canon} {still}",
            }
            prop = api.propose(
                p, "recipe", "Add single-pass still_refine recipe and disable Stage-2 matte pass on 2.01",
                target="metaprompts/stills.yaml", shot="2.01",
                patch={
                    "recipe": {"name": "still_refine", "spec": refine_spec},
                    "shot_set": {"shot": "2.01", "key": "still_subject_pass.enabled", "value": False},
                },
                with_approval_url=True, by="agent:mcp",
            )
            self.assertIn("approval_url", prop)
            self.assertIn("http://127.0.0.1:", prop["approval_url"])
            self.assertIn("cli_command", prop)

            # (b) Agent cannot self-apply the proposal
            with self.assertRaises(api.ClaimError):
                api.proposal_apply(p, prop["id"], by="agent:mcp")

            # (c) Human director approves via the IDE-agnostic localhost approval UI
            with urllib.request.urlopen(prop["approval_url"], timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                page = resp.read().decode("utf-8")
            self.assertIn(prop["id"], page)
            self.assertIn("still_refine", page)
            m_csrf = re.search(r'name="csrf"\s+value="([^"]+)"', page)
            m_tok = re.search(r'name="token"\s+value="([^"]+)"', page)
            self.assertTrue(m_csrf and m_tok)

            form = urllib.parse.urlencode({
                "token": m_tok.group(1),
                "csrf": m_csrf.group(1),
                "action": "approve",
                "note": "approved via localhost UI",
            }).encode("utf-8")
            post_url = prop["approval_url"].split("?", 1)[0]
            req = urllib.request.Request(post_url, data=form, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp2:
                self.assertEqual(resp2.status, 200)
                done_html = resp2.read().decode("utf-8")
            self.assertIn("Approved", done_html)

            # Token must be invalidated after one use
            with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                urllib.request.urlopen(prop["approval_url"], timeout=5)
            self.assertEqual(ctx_err.exception.code, 403)

            # C1 baseline and C4 shot_locked must both remain approved (auto re-stamped)
            p2 = api.project(self.tmp)
            u2 = api.units_for(p2, "2.01")[0]
            self.assertEqual(gates.state(p2, "C1").status, "approved")
            self.assertEqual(gates.state(p2, "C4", u2).status, "approved")

            # (d) Agent switches to `still_refine` + sets unlocked `still_refine_from` via shot_set
            api.shot_set(p2, "2.01", "still_recipe", "still_refine", by="agent:mcp")
            api.shot_set(p2, "2.01", "still_refine_from", "shots/2.01/stills/2.01_start_s109.png", by="agent:mcp")
            p3 = api.project(self.tmp)
            u3 = api.units_for(p3, "2.01")[0]
            # Even if still_subject_pass were still enabled, recipe subject_pass: false disables it
            u3.data["still_subject_pass"].pop("enabled", None)
            pf = preflight.check(p3, "2.01")
            self.assertTrue(pf["ok"], f"preflight failed: {pf['errors']}")
            st_pf = pf["units"][0]["stills"][0]
            self.assertEqual(st_pf["route"], "recipe:still_refine")
            self.assertIsNone(st_pf["subject_pass"])
            self.assertEqual([x["path"] for x in st_pf["pictures"]], [
                "shots/2.01/stills/2.01_start_s109.png",
                "casting/hero_back.png",
            ])

            # (e) still.generate runs exactly ONE ComfyUI pass with cast LoRA loaded and NO Stage-2 paste
            ran_graphs = []
            staged_files = []

            class _FakeRefineComfy:
                def free(self, unload=False):
                    pass

                def stage(self, src, name):
                    staged_files.append((Path(src).name, name))
                    return name

                def run(self, g):
                    ran_graphs.append(g)
                    return {"call": len(ran_graphs)}

                def fetch(self, res, dst, node="16"):
                    im_out = Image.new("RGB", (128, 128), (185, 135, 90))
                    ImageDraw.Draw(im_out).rectangle((0, 0, 64, 64), fill=(110, 75, 45))
                    im_out.save(dst)
                    return Path(dst)

            made, prompt_used = still_ad.generate(p3, _FakeRefineComfy(), u3, "start", [110], shot_dir / "stills")
            self.assertEqual(len(made), 1)
            self.assertEqual(len(ran_graphs), 1, "subject_pass: false must skip Stage-2 matte pass")
            self.assertIn("hero_still_v1.safetensors", json.dumps(ran_graphs[0]))
            self.assertIn("h3ro woman,", prompt_used)
            self.assertEqual([s[0] for s in staged_files[:2]], ["2.01_start_s109.png", "hero_back.png"])

            # (f) ADR 0009: void does not increment hold_streak, proposal apply auto-clears hold_streak,
            # and one-click decision approval_url records director (web) and unlocks the shot
            from media_cooker import guards, proposals
            guards.record_run(p3, [u3], "stills", held=True)
            guards.record_run(p3, [u3], "stills", held=False, voided=True)
            rs = json.loads(guards._run_state_path(p3).read_text(encoding="utf-8"))
            self.assertEqual(rs[f"stills:{u3.id}"]["hold_streak"], 1, "transient void must not increment hold_streak")

            # Push streak to HOLD_STREAK_LIMIT, then clear via web decision approval_url
            guards._run_state_path(p3).write_text(json.dumps({
                f"stills:{u3.id}": {"time": 9999999999.0, "held": True, "hold_streak": guards.HOLD_STREAK_LIMIT}
            }), encoding="utf-8", newline="\n")
            self.assertTrue(proposals.retrospective_status(p3, u3, "stills")["retrospective_required"])

            dec_req = api.request_approval(
                p3, "C5", f"shot:{u3.id}",
                verdict="note",
                note="Unlock C5 for collar probe",
                summary="Clear hold streak on 2.01",
            )
            self.assertIn("/decision/dec-", dec_req["approval_url"])
            dec_page = urllib.request.urlopen(dec_req["approval_url"]).read().decode()
            self.assertIn("Approve &amp; Unlock", dec_page)
            m_tok = re.search(r'name="token" value="([^"]+)"', dec_page)
            m_csrf = re.search(r'name="csrf" value="([^"]+)"', dec_page)
            self.assertIsNotNone(m_tok)
            self.assertIsNotNone(m_csrf)
            dec_post_url = dec_req["approval_url"].split("?", 1)[0]
            dec_form = urllib.parse.urlencode({
                "token": m_tok.group(1),
                "csrf": m_csrf.group(1),
                "action": "confirm",
                "note": "Unlocked in browser",
            }).encode()
            dec_resp = urllib.request.urlopen(urllib.request.Request(dec_post_url, data=dec_form, method="POST")).read().decode()
            self.assertIn("Recorded C5 (note)", dec_resp)
            self.assertFalse(proposals.retrospective_status(p3, u3, "stills")["retrospective_required"])
        finally:
            approval_web.stop_server()

    def test_adr0009_review_inspect_c7_conform_refine_taste_and_fp8_fallback(self):
        """ADR 0009 harness pass:
        (a) api.review_inspect surfaces agent_review_requests (items + required_schema + instructions) for C5 and C7;
        (b) still_refine_from satisfies require_still_refs_or_prompt_groups taste checks when still_refs is empty;
        (c) api.submit(kind='conform') copies C7-approved take to edit/<unit>.mp4;
        (d) Stage-1 blank fp8 output automatically retries with 4-step Lightning (cfg=1.0).
        """
        import json
        from PIL import Image
        from media_cooker import api, review, shots
        from media_cooker.adapters import still as still_ad

        # Set up shot 2.01 with a taste theme requiring still_refs, but using still_refine_from
        (self.tmp / "metaprompts").mkdir(exist_ok=True)
        (self.tmp / "metaprompts" / "review.yaml").write_text(
            "taste_themes:\n"
            "  arch:\n"
            "    keywords: [bronze arch]\n"
            "    require_still_refs_or_prompt_groups:\n"
            "      - [twin bronze]\n"
            "    fail_note: need arch ref\n", encoding="utf-8", newline="\n"
        )
        sdir = self.tmp / "shots" / "2.01"
        (sdir / "blocking").mkdir(parents=True, exist_ok=True)
        (sdir / "stills").mkdir(parents=True, exist_ok=True)
        (sdir / "takes").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), (100, 90, 80)).save(sdir / "blocking" / "2.01_start_preview.png")
        Image.new("RGB", (64, 64), (140, 120, 100)).save(sdir / "stills" / "2.01_start_s1.png")
        Image.new("RGB", (64, 64), (150, 110, 95)).save(sdir / "stills" / "2.01_start_s2.png")
        (sdir / "shot.yaml").write_text(
            "id: '2.01'\n"
            "cast: []\n"
            "face_visible: false\n"
            "framing: 'MS of bronze arch in studio.'\n"
            "still_refine_from: shots/2.01/stills/2.01_start_s1.png\n"
            "still_refs: []\n"
            "still:\n"
            "  start: 'Flatten collar only; leave everything else unchanged.'\n"
            "take:\n"
            "  start: shots/2.01/stills/2.01_start_s2.png\n"
            "  prompt: 'Static camera rack focus.'\n", encoding="utf-8", newline="\n"
        )
        p = api.project(self.tmp)
        api.approve(p, "C4", "shot:2.01", "board ok", files=["shots/2.01/blocking/2.01_start_preview.png"], by="director")

        # (b) still_refine_from satisfies taste check even with empty still_refs
        u = shots.load(p)[0]
        taste_findings = review._check_taste_card(u, {"arch"}, project=p)
        self.assertFalse(any(f.get("blocks_present") for f in taste_findings))

        # (a) review_inspect returns items, required_schema, and instructions from agent_review_requests
        pkt = api.review_inspect(p, "2.01")
        self.assertEqual(pkt["stage"], "C5")
        self.assertTrue(len(pkt["items"]) >= 1, "review_inspect must surface agent_review_requests as items")
        self.assertIn("required_schema", pkt["items"][0])
        self.assertIsInstance(pkt["instructions"], str)
        self.assertIn("required_schema", pkt["instructions"])

        # Also test C7 cached agent_review_requests inspection + submit(kind='conform')
        take_file = sdir / "takes" / "2.01_s1.mp4"
        take_file.write_bytes(b"FAKE-MP4-BYTES")
        rev_path = self.tmp / ".media-cooker" / "reviews" / "2.01.json"
        rev_path.parent.mkdir(parents=True, exist_ok=True)
        rev_path.write_text(json.dumps({
            "shot": "2.01",
            "stage": "C7",
            "may_present": False,
            "action": "inspect_required",
            "candidates": [{"file": "shots/2.01/takes/2.01_s1.mp4", "status": "awaiting_agent_review", "issues": []}],
            "agent_review_requests": [{
                "file": "shots/2.01/takes/2.01_s1.mp4",
                "stage": "C7",
                "images": [{"role": "take_strip", "path": ".media-cooker/reviews/_inspect/2.01/2.01_s1_strip.png"}],
                "required_schema": {
                    "file": "shots/2.01/takes/2.01_s1.mp4",
                    "continuity_ok": True,
                    "motion_camera_ok": True,
                    "anatomy_quality_ok": True,
                    "fit_to_show": True,
                },
            }],
        }), encoding="utf-8", newline="\n")
        pkt_c7 = api.review_inspect(p, "2.01")
        self.assertEqual(pkt_c7["stage"], "C7")
        self.assertEqual(len(pkt_c7["items"]), 1)
        self.assertIn("motion_camera_ok", pkt_c7["items"][0]["required_schema"])
        self.assertTrue(pkt_c7["instructions"])

        # (c) conform via api.submit(kind='conform') copies C7-approved take to edit/2.01.mp4
        api.approve(p, "C5", "shot:2.01", "still ok", files=["shots/2.01/stills/2.01_start_s2.png"], by="director")
        api.approve(p, "C6", "shot:2.01", "book ok", by="director")
        api.approve(p, "C7", "shot:2.01", "take ok", files=["shots/2.01/takes/2.01_s1.mp4"], by="director")
        conf = api.submit(p, "conform", "2.01", by="agent:mcp")
        self.assertEqual(conf["status"], "done")
        self.assertEqual(conf["results"][0]["status"], "conformed")
        self.assertEqual((sdir / "edit" / "2.01.mp4").read_bytes(), b"FAKE-MP4-BYTES")

        # (d) Stage-1 blank fp8 output automatically retries with 4-step Lightning (cfg=1.0)
        (sdir / "shot.yaml").write_text(
            "id: '2.01'\ncast: []\nface_visible: false\nstill_lightning: false\nstill_steps: 20\nstill_cfg: 3.0\n"
            "still:\n  start: 'Warm studio room.'\n", encoding="utf-8", newline="\n"
        )
        p_fp8 = api.project(self.tmp)
        u_fp8 = shots.load(p_fp8)[0]
        seen_graphs = []
        fetch_calls = {"n": 0}

        class _Fp8FakeComfy:
            def free(self, unload=False):
                pass
            def stage(self, src, name):
                return name
            def run(self, g):
                seen_graphs.append(g)
                return {"ok": True}
            def fetch(self, _res, dst, node="16"):
                fetch_calls["n"] += 1
                # First call returns pure black (fp8 NaN), retry returns colorful non-blank image
                if fetch_calls["n"] == 1:
                    Image.new("RGB", (64, 64), (0, 0, 0)).save(dst)
                else:
                    im = Image.new("RGB", (64, 64), (120, 90, 70))
                    im.putpixel((10, 10), (240, 210, 180))
                    im.save(dst)
                return dst

        made, _ = still_ad.generate(p_fp8, _Fp8FakeComfy(), u_fp8, "start", [77], sdir / "stills")
        self.assertEqual(len(made), 1)
        self.assertEqual(len(seen_graphs), 2, "must auto-retry once on Stage-1 blank output")
        self.assertEqual(seen_graphs[0]["14"]["inputs"]["steps"], 20)
        self.assertEqual(seen_graphs[1]["14"]["inputs"]["steps"], 4)
        self.assertEqual(seen_graphs[1]["14"]["inputs"]["cfg"], 1.0)

    def test_mcp_tools_declare_explicit_tool_annotations(self):
        import asyncio
        from media_cooker import mcp_server

        srv = mcp_server.build_server(self.tmp)
        tools = asyncio.run(srv.list_tools())
        by_name = {t.name: t for t in tools}
        self.assertGreaterEqual(len(by_name), 28)

        expected_ro = {
            "skill_list", "skill_get", "status", "shot_get", "media", "view",
            "inspect_crop", "job", "jobs", "preflight", "proposals",
            "review_inspect", "events", "wait_approval",
        }
        for name, tool in by_name.items():
            ann = tool.annotations
            self.assertIsNotNone(ann, f"MCP tool {name!r} is missing ToolAnnotations")
            dumped = ann.model_dump(by_alias=True, exclude_none=True)
            self.assertIs(dumped.get("destructiveHint"), False, f"{name}: destructiveHint must be False")
            self.assertIs(dumped.get("openWorldHint"), False, f"{name}: openWorldHint must be False")
            self.assertTrue(dumped.get("title"), f"{name}: title must be set")
            if name in expected_ro:
                self.assertIs(dumped.get("readOnlyHint"), True, f"{name}: readOnlyHint must be True")
                self.assertIs(dumped.get("idempotentHint"), True, f"{name}: idempotentHint must be True")
            else:
                self.assertIs(dumped.get("readOnlyHint"), False, f"{name}: readOnlyHint must be False")


    def test_mcp_decide_multi_file_and_structured_errors(self):
        import asyncio
        import json
        from media_cooker import api, mcp_server

        p = api.project(self.tmp)
        api.autopilot(p, True, by="director")
        s1 = self.tmp / "shots" / "1.01" / "stills" / "1.01_start_s1.png"
        s2 = self.tmp / "shots" / "1.01" / "stills" / "1.01_end_s1.png"
        s1.parent.mkdir(parents=True, exist_ok=True)
        s1.write_bytes(b"png1")
        s2.write_bytes(b"png2")

        srv = mcp_server.build_server(self.tmp)

        def _decode(res):
            if hasattr(res, "content") and res.content and hasattr(res.content[0], "text"):
                return json.loads(res.content[0].text)
            if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
                return res[1]
            if isinstance(res, list) and res and hasattr(res[0], "text"):
                return json.loads(res[0].text)
            if isinstance(res, dict):
                return res
            raise AssertionError(f"Unexpected MCP call_tool return: {type(res)} {res!r}")

        async def _run():
            ok_raw = await srv.call_tool(
                "decide",
                {
                    "checkpoint": "C5",
                    "scope": "shot:1.01",
                    "verdict": "approved",
                    "files": ["shots/1.01/stills/1.01_start_s1.png", "shots/1.01/stills/1.01_end_s1.png"],
                    "note": "Director approved start + end stills",
                },
            )
            err_raw = await srv.call_tool(
                "shot_get",
                {"shot": "99.99"},
            )
            return _decode(ok_raw), _decode(err_raw)

        ok_res, err_res = asyncio.run(_run())
        self.assertEqual(ok_res.get("verdict"), "approved")
        self.assertEqual(
            list((ok_res.get("files") or {}).keys()),
            ["shots/1.01/stills/1.01_start_s1.png", "shots/1.01/stills/1.01_end_s1.png"],
        )
        self.assertEqual(err_res.get("status"), "error")
        self.assertEqual(err_res.get("tool"), "shot_get")
        self.assertIn("99.99", err_res.get("error", ""))

    def test_plate_theme_skips_preserve_only_when_id_pass_proves_off_camera(self):
        from PIL import Image
        from media_cooker import api, review, shots

        p = api.project(self.tmp)
        shot_dir = self.tmp / "shots" / "1.01"
        shot_dir.mkdir(parents=True, exist_ok=True)
        (shot_dir / "shot.yaml").write_text("id: '1.01'\nroute: i2v\nstill:\n  start: test\n", encoding="utf-8", newline="\n")
        u = shots.load(p)[0]
        id_path = u.folder / "blocking" / f"{u.id}_start_id.png"
        id_path.parent.mkdir(parents=True, exist_ok=True)
        if id_path.exists():
            id_path.unlink()

        # 1. Missing ID pass -> still fails closed with taste_plate_needs_preserve
        f_missing = review._check_preserve_source(p, u, {"plate"})
        self.assertTrue(any(f["id"] == "taste_plate_needs_preserve" for f in f_missing))

        # 2. ID pass with >=64 green pixels -> still fails closed
        im_on = Image.new("RGB", (64, 64), (0, 0, 0))
        for x in range(16):
            for y in range(16):
                im_on.putpixel((x, y), (0, 255, 0))
        im_on.save(id_path)
        f_on = review._check_preserve_source(p, u, {"plate"})
        self.assertTrue(any(f["id"] == "taste_plate_needs_preserve" for f in f_on))

        # 3. ID pass with 0 green pixels -> plate is proven off-camera, skip preserve
        Image.new("RGB", (64, 64), (0, 0, 0)).save(id_path)
        f_off = review._check_preserve_source(p, u, {"plate"})
        self.assertEqual(f_off, [])
        self.assertTrue(review._plate_absent_in_id_passes(p, u, "start"))

    def test_stale_matte_refused_and_face_compare_strip_emitted(self):
        import os
        from unittest.mock import patch
        from PIL import Image
        from media_cooker import api, review, shots, stills

        p = api.project(self.tmp)
        cast_dir = self.tmp / "casting" / "locked"
        cast_dir.mkdir(parents=True, exist_ok=True)
        anchor = cast_dir / "hero_anchor.png"
        Image.new("RGB", (256, 256), (120, 90, 70)).save(anchor)
        (self.tmp / "project.yaml").write_text(
            "name: Test\n"
            "cast:\n"
            "  hero:\n"
            "    references: [casting/locked/hero_anchor.png]\n", encoding="utf-8", newline="\n"
        )
        p = api.project(self.tmp)

        shot_dir = self.tmp / "shots" / "1.01"
        blk = shot_dir / "blocking"
        st_dir = shot_dir / "stills"
        blk.mkdir(parents=True, exist_ok=True)
        st_dir.mkdir(parents=True, exist_ok=True)
        (shot_dir / "shot.yaml").write_text(
            "id: '1.01'\n"
            "cast: [hero]\n"
            "face_visible: true\n"
            "route: i2v\n"
            "camera: {pos: [0, 5, 1.4], target: [0, 0, 1.4]}\n"
            "still:\n"
            "  start: 'Medium shot of hero.'\n", encoding="utf-8", newline="\n"
        )
        u = shots.load(p)[0]

        preview = blk / "1.01_start_preview.png"
        matte = blk / "1.01_start_matte.png"
        cand = st_dir / "1.01_start_s1.png"
        Image.new("RGB", (320, 180), (40, 40, 50)).save(preview)
        Image.new("RGB", (320, 180), (50, 45, 55)).save(cand)
        m_im = Image.new("L", (320, 180), 0)
        for x in range(200, 280):
            for y in range(20, 160):
                m_im.putpixel((x, y), 255)
        m_im.save(matte)

        # 1. Stale matte (older than preview by > 2s) is refused by _subject_box_px
        now = preview.stat().st_mtime
        os.utime(matte, (now - 60, now - 60))
        self.assertIsNone(review._subject_box_px(u, (320, 180), "start"))

        # 2. _ensure_blocking detects stale matte and re-renders matte
        rendered = []
        with patch("media_cooker.blocking.render", side_effect=lambda proj, units, passes=(), force=False: rendered.append(tuple(passes))):
            stills._ensure_blocking(p, u, "start")
        self.assertEqual(rendered, [("matte",)])

        # 3. Fresh matte yields subject_box and emits both subject_compare and face_compare
        os.utime(matte, (now + 5, now + 5))
        box = review._subject_box_px(u, (320, 180), "start")
        self.assertIsNotNone(box)
        item = review._build_still_inspection_packet(p, u, preview, cand, state="start", preserve_id=None, ref_path=None, rules=[], open_notes=[])
        roles = [im["role"] for im in item["images"]]
        self.assertIn("subject_compare", roles)
        self.assertIn("face_compare", roles)
        self.assertIn("face_compare", item["required_schema"]["character_likeness_note"])



    def test_approval_web_wait_for_resolution_and_event_notification(self):
        """prop-a5f86da3: clicking Approve/Reject on localhost approval_web wakes live waiters, fires listeners, and emits approval_resolved."""
        import json
        import re
        import threading
        import time
        import urllib.parse
        import urllib.request
        from media_cooker import api, approval_web
        from media_cooker.project import Project

        proj = Project(self.tmp)
        approval_web.stop_server()
        received_events = []
        approval_web.register_listener(received_events.append)
        try:
            # 1. Decision approval wake-up
            req = api.request_approval(
                proj, "C5", "shot:1.01",
                verdict="note", note="unblock probe", summary="Unblock 1.01 C5",
            )
            dec_id = req["decision_id"]
            self.assertTrue(dec_id.startswith("dec-"))
            url = req["approval_url"]

            waiter_out = {}
            def _wait():
                t0 = time.monotonic()
                waiter_out["res"] = api.wait_approval(proj, dec_id, wait_sec=5.0)
                waiter_out["elapsed"] = time.monotonic() - t0

            th = threading.Thread(target=_wait, daemon=True)
            th.start()
            time.sleep(0.08)

            # GET decision page to fetch CSRF nonce
            html_get = urllib.request.urlopen(url, timeout=5).read().decode("utf-8")
            m_csrf = re.search(r'name="csrf" value="([^"]+)"', html_get)
            m_tok = re.search(r'name="token" value="([^"]+)"', html_get)
            self.assertIsNotNone(m_csrf)
            self.assertIsNotNone(m_tok)
            post_url = url.split("?", 1)[0]
            body = urllib.parse.urlencode({
                "token": m_tok.group(1),
                "csrf": m_csrf.group(1),
                "action": "confirm",
                "note": "director clicked confirm",
            }).encode("utf-8")
            html_post = urllib.request.urlopen(
                urllib.request.Request(post_url, data=body, method="POST"),
                timeout=5,
            ).read().decode("utf-8")
            th.join(timeout=3.0)

            self.assertIn("Steering agent automatically notified", html_post)
            res = waiter_out.get("res") or {}
            self.assertEqual(res.get("status"), "resolved")
            self.assertEqual(res.get("kind"), "decision")
            self.assertEqual(res.get("id"), dec_id)
            self.assertEqual(res.get("action"), "confirm")
            self.assertLess(waiter_out.get("elapsed", 99.0), 2.5)
            self.assertTrue(any(e.get("id") == dec_id for e in received_events))

            # Verify approval_resolved event written to events.jsonl
            ev_path = self.tmp / ".media-cooker" / "events.jsonl"
            ev_lines = [json.loads(line) for line in ev_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            resolved_evs = [e for e in ev_lines if e.get("kind") == "approval_resolved" and e.get("id") == dec_id]
            self.assertTrue(resolved_evs, "expected approval_resolved event in events.jsonl")

            # 2. Proposal approval wake-up
            prop = api.propose(proj, "primitive", "Test auto-notify proposal", with_approval_url=True)
            prop_id = prop["id"]
            prop_url = prop["approval_url"]
            prop_out = {}
            def _wait_prop():
                prop_out["res"] = api.wait_approval(proj, prop_id, wait_sec=5.0)
            th2 = threading.Thread(target=_wait_prop, daemon=True)
            th2.start()
            time.sleep(0.08)

            p_html = urllib.request.urlopen(prop_url, timeout=5).read().decode("utf-8")
            pm_csrf = re.search(r'name="csrf" value="([^"]+)"', p_html)
            pm_tok = re.search(r'name="token" value="([^"]+)"', p_html)
            p_post_url = prop_url.split("?", 1)[0]
            p_body = urllib.parse.urlencode({
                "token": pm_tok.group(1),
                "csrf": pm_csrf.group(1),
                "action": "approve",
                "note": "looks good",
            }).encode("utf-8")
            p_post_html = urllib.request.urlopen(
                urllib.request.Request(p_post_url, data=p_body, method="POST"),
                timeout=5,
            ).read().decode("utf-8")
            th2.join(timeout=3.0)

            self.assertIn("Steering agent automatically notified", p_post_html)
            self.assertEqual((prop_out.get("res") or {}).get("status"), "resolved")
            self.assertEqual((prop_out.get("res") or {}).get("id"), prop_id)
            self.assertEqual((prop_out.get("res") or {}).get("resolution"), "accepted")
        finally:
            approval_web.unregister_listener(received_events.append)
            approval_web.stop_server()


    def test_adr0010_decoupled_identity_costume_face_detail_guard_and_scoped_taste(self):
        """ADR 0010 (REQ-PIPE-012 / REQ-REV-010):
        1. Recipes expose decoupled identity vs. costume trigger/canon slots in still.py and preflight.py.
        2. Project recipes default face_detail to False (explicit opt-in), and face_detail rejects halo shifts.
        3. review._taste_themes(shot=...) ignores sibling-shot back/plate notes from the same act.
        """
        from unittest import mock
        from PIL import Image
        from media_cooker import preflight, review
        from media_cooker.adapters import still as still_ad

        # 1. Decoupled identity vs. costume slots + face_detail opt-in default on recipes
        (self.tmp / "project.yaml").write_text(
            "name: adr0010_demo\n"
            "working_size: [640, 360]\n"
            "cast:\n"
            "  hero:\n"
            "    trigger: h3ro woman\n"
            "    tokens:\n"
            "      casual: c4sual_full_buttons\n"
            "    canon: short natural coils, warm brown skin\n"
            "    costumes:\n"
            "      casual: white shirt with full buttoned placket\n"
            "    references:\n"
            "      default: casting/hero.png\n",
            encoding="utf-8",
        )
        (self.tmp / "casting").mkdir(exist_ok=True)
        Image.new("RGB", (64, 64), (120, 90, 70)).save(self.tmp / "casting" / "hero.png")
        (self.tmp / "metaprompts").mkdir(exist_ok=True)
        (self.tmp / "metaprompts" / "stills.yaml").write_text(
            "recipes:\n"
            "  id_only:\n"
            "    workflow: qwen_edit_v1\n"
            "    steps: 4\n"
            "    cfg: 1.0\n"
            "    lightning: true\n"
            "    images:\n"
            "      - role: blocking\n"
            "        pass: preview\n"
            "      - role: cast_ref\n"
            "    prompt_template: '{identity_triggers}, {identity_canon}. {still}'\n",
            encoding="utf-8",
        )
        shot_dir = self.tmp / "shots" / "1.04"
        (shot_dir / "blocking").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), (90, 90, 90)).save(shot_dir / "blocking" / "1.04_start_preview.png")
        (shot_dir / "shot.yaml").write_text(
            "id: '1.04'\n"
            "cast: [hero]\n"
            "costume: casual\n"
            "still_recipe: id_only\n"
            "still:\n"
            "  start: Two-button upper half-placket only.\n",
            encoding="utf-8",
        )
        p = project.Project(self.tmp)
        u = [x for x in shots.load(p) if x.id == "1.04"][0]

        class _FakeComfy:
            def stage(self, path, name):
                return name

        faceless_called = []
        with mock.patch("media_cooker.adapters.still.faceless_render", side_effect=lambda pr, src, m: (faceless_called.append(src), src)[1]):
            _, prompt, params = still_ad._prepare_project_recipe(
                p, _FakeComfy(), u, "start", shot_dir / "blocking" / "1.04_start_preview.png",
                "id_only",
                metaprompts.load_stills_config(p)["recipes"]["id_only"],
            )
        self.assertEqual(len(faceless_called), 1)
        self.assertIn("h3ro woman", prompt)
        self.assertIn("short natural coils", prompt)
        self.assertNotIn("c4sual_full_buttons", prompt)
        self.assertNotIn("full buttoned placket", prompt)
        self.assertFalse(params["face_detail"])

        pf = preflight.check(p, "1.04")
        pf_prompt = pf["units"][0]["stills"][0]["prompt"]
        self.assertIn("h3ro woman", pf_prompt)
        self.assertNotIn("c4sual_full_buttons", pf_prompt)
        self.assertNotIn("full buttoned placket", pf_prompt)

        # 2. face_detail halo guard rejects overwrites with strong outer-band colour shift
        still_img = shot_dir / "stills" / "1.04_start_s1.png"
        still_img.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (512, 512), (40, 35, 30)).save(still_img)
        orig_bytes = still_img.read_bytes()

        class _HaloComfy:
            def stage(self, path, name):
                return name
            def free(self):
                pass
            def run(self, graph):
                return {"ok": True}
            def fetch(self, res, dst, node="16"):
                # Warm face in center, bright blue wall halo in outer band (exact s23 failure mode)
                from PIL import ImageDraw
                im_h = Image.new("RGB", (256, 256), (40, 120, 240))
                ImageDraw.Draw(im_h).ellipse((96, 96, 160, 160), fill=(110, 80, 60))
                im_h.save(dst)
                return dst

        with mock.patch("media_cooker.faces.check") as m_faces, \
             mock.patch("media_cooker.recipes.build", return_value={}):
            m_faces.side_effect = [
                {str(still_img.resolve()): {"bbox": [180, 140, 320, 280], "sim": 0.25, "yaw": 30.0}},
                {str((self.tmp / ".media-cooker/tmp/1.04_start_s1_fp.png").resolve()): {"bbox": [180, 140, 320, 280], "sim": 0.85, "yaw": 30.0}},
            ]
            still_ad.face_detail(
                p, _HaloComfy(), still_img, self.tmp / "casting" / "hero.png", [], 1, "test",
                size=256, face_only=True, max_edge_shift=20.0,
            )
        self.assertEqual(still_img.read_bytes(), orig_bytes)
        self.assertFalse(still_img.with_name("1.04_start_s1_prefp.png").exists())

        # 3. _taste_themes scoped to target shot ignores sibling-shot back/plate notes
        mem = [
            {"source": "card", "unit": "1.04", "field": "still.start", "text": "Three-quarter front medium shot by sofa. The camera does not move."},
            {"source": "decisions", "verdict": "note", "scope": "shot:1.04", "text": "Director feedback on 1.04: warm lighting worked."},
            {"source": "decisions", "verdict": "rejected", "scope": "shot:1.01", "text": "back to camera only, face_visible false"},
            {"source": "decisions", "verdict": "note", "scope": "shot:1.07", "text": "locked plate photograph must use still_preserve"},
            {"source": "decisions", "verdict": "note", "scope": "project", "text": "never look like 3d blender board"},
        ]
        themes_104 = review._taste_themes(mem, project=p, shot="1.04")
        self.assertNotIn("back", themes_104)
        self.assertNotIn("plate", themes_104)
        self.assertIn("photoreal", themes_104)
        themes_101 = review._taste_themes(mem, project=p, shot="1.01")
        self.assertIn("back", themes_101)
        self.assertNotIn("plate", themes_101)

        # 4. preflight surfaces C5-approved same-cast/costume still_refs automatically
        s106_dir = self.tmp / "shots" / "1.06"
        (s106_dir / "stills").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), (140, 100, 70)).save(s106_dir / "stills" / "1.06_start_s3.png")
        (s106_dir / "shot.yaml").write_text(
            "id: '1.06'\ncast: [hero]\ncostume: casual\nstill:\n  start: Medium shot.\n",
            encoding="utf-8",
        )
        decisions.append(p, "C5", "shot:1.06", "approved", "canon still", by="director", files=["shots/1.06/stills/1.06_start_s3.png"])
        pf2 = preflight.check(p, "1.04")
        self.assertIn("shots/1.06/stills/1.06_start_s3.png", pf2["units"][0]["stills"][0]["suggested_still_refs"])

    def test_adr0011_togglable_auto_reroll_max_two_and_escalation(self):
        """ADR 0011 / REQ-REV-011: director-togglable auto_reroll allows max 2 targeted re-rolls
        across boards (C4), stills (C5), and takes (C7), escalating only after both re-rolls fail
        (or immediately when toggled off)."""
        import tempfile
        from media_cooker import gates, guards
        from media_cooker.runtime import ClaimError

        with tempfile.TemporaryDirectory(prefix="cooker_adr0011_") as td:
            root = Path(td)
            (root / "project.yaml").write_text(
                "name: AutoRerollTest\nfps: 24\ncast:\n  hero: {}\n", encoding="utf-8", newline="\n"
            )
            shot_dir = root / "shots" / "1.01"
            (shot_dir / "blocking").mkdir(parents=True)
            (shot_dir / "stills").mkdir(parents=True)
            (shot_dir / "takes").mkdir(parents=True)
            (shot_dir / "shot.yaml").write_text(
                "id: '1.01'\ncast: [hero]\nroute: i2v\nduration: 2\n"
                "camera: {pos: [0, 0, 1], target: [0, 1, 1], lens_mm: 35}\n"
                "still:\n  start: initial prompt\n"
                "take:\n  start: shots/1.01/stills/1.01_start_s1.png\n  prompt: move\n  seeds: [1]\n", encoding="utf-8", newline="\n"
            )
            p = project.Project(root)
            u = shots.load(p)[0]

            # Default ON and surfaced in status
            s = api.status(p)
            self.assertTrue(s["auto_reroll"])
            self.assertEqual(s["auto_reroll_max"], 2)
            self.assertEqual(guards.AUTO_REROLL_MAX, 2)
            self.assertEqual(guards.HOLD_STREAK_LIMIT, 3)

            # Director-only toggle
            with self.assertRaises(ClaimError):
                api.auto_reroll(p, False, by="agent:mcp")
            self.assertFalse(api.auto_reroll(p, False, by="director"))
            self.assertFalse(api.status(p)["auto_reroll"])

            # When OFF: first hold immediately flags present_failure_to_director and blocks retry
            for kind in ("block", "stills", "takes"):
                guards.record_run(p, [u], kind, held=True)
                ar = guards.reroll_status(p, u, kind)
                self.assertFalse(ar["enabled"])
                self.assertFalse(ar["should_reroll"])
                self.assertEqual(ar["remaining"], 0)
                self.assertTrue(ar["present_failure_to_director"])
                (u.folder / "shot.yaml").write_text((u.folder / "shot.yaml").read_text(encoding="utf-8") + f"# off-{kind}\n", encoding="utf-8", newline="\n")
                u = shots.load(p)[0]
                with self.assertRaisesRegex(gates.GateError, "auto-reroll is off"):
                    guards.rounds(p, [u], kind, [1] if kind != "block" else None)
            guards.clear_hold_streak(p, [u.id])

            # Turn ON: allows exactly 2 targeted re-rolls before escalating to director
            self.assertTrue(api.auto_reroll(p, True, by="director (studio)"))
            for kind in ("block", "stills", "takes"):
                # Initial run held -> 2 re-rolls remaining, do NOT present failure to director yet
                guards.record_run(p, [u], kind, held=True)
                ar1 = guards.reroll_status(p, u, kind)
                self.assertTrue(ar1["should_reroll"])
                self.assertEqual(ar1["used"], 0)
                self.assertEqual(ar1["remaining"], 2)
                self.assertFalse(ar1["present_failure_to_director"])

                # Targeted fix -> Re-roll 1 allowed
                (u.folder / "shot.yaml").write_text((u.folder / "shot.yaml").read_text(encoding="utf-8") + f"# fix1-{kind}\n", encoding="utf-8", newline="\n")
                u = shots.load(p)[0]
                guards.rounds(p, [u], kind, [2] if kind != "block" else None)

                # Re-roll 1 held -> 1 re-roll remaining, still do NOT present failure to director
                guards.record_run(p, [u], kind, held=True)
                ar2 = guards.reroll_status(p, u, kind)
                self.assertTrue(ar2["should_reroll"])
                self.assertEqual(ar2["used"], 1)
                self.assertEqual(ar2["remaining"], 1)
                self.assertFalse(ar2["present_failure_to_director"])

                # Targeted fix -> Re-roll 2 allowed
                (u.folder / "shot.yaml").write_text((u.folder / "shot.yaml").read_text(encoding="utf-8") + f"# fix2-{kind}\n", encoding="utf-8", newline="\n")
                u = shots.load(p)[0]
                guards.rounds(p, [u], kind, [3] if kind != "block" else None)

                # Re-roll 2 held -> 0 re-rolls remaining, NOW present failure to director & block further runs
                guards.record_run(p, [u], kind, held=True)
                ar3 = guards.reroll_status(p, u, kind)
                self.assertFalse(ar3["should_reroll"])
                self.assertEqual(ar3["used"], 2)
                self.assertEqual(ar3["remaining"], 0)
                self.assertTrue(ar3["present_failure_to_director"])
                (u.folder / "shot.yaml").write_text((u.folder / "shot.yaml").read_text(encoding="utf-8") + f"# fix3-{kind}\n", encoding="utf-8", newline="\n")
                u = shots.load(p)[0]
                with self.assertRaisesRegex(gates.GateError, "2 autonomous re-rolls exhausted"):
                    guards.rounds(p, [u], kind, [4] if kind != "block" else None)

        # Studio add-on exposes the Auto-reroll toggle operator
        studio_src = (Path(__file__).resolve().parents[1] / "blender/extensions/media_cooker/__init__.py").read_text(encoding="utf-8")
        self.assertIn("class COOKER_OT_auto_reroll", studio_src)
        self.assertIn("cooker.auto_reroll", studio_src)

if __name__ == "__main__":
    unittest.main()
