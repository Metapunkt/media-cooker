"""Director hand-off & manual override support: open → edit → save → resume.

Exposes the exact files backing each pipeline stage (Blender sets, hooks, shot cards, ComfyUI
workflows, prompt books, plates, edit timelines) so the human director can step out of the rails,
edit any artifact directly in Blender, ComfyUI, or an external editor, save, and resume cleanly.
"""
from __future__ import annotations

import copy
import json
import shutil
import time
from pathlib import Path

from . import shots


def _kind_for(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".blend":
        return "blend"
    if ext == ".json":
        return "workflow"
    if ext in (".yaml", ".yml"):
        return "yaml"
    if ext == ".py":
        return "python"
    if ext in (".md", ".txt", ".abc"):
        return "text"
    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        return "image"
    if ext in (".mp4", ".mov", ".mkv", ".webm"):
        return "video"
    if ext in (".wav", ".flac", ".mp3", ".ogg", ".mmp"):
        return "audio"
    return "file"


def workflow_paths(unit, kind: str) -> tuple[Path, Path]:
    """Return (workflow_json_path, sidecar_meta_path) for unit and kind ('still' | 'take')."""
    if kind not in ("still", "take"):
        raise ValueError(f"workflow kind must be 'still' or 'take', got {kind!r}")
    wf_dir = unit.folder / "workflows"
    return wf_dir / f"{unit.id}_{kind}.json", wf_dir / f"{unit.id}_{kind}.meta.json"


def _read_meta(meta_path: Path) -> dict:
    if not meta_path.is_file():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def workflow_status(project, unit, kind: str) -> dict:
    wf_path, meta_path = workflow_paths(unit, kind)
    meta = _read_meta(meta_path)
    return {
        "unit": unit.id,
        "kind": kind,
        "path": project.rel(wf_path),
        "exists": wf_path.is_file(),
        "custom": bool(meta.get("custom")) and wf_path.is_file(),
        "output_node": meta.get("output_node", "16" if kind == "still" else "33"),
        "comfy_copy": meta.get("comfy_copy", ""),
    }


def _find_output_node(graph: dict, kind: str) -> str:
    """Locate the SaveImage / SaveVideo node id in a ComfyUI API workflow dict."""
    preferred = ("SaveImage",) if kind == "still" else ("SaveVideo", "VHS_VideoCombine")
    for nid, node in graph.items():
        if isinstance(node, dict) and node.get("class_type") in preferred:
            return str(nid)
    return "16" if kind == "still" else "33"


def _copy_to_comfy_workflows(project, wf_path: Path, unit, kind: str) -> str:
    """Copy workflow JSON into <comfy.root>/user/default/workflows/ so ComfyUI's UI lists it."""
    comfy_root = (project.config.get("comfy") or {}).get("root")
    if not comfy_root:
        return ""
    dst_dir = Path(comfy_root).expanduser() / "user" / "default" / "workflows"
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / f"cooker_{project.name.lower().replace(' ', '_')}_{unit.id}_{kind}.json"
        shutil.copy2(wf_path, dst)
        return str(dst)
    except OSError:
        return ""


def _unit_still_refs(unit, state: str) -> list[str]:
    refs = unit.data.get("still_refs") or []
    if isinstance(refs, dict):
        refs = refs.get(state) or []
    return [r for r in refs if r]


def _unit_cast_ref_pairs(project, unit, state: str) -> list[tuple[Path, str]]:
    """Return [(source_path, staged_name), ...] for cast refs in a custom still workflow."""
    face_vis = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    cast = project.config.get("cast") or {}
    pairs: list[tuple[Path, str]] = []
    if unit.data.get("cast_ref") is False:
        return pairs
    for who in unit.cast:
        c = cast.get(who) or {}
        refs = c.get("references") or {}
        if not face_vis:
            ref = refs.get("back") if isinstance(refs, dict) else None
            if isinstance(ref, list):
                ref = ref[0] if ref else None
            if isinstance(ref, str) and ref:
                pairs.append((project.root / ref, f"fk_cast_{who}_back.png"))
        else:
            if isinstance(refs, dict):
                ref_key = unit.data.get("cast_ref") or costume
                ref = refs.get(ref_key) or refs.get(costume) or refs.get("default")
            else:
                ref = refs
            if isinstance(ref, list):
                ref = ref[0] if ref else None
            if isinstance(ref, str) and ref:
                pairs.append((project.root / ref, f"fk_cast_{who}_default.png"))
    return pairs


def stage_custom_still_inputs(project, comfy, unit, state: str = "start") -> list[str]:
    """Stage the board preview, cast references, and still_refs referenced by an exported custom still workflow."""
    from .adapters import still as still_ad
    staged: list[str] = []
    render = still_ad.from_still(project, unit, state) or unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    if render.is_file():
        matte = unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"
        face_vis = unit.data.get("face_visible", True) is not False
        src = still_ad.faceless_render(project, render, matte) if (unit.cast and face_vis and not unit.data.get("still_from")) else render
        staged.append(comfy.stage(src, f"fk_{unit.id}_{state}_board.png"))
    for ref_path, stage_name in _unit_cast_ref_pairs(project, unit, state):
        if len(staged) >= still_ad.MAX_IMAGES:
            break
        if ref_path.is_file():
            staged.append(comfy.stage(ref_path, stage_name))
    for i, ref in enumerate(_unit_still_refs(unit, state)):
        if len(staged) >= still_ad.MAX_IMAGES:
            break
        ref_path = project.root / ref
        if ref_path.is_file():
            staged.append(comfy.stage(ref_path, f"fk_{unit.id}_ref{i}.png"))
    return staged


def _build_default_still_graph(project, unit, state: str = "start", seed: int = 1) -> dict:
    """Build the default Qwen still graph offline (using staged filenames) for manual editing."""
    from .adapters import still as still_ad
    size = tuple(unit.data.get("still_size") or project.config.get("working_size", (1280, 720)))
    images = [f"fk_{unit.id}_{state}_board.png"]
    cast = project.config.get("cast") or {}
    loras = []
    override_str = unit.data.get("still_lora_strength")
    for _, stage_name in _unit_cast_ref_pairs(project, unit, state):
        if len(images) < still_ad.MAX_IMAGES:
            images.append(stage_name)
    for who in unit.cast:
        c = cast.get(who) or {}
        if c.get("lora"):
            strength = override_str.get(state, override_str.get("default", c.get("lora_strength", 0.55))) if isinstance(override_str, dict) else (override_str if override_str is not None else c.get("lora_strength", 0.55))
            loras.append((c["lora"], float(strength)))
    for i, _ref in enumerate(_unit_still_refs(unit, state)):
        if len(images) < still_ad.MAX_IMAGES:
            images.append(f"fk_{unit.id}_ref{i}.png")
    prompt = str((unit.data.get("still") or {}).get(state) or "").strip()
    denoise = unit.data.get("still_denoise", project.config.get("still_denoise", 1.0))
    if isinstance(denoise, dict):
        denoise = denoise.get(state, denoise.get("default", 1.0))
    lightning = unit.data.get("still_lightning", project.config.get("still_lightning", True))
    if isinstance(lightning, dict):
        lightning = lightning.get(state, lightning.get("default", True))
    lightning = bool(lightning)
    default_steps = 4 if lightning else 20
    default_cfg = 1.0 if lightning else 3.0
    steps = unit.data.get("still_steps", project.config.get("still_steps", default_steps))
    if isinstance(steps, dict):
        steps = steps.get(state, steps.get("default", default_steps))
    cfg = unit.data.get("still_cfg", project.config.get("still_cfg", default_cfg))
    if isinstance(cfg, dict):
        cfg = cfg.get(state, cfg.get("default", default_cfg))
    steps = int(default_steps if steps is None else steps)
    cfg = float(default_cfg if cfg is None else cfg)
    workflow = str(unit.data.get("still_workflow", project.config.get("still_workflow", "qwen_edit_v1")))
    return still_ad.graph(
        images, prompt, seed, f"cooker/{unit.id}_{state}",
        size=size, loras=loras, denoise=float(denoise), steps=steps, cfg=cfg,
        lightning=lightning, workflow=workflow, project=project,
    )


def _build_default_take_graph(project, unit, seed: int = 1) -> dict:
    """Build the default LTX I2V take graph offline for manual editing."""
    from .adapters import i2v
    t = unit.data.get("take") or {}
    fps = project.config.get("fps", 24)
    frames = t.get("frames") or i2v.frames_for(unit.data.get("duration", 2.0), fps)
    image = f"fk_{unit.id}_start.png"
    neg = i2v.NEG + (", " + " ".join(str(t.get("negative", "")).split()) if t.get("negative") else "")
    loras = []
    cast = project.config.get("cast") or {}
    for who in unit.cast:
        c = cast.get(who) or {}
        if c.get("video_lora"):
            loras.append((c["video_lora"], float(c.get("video_lora_strength", 0.75))))
    prompt = " ".join(str(t.get("prompt", "")).split())
    i2v_models = i2v.resolve_models(project)
    i2v_size = i2v.size_for(project, t, i2v_models)
    if t.get("end") and i2v.family(i2v_models) != "wan":
        guides = [(f"fk_{unit.id}_end.png", t.get("end_at", -1), t.get("end_strength", 0.8))]
        return i2v.guided_graph(
            image, guides, prompt, neg, seed, f"cooker/{unit.id}", frames, fps, size=i2v_size,
            strength=float(t.get("strength", 0.7)), models=i2v_models, loras=loras,
        )
    return i2v.graph(
        image, prompt, neg, seed, f"cooker/{unit.id}", frames, fps, size=i2v_size,
        strength=float(t.get("strength", 0.7)), models=i2v_models, loras=loras,
    )


def export_workflow(project, unit, kind: str, *, seed: int = 1, state: str = "start",
                    enable: bool | None = None, overwrite: bool = False) -> dict:
    """Materialize a ComfyUI API workflow JSON for this unit so the director can edit it manually."""
    wf_path, meta_path = workflow_paths(unit, kind)
    wf_path.parent.mkdir(parents=True, exist_ok=True)
    meta = _read_meta(meta_path)
    if overwrite or not wf_path.is_file():
        graph = _build_default_still_graph(project, unit, state=state, seed=seed) if kind == "still" \
            else _build_default_take_graph(project, unit, seed=seed)
        wf_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
        meta["output_node"] = _find_output_node(graph, kind)
        meta["exported_at"] = time.time()
    else:
        try:
            graph = json.loads(wf_path.read_text(encoding="utf-8"))
            meta["output_node"] = _find_output_node(graph, kind)
        except Exception:
            pass
    if enable is not None:
        meta["custom"] = bool(enable)
    comfy_copy = _copy_to_comfy_workflows(project, wf_path, unit, kind)
    if comfy_copy:
        meta["comfy_copy"] = comfy_copy
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return workflow_status(project, unit, kind)


def set_workflow_override(project, unit, kind: str, enabled: bool) -> dict:
    """Enable or disable a custom ComfyUI workflow override for this unit."""
    return export_workflow(project, unit, kind, enable=bool(enabled), overwrite=False)


def _patch_workflow_prompts(graph: dict, prompt: str | None, negative: str | None) -> None:
    """Patch positive/negative CLIP text-encode nodes in a custom workflow so shot.yaml edits take effect."""
    if not prompt and not negative:
        return
    pos_ids: set[str] = set()
    neg_ids: set[str] = set()
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        pos_ref = inputs.get("positive")
        if isinstance(pos_ref, list) and pos_ref:
            pos_ids.add(str(pos_ref[0]))
        neg_ref = inputs.get("negative")
        if isinstance(neg_ref, list) and neg_ref:
            neg_ids.add(str(neg_ref[0]))
    text_types = {"CLIPTextEncode", "TextEncodeQwenImageEditPlus"}
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        ctype = str(node.get("class_type") or "")
        key = "text" if isinstance(inputs.get("text"), str) else ("prompt" if isinstance(inputs.get("prompt"), str) else None)
        if key is None or (ctype not in text_types and "TextEncode" not in ctype):
            continue
        if prompt and nid in pos_ids and nid not in neg_ids:
            inputs[key] = prompt
        elif negative and nid in neg_ids and nid not in pos_ids:
            inputs[key] = negative


def load_custom_workflow(
    project, unit, kind: str, *, seed: int, prefix: str,
    prompt: str | None = None, negative: str | None = None,
) -> tuple[dict, str] | None:
    """If the director enabled a custom ComfyUI workflow for (unit, kind), load it with seed, prefix & prompts patched."""
    wf_path, meta_path = workflow_paths(unit, kind)
    meta = _read_meta(meta_path)
    if not (meta.get("custom") and wf_path.is_file()):
        return None
    raw = json.loads(wf_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"custom workflow {wf_path} is not a valid ComfyUI API prompt JSON object")
    graph = copy.deepcopy(raw)
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if "seed" in inputs and isinstance(inputs["seed"], (int, float)):
            inputs["seed"] = int(seed)
        if "noise_seed" in inputs and isinstance(inputs["noise_seed"], (int, float)):
            inputs["noise_seed"] = int(seed)
        if "filename_prefix" in inputs and isinstance(inputs["filename_prefix"], str):
            inputs["filename_prefix"] = prefix
        if "cfg" in inputs and inputs["cfg"] is None:
            inputs["cfg"] = 1.0
        if "steps" in inputs and inputs["steps"] is None:
            inputs["steps"] = 4
    _patch_workflow_prompts(graph, prompt, negative)
    out_node = _find_output_node(graph, kind)
    return graph, out_node


def stage_files(project, shot_id: str, stage: str | None = None) -> list[dict]:
    """Return every editable source/artifact file for a shot, grouped by stage (C4, C5, C6, C7, project)."""
    units = [u for u in shots.load(project) if u.shot == shot_id or u.id == shot_id]
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(st: str, label: str, path: Path | str, *, kind: str | None = None, extra: dict | None = None):
        if stage and st != stage:
            return
        p = Path(path)
        if not p.is_absolute():
            p = project.root / p
        try:
            rel = project.rel(p)
        except ValueError:
            rel = str(p)
        key = (st, rel)
        if key in seen:
            return
        seen.add(key)
        entry = {
            "stage": st,
            "label": label,
            "path": rel,
            "abs_path": str(p.resolve()) if p.exists() else str(p),
            "kind": kind or _kind_for(p),
            "exists": p.is_file(),
        }
        if extra:
            entry.update(extra)
        out.append(entry)

    # Project-level / C4 Blender sources
    if project.config.get("set"):
        add("C4", "Set (.blend)", project.config["set"], kind="blend")
    hook = (project.config.get("blender") or {}).get("hook")
    if hook:
        add("C4", "Blender hook (.py)", hook, kind="python")

    for u in units:
        add("C4", f"{u.id} shot card (shot.yaml)", u.folder / "shot.yaml", kind="yaml")
        for st_name in (u.data.get("still") or {"start": ""}):
            for p_name in ("preview", "grey", "id"):
                bp = u.folder / "blocking" / f"{u.id}_{st_name}_{p_name}.png"
                if bp.is_file():
                    add("C4", f"{u.id} board {st_name} ({p_name})", bp, kind="image")

        # C5 Stills: ComfyUI workflow + refs + preserve plates + shot card
        wf_still = workflow_status(project, u, "still")
        add("C5", f"{u.id} ComfyUI still workflow", wf_still["path"], kind="workflow",
            extra={"unit": u.id, "workflow_kind": "still", "custom": wf_still["custom"]})
        add("C5", f"{u.id} shot card (shot.yaml)", u.folder / "shot.yaml", kind="yaml")
        raw_refs = u.data.get("still_refs") or []
        if isinstance(raw_refs, dict):
            ref_list = [r for vals in raw_refs.values() for r in (vals if isinstance(vals, list) else [vals]) if r]
        else:
            ref_list = [r for r in raw_refs if r]
        for ref in ref_list:
            add("C5", f"{u.id} still ref ({Path(ref).name})", ref, kind="image")
        pres = u.data.get("still_preserve") or {}
        if isinstance(pres, dict):
            blocks = {"start": pres} if pres.get("id") else {k: v for k, v in pres.items() if isinstance(v, dict)}
            for b_state, b in blocks.items():
                for fk in ("id", "source", "canon"):
                    if b.get(fk):
                        add("C5", f"{u.id} preserve {b_state}.{fk}", b[fk], kind="image")

        # C6 Prompt book
        add("C6", f"{u.id} prompt book", u.folder / "prompt_book.md", kind="text")
        add("C6", f"{u.id} shot card (shot.yaml)", u.folder / "shot.yaml", kind="yaml")

        # C7 Takes: ComfyUI workflow + start/end frames + audio + edit.blend
        wf_take = workflow_status(project, u, "take")
        add("C7", f"{u.id} ComfyUI take workflow", wf_take["path"], kind="workflow",
            extra={"unit": u.id, "workflow_kind": "take", "custom": wf_take["custom"]})
        take = u.data.get("take") or {}
        for tk in ("start", "end", "audio"):
            if take.get(tk):
                add("C7", f"{u.id} take.{tk} ({Path(take[tk]).name})", take[tk])
        edit_blend = project.config.get("edit") or (project.config.get("layout") or {}).get("edit")
        if edit_blend:
            add("C7", "Edit timeline (.blend)", edit_blend, kind="blend")

    add("project", "project.yaml", project.root / "project.yaml", kind="yaml")
    add("project", "decisions.log", project.log, kind="text")
    return out


def resume(project, shot_id: str, *, by: str = "director", release_claim: bool = True,
           dirty_board: bool = False) -> dict:
    """Re-sync pipeline state after manual edits, optionally marking board dirty and releasing claim."""
    from . import api, gates, guards
    from .runtime import is_director
    units = [u for u in shots.load(project) if u.shot == shot_id or u.id == shot_id]
    if is_director(by):
        for u in units:
            sdir = u.folder / "stills"
            if sdir.is_dir():
                stills_files = [p for p in sdir.glob(f"{u.id}_*_s*.png") if p.is_file()]
                if stills_files:
                    guards.record_provenance(project, stills_files, source="manual_handoff", kind="stills", unit_id=u.id, by=by)
            tdir = u.folder / "takes"
            if tdir.is_dir():
                take_files = [p for p in tdir.glob(f"{u.id}_*.mp4") if p.is_file()]
                if take_files:
                    guards.record_provenance(project, take_files, source="manual_handoff", kind="takes", unit_id=u.id, by=by)
    if dirty_board:
        dirty = project.root / ".media-cooker" / "tmp" / f"block_dirty_{shot_id}"
        dirty.parent.mkdir(parents=True, exist_ok=True)
        dirty.write_text(f"{time.time()}\n", encoding="utf-8")
    released = False
    if release_claim:
        try:
            api.release(project, shot_id, by=by)
            released = True
        except Exception:
            released = False
    st = api.status(project)
    unit_states = []
    changed = []
    for u in units:
        sts = [{"checkpoint": s.checkpoint, "status": s.status, "detail": s.detail}
               for s in gates.unit_states(project, u)]
        unit_states.append({"unit": u.id, "states": sts})
        for s in sts:
            if s["status"] in ("changed", "stale"):
                changed.append(f"{u.id}:{s['checkpoint']}")
    overrides = [
        workflow_status(project, u, k)
        for u in units for k in ("still", "take")
        if workflow_status(project, u, k)["custom"]
    ]
    return {
        "shot": shot_id,
        "dirty_board": bool(dirty_board),
        "claim_released": released,
        "changed_checkpoints": changed,
        "unit_states": unit_states,
        "custom_workflows": overrides,
        "next": st.get("next"),
    }
