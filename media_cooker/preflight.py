"""Pre-flight audit for a shot before spending GPU time (`cooker check <shot>`).

Inspects the exact image stack (Picture 1..3), assembled prompt, preserve mattes, video LoRAs,
structural prompt/reference conflicts, and open director objections from decisions.log.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import decisions, gates, identity, metaprompts, shots
from .adapters import still as still_ad
from .runtime import is_direct_director

_SECOND_FIGURE_RE = re.compile(r"\b(mannequin|dress[- ]form|dummy|statue|tailor'?s form)\b", re.I)
_EXTERIOR_STYLE_RE = re.compile(r"\b(skyline|bridge|cityscape|street exterior)\b", re.I)
_INTERIOR_FRAMING_RE = re.compile(r"\b(interior|ecu|insert|close-up|shelf|wall|room)\b", re.I)
_FRONT_FEATURE_RE = re.compile(r"\b(smiling|eyes looking at camera|front chest pocket|v-neck at throat)\b", re.I)


def open_director_notes(project, unit, checkpoint: str | None = None) -> list[dict]:
    """Direct director rejections/notes on this shot that post-date the latest approval on that checkpoint."""
    records = decisions.read(project)
    covering = set(gates.scopes_for(unit))
    last_approved_line: dict[str, int] = {}
    for r in records:
        if r.get("scope") not in covering or r.get("verdict") != "approved":
            continue
        cp = r.get("checkpoint")
        if cp:
            last_approved_line[cp] = r["_line"]
    out = []
    for r in records:
        if r.get("scope") not in covering:
            continue
        cp = r.get("checkpoint")
        if checkpoint and cp != checkpoint:
            continue
        if r.get("verdict") not in ("rejected", "note"):
            continue
        if not is_direct_director(r.get("by", "")):
            continue
        if cp in last_approved_line and r["_line"] < last_approved_line[cp]:
            continue
        note = " ".join(str(r.get("note") or "").split())
        if note:
            out.append({
                "checkpoint": cp,
                "verdict": r.get("verdict"),
                "time": r.get("time"),
                "note": note[:500],
            })
    return out[-10:]


def _still_plan(project, unit, state: str) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    pictures: list[dict] = []

    recipe_hit = metaprompts.resolve_still_recipe(project, unit, state)
    subj_spec = still_ad._subject_pass_spec(unit, state)
    use_stage1_plate = bool(recipe_hit is None and subj_spec and (subj_spec.get("stage1") == "plate" or subj_spec.get("use_plate")))
    edit_of = unit.data.get("still_from")
    if edit_of:
        try:
            render = still_ad.from_still(project, unit, state)
        except Exception as e:
            render = None
            errors.append(str(e))
    else:
        render = unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"

    prompt = ""
    route_name = "authored"
    if recipe_hit is not None:
        recipe_name, recipe = recipe_hit
        route_name = f"recipe:{recipe_name}"
        req_any = recipe.get("require_any_field") or []
        if req_any and not any(str(unit.data.get(k) or "").strip() for k in req_any):
            errors.append(f"recipe {recipe_name!r} requires at least one of {req_any} in shot.yaml")
        blocking_pass = str(recipe.get("blocking_pass") or "").strip()
        pic1 = (
            render.with_name(f"{unit.id}_{state}_{blocking_pass}.png")
            if (render is not None and blocking_pass) else render
        )
        raw_images = recipe.get("images") or []
        if not raw_images or str(raw_images[0].get("role") or "") != "blocking":
            if pic1 is not None:
                exists = pic1.is_file() or (blocking_pass and render is not None and render.is_file())
                pictures.append({
                    "slot": "Picture 1",
                    "role": f"blocking:{blocking_pass}" if blocking_pass else "board_preview",
                    "path": project.rel(pic1) if pic1.exists() else str(pic1),
                    "exists": bool(exists),
                })
                if not exists:
                    errors.append(f"Picture 1 missing ({pic1}); run `cooker block {unit.shot}` first")
        for idx, item in enumerate(raw_images):
            role = str(item.get("role") or "asset")
            if role == "blocking":
                p_name = str(item.get("pass") or blocking_pass).strip()
                p_path = render.with_name(f"{unit.id}_{state}_{p_name}.png") if (render is not None and p_name) else render
                exists = bool(p_path and (p_path.is_file() or (p_name and render and render.is_file())))
                pictures.append({
                    "slot": f"Picture {len(pictures) + 1}",
                    "role": f"blocking:{p_name}" if p_name else "board_preview",
                    "path": project.rel(p_path) if (p_path and p_path.exists()) else str(p_path),
                    "exists": exists,
                })
                if not exists:
                    errors.append(f"Picture {len(pictures)} missing ({p_path}); run `cooker block {unit.shot}` first")
            else:
                rel = str(item.get("path") or "").strip()
                p = project.root / rel if rel else None
                exists = bool(p and p.is_file())
                pictures.append({
                    "slot": f"Picture {len(pictures) + 1}",
                    "role": role,
                    "path": rel,
                    "exists": exists,
                })
                if not exists:
                    errors.append(f"recipe {recipe_name!r} image missing: {rel}")
        max_imgs = int(recipe.get("max_images", still_ad.MAX_IMAGES))
        if len(pictures) > max_imgs:
            errors.append(f"recipe {recipe_name!r} stages {len(pictures)} images (max {max_imgs})")
        template = str(recipe.get("prompt_template") or "").strip()
        if not template:
            errors.append(f"recipe {recipe_name!r} has no prompt_template")
        else:
            prompt = metaprompts.render_template(template, {
                "framing": " ".join(str(unit.data.get("framing") or "").split()),
                "picture": " ".join(str(unit.data.get("picture") or "").split()),
                "still": " ".join(str((unit.data.get("still") or {}).get(state) or "").split()),
                "style": still_ad._still_style(project, unit),
                "shot": unit.shot,
                "unit": unit.id,
                "state": state,
            })
    elif use_stage1_plate:
        route_name = "stage1_plate"
        stage1_pic = still_ad._resolve_stage1_plate(project, unit, state, subj_spec)
        pictures.append({
            "slot": "Picture 1",
            "role": "stage1_plate",
            "path": project.rel(stage1_pic) if stage1_pic.exists() else str(stage1_pic),
            "exists": stage1_pic.is_file(),
        })
        if not stage1_pic.is_file():
            errors.append(f"Stage-1 clean plate missing ({stage1_pic}); run `cooker block {unit.shot} --passes plate_cycles`")
        refs = unit.data.get("still_refs", [])
        if isinstance(refs, dict):
            refs = refs.get(state) or []
        for ref in refs:
            p = project.root / ref
            pictures.append({
                "slot": f"Picture {len(pictures) + 1}",
                "role": "still_ref",
                "path": str(ref),
                "exists": p.is_file(),
            })
            if not p.is_file():
                errors.append(f"still_refs file missing: {ref}")
        if len(pictures) > still_ad.MAX_IMAGES:
            errors.append(f"{len(pictures)} Stage-1 images staged, exceeds {still_ad.MAX_IMAGES}-image limit")
        prompt = still_ad._stage1_plate_prompt(project, unit, state, subj_spec)
    else:
        if render is not None:
            pictures.append({
                "slot": "Picture 1",
                "role": "still_from" if edit_of else "board_preview",
                "path": project.rel(render) if render.exists() else str(render),
                "exists": render.is_file(),
            })
            if not render.is_file():
                errors.append(f"Picture 1 missing ({render}); run `cooker block {unit.shot}` first")
        face_visible = unit.data.get("face_visible", True) is not False
        text = (unit.data.get("still") or {}).get(state)
        if not isinstance(text, str) or not text.strip():
            errors.append(f"still.{state} must be non-empty text in shot.yaml")
            text = ""
        costume = unit.data.get("costume", unit.parent.get("costume"))
        triggers, canon = [], []
        cast_cfg = project.config.get("cast") or {}
        stills_cfg = metaprompts.load_stills_config(project)
        back_default = str(stills_cfg.get("default_back_canon") or still_ad._DEFAULT_BACK_CANON).strip()
        for who in unit.cast:
            c = cast_cfg.get(who)
            if not isinstance(c, dict):
                errors.append(f"cast.{who} is not defined in project.yaml")
                continue
            refs = c.get("references", [])
            chosen_refs: list[str] = []
            skip_cast_ref = (unit.data.get("cast_ref") is False)
            if not skip_cast_ref:
                if face_visible:
                    if isinstance(refs, dict):
                        ref_key = unit.data.get("cast_ref") or costume
                        picked = refs.get(ref_key) or refs.get(costume) or refs.get("default", [])
                        chosen_refs = [picked] if isinstance(picked, str) else list(picked or [])
                    else:
                        chosen_refs = [refs] if isinstance(refs, str) else list(refs or [])
                else:
                    if isinstance(refs, dict):
                        explicit = unit.data.get("cast_ref")
                        picked = refs.get(explicit) if explicit else refs.get("back")
                        if picked:
                            chosen_refs = [picked] if isinstance(picked, str) else list(picked)
                    if not chosen_refs:
                        warnings.append(
                            f"face_visible is false for {who} and no back cast reference is configured; "
                            "only Picture 1 will carry identity"
                        )
            for ref in chosen_refs:
                p = project.root / ref
                pictures.append({
                    "slot": f"Picture {len(pictures) + 1}",
                    "role": f"cast:{who}" + ("" if face_visible else ":back"),
                    "path": str(ref),
                    "exists": p.is_file(),
                })
                if not p.is_file():
                    errors.append(f"cast reference missing: {ref}")
            triggers += [c.get("trigger", ""), (c.get("tokens") or {}).get(costume, "")]
            if face_visible:
                if skip_cast_ref:
                    canon += [
                        "The person in Picture 1 is a 3D stand-in: keep their exact pose, position and the cut of "
                        "their clothes; replace the 3D stand-in's skin, hair and clothes with real photographic "
                        "human skin, hair and woven fabric.",
                        (c.get("costumes") or {}).get(costume, ""),
                    ]
                else:
                    canon += [c.get("canon", ""), (c.get("costumes") or {}).get(costume, "")]
            else:
                canon += [
                    back_default if skip_cast_ref else (c.get("canon_back") or back_default),
                    (c.get("costumes_back") or {}).get(costume, ""),
                ]
            if c.get("silhouette") and identity.size(unit) == "wide":
                canon.append("Always visible: " + ", ".join(c["silhouette"]) + ".")

        refs = unit.data.get("still_refs", [])
        if isinstance(refs, dict):
            refs = refs.get(state) or []
        for ref in refs:
            p = project.root / ref
            pictures.append({
                "slot": f"Picture {len(pictures) + 1}",
                "role": "still_ref",
                "path": str(ref),
                "exists": p.is_file(),
            })
            if not p.is_file():
                errors.append(f"still_refs file missing: {ref}")

        if len(pictures) > still_ad.MAX_IMAGES:
            errors.append(
                f"{len(pictures)} images staged (Picture 1 + cast + still_refs), exceeds {still_ad.MAX_IMAGES}-image limit"
            )

        style = still_ad._still_style(project, unit)
        picture1 = ("Picture 1 is the approved wider frame of this moment; this shot is a closer view of it, drawn at full resolution."
                    if edit_of else "Picture 1 is a 3D previsualisation render.")
        tpl = metaprompts.resolve_still_template(project, unit, state)
        if tpl:
            prompt = metaprompts.render_template(tpl, {
                "triggers": " ".join(x.strip() for x in triggers if x and x.strip()),
                "picture1": picture1,
                "canon": " ".join(x.strip() for x in canon if x and x.strip()),
                "still": text.strip(),
                "framing": " ".join(str(unit.data.get("framing") or "").split()),
                "picture": " ".join(str(unit.data.get("picture") or "").split()),
                "style": style.strip(),
                "shot": unit.shot,
                "unit": unit.id,
                "state": state,
            })
        else:
            prompt = " ".join(x.strip() for x in (*triggers, picture1, *canon, text, style) if x and x.strip())

        # Structural trap warnings
        combined_text = " ".join([
            str(unit.data.get("framing") or ""),
            str(unit.data.get("picture") or ""),
            text,
        ])
        has_cast_photo = any(p["role"].startswith("cast:") for p in pictures)
        if has_cast_photo and _SECOND_FIGURE_RE.search(combined_text) and not refs:
            warnings.append(
                "Reference-leakage risk: cast reference photo (Picture 2) is paired with a secondary human-shaped prop in the scene "
                "and still_refs is empty. Multi-reference edit models can bleed cast appearance onto human-shaped props; "
                "add a dedicated prop reference in still_refs or use a two-stage subject pass."
            )
        for m in re.finditer(r"\bPicture\s+(\d+)\b", prompt):
            slot_n = int(m.group(1))
            if slot_n > len(pictures):
                warnings.append(
                    f"prompt references 'Picture {slot_n}' but only {len(pictures)} image(s) are staged; "
                    "remove dangling Picture references from still prompt"
                )
                break
        if "one person only" in style.lower() and len(unit.cast) > 1:
            warnings.append(
                f"still_style says 'One person only' but cast has {len(unit.cast)} people ({', '.join(unit.cast)}); "
                "override still_style on this card"
            )
        if _EXTERIOR_STYLE_RE.search(style) and _INTERIOR_FRAMING_RE.search(str(unit.data.get("framing") or "")) and not unit.data.get("still_insert"):
            warnings.append(
                "project still_style mentions exterior/skyline landmarks on an interior/insert framing; "
                "set still_insert: true or override still_style if unwanted windows/skylines appear"
            )
        if not face_visible and _FRONT_FEATURE_RE.search(text):
            warnings.append("face_visible is false, but still prompt mentions front-facing features")

    # Validate still_preserve if configured
    if render is not None and render.is_file():
        try:
            still_ad._validate_preserve(project, unit, state, render)
        except Exception as e:
            errors.append(f"still_preserve invalid: {e}")

    subject_pass = None
    if still_ad._subject_pass_spec(unit, state):
        try:
            subject_pass = still_ad._validate_subject_pass(project, unit, state)
        except Exception as e:
            errors.append(f"still_subject_pass invalid: {e}")

    return {
        "state": state,
        "route": route_name,
        "pictures": pictures,
        "subject_pass": subject_pass,
        "prompt": prompt,
        "errors": errors,
        "warnings": warnings,
    }


def _take_plan(project, unit) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    t = unit.data.get("take") or {}
    if not t:
        return {"configured": False, "errors": [], "warnings": []}
    for key in ("start", "end", "audio"):
        rel = t.get(key)
        if rel and not (project.root / rel).is_file():
            warnings.append(f"take.{key} not on disk yet: {rel}")
    cast_cfg = project.config.get("cast") or {}
    if unit.route == "i2v":
        for who in unit.cast:
            c = cast_cfg.get(who) or {}
            if not c.get("video_lora"):
                warnings.append(f"cast.{who} has no video_lora; LTX i2v will drift")
    return {
        "configured": True,
        "route": unit.route,
        "start": t.get("start"),
        "end": t.get("end"),
        "seeds": t.get("seeds"),
        "errors": errors,
        "warnings": warnings,
    }


def check(project, shot: str) -> dict:
    """Audit a shot's exact generation inputs, assembled prompts, structural traps, and open director flags."""
    units = [u for u in shots.load(project) if shot in (u.id, u.shot)]
    if not units:
        raise LookupError(f"no shot or unit {shot}")
    unit_reports = []
    all_errors: list[str] = []
    all_warnings: list[str] = []
    all_open_notes: list[dict] = []
    for u in units:
        states = list((u.data.get("still") or {}).keys())
        if not states and metaprompts.resolve_still_recipe(project, u, "start") is not None:
            states = ["start"]
        stills_plans = [_still_plan(project, u, st) for st in states]
        take_plan = _take_plan(project, u)
        notes = open_director_notes(project, u)
        u_errors = [f"{u.id} still.{sp['state']}: {e}" for sp in stills_plans for e in sp["errors"]]
        u_errors += [f"{u.id} take: {e}" for e in take_plan["errors"]]
        u_warnings = [f"{u.id} still.{sp['state']}: {w}" for sp in stills_plans for w in sp["warnings"]]
        u_warnings += [f"{u.id} take: {w}" for w in take_plan["warnings"]]
        all_errors.extend(u_errors)
        all_warnings.extend(u_warnings)
        all_open_notes.extend(notes)
        unit_reports.append({
            "unit": u.id,
            "cast": list(u.cast),
            "face_visible": u.data.get("face_visible", True) is not False,
            "stills": stills_plans,
            "take": take_plan,
            "open_director_notes": notes,
        })
    return {
        "shot": units[0].shot,
        "ok": len(all_errors) == 0,
        "errors": all_errors,
        "warnings": all_warnings,
        "open_director_notes": all_open_notes,
        "units": unit_reports,
    }
