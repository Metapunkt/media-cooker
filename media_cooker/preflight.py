"""Pre-flight audit for a shot before spending GPU time (`cooker check <shot>`).

Inspects the exact image stack (Picture 1..3), assembled prompt, preserve mattes, video LoRAs,
structural prompt/reference conflicts, and open director objections from decisions.log.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import decisions, gates, identity, metaprompts, proposals, recipes, shots
from .adapters import still as still_ad
from .runtime import is_direct_director

_SECOND_FIGURE_RE = re.compile(r"\b(mannequin|dress[- ]form|dummy|statue|tailor'?s form)\b", re.I)
_EXTERIOR_STYLE_RE = re.compile(r"\b(skyline|bridge|cityscape|street exterior)\b", re.I)
_INTERIOR_FRAMING_RE = re.compile(r"\b(interior|ecu|insert|close-up|shelf|wall|room)\b", re.I)
_FRONT_FEATURE_RE = re.compile(r"\b(smiling|eyes looking at camera|front chest pocket|v-neck at throat)\b", re.I)

VALID_STILL_TOP_KEYS = frozenset({
    "still_from",
    "still_refine_from",
    "still_keep",
    "still_refs",
    "still_recipe",
    "still_template",
    "still_workflow",
    "still_lightning",
    "still_steps",
    "still_cfg",
    "still_denoise",
    "still_lora_strength",
    "still_size",
    "still_reframe",
    "still_style",
    "still_style_insert",
    "still_insert",
    "still_preserve",
    "still_subject_pass",
    "still_checks",
})

_TOP_KEY_TYPOS = {
    "still_ref": "still_refs",
    "subject_pass": "still_subject_pass",
    "preserve": "still_preserve",
}

VALID_SUBJECT_PASS_KEYS = frozenset({
    "enabled",
    "stage1",
    "use_plate",
    "stage1_plate",
    "stage1_prompt",
    "composite_board",
    "matte",
    "mask_mode",
    "box",
    "crop",
    "cast_ref",
    "prompt",
    "size",
    "feather",
    "dilate",
    "blank_proxy",
    "blur_radius",
    "erode_blank",
    "lightning",
    "steps",
    "cfg",
    "denoise",
    "lora_strength",
    "workflow",
    "nan_fallback",
    "start",
    "end",
    "default",
})

VALID_STILL_PRESERVE_KEYS = frozenset({
    "enabled",
    "id",
    "canon",
    "color",
    "tolerance",
    "source",
    "align",
    "align_to",
    "start",
    "end",
    "default",
})


def _schema_errors(unit, state: str) -> list[str]:
    errs: list[str] = []
    for k in unit.data:
        ks = str(k)
        if ks in _TOP_KEY_TYPOS:
            errs.append(f"unknown shot.yaml key {ks!r} (did you mean {_TOP_KEY_TYPOS[ks]!r}?)")
        elif ks.startswith("still_") and ks not in VALID_STILL_TOP_KEYS:
            errs.append(f"unknown still_* key {ks!r} in shot.yaml (valid: {', '.join(sorted(VALID_STILL_TOP_KEYS))})")
    raw_sp = unit.data.get("still_subject_pass")
    if isinstance(raw_sp, dict):
        bad_sp = sorted(str(k) for k in raw_sp if str(k) not in VALID_SUBJECT_PASS_KEYS)
        if bad_sp:
            errs.append(f"unknown key(s) in still_subject_pass: {bad_sp}")
        nested_sp = raw_sp.get(state) if isinstance(raw_sp.get(state), dict) else raw_sp.get("default")
        if isinstance(nested_sp, dict):
            bad_nested = sorted(str(k) for k in nested_sp if str(k) not in VALID_SUBJECT_PASS_KEYS)
            if bad_nested:
                errs.append(f"unknown key(s) in still_subject_pass.{state}: {bad_nested}")
    raw_pr = unit.data.get("still_preserve")
    if isinstance(raw_pr, dict):
        bad_pr = sorted(str(k) for k in raw_pr if str(k) not in VALID_STILL_PRESERVE_KEYS)
        if bad_pr:
            errs.append(f"unknown key(s) in still_preserve: {bad_pr}")
        nested_pr = raw_pr.get(state) if isinstance(raw_pr.get(state), dict) else raw_pr.get("default")
        if isinstance(nested_pr, dict):
            bad_nested = sorted(str(k) for k in nested_pr if str(k) not in VALID_STILL_PRESERVE_KEYS)
            if bad_nested:
                errs.append(f"unknown key(s) in still_preserve.{state}: {bad_nested}")
    return errs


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
    errors: list[str] = _schema_errors(unit, state)
    warnings: list[str] = []
    pictures: list[dict] = []

    recipe_hit = metaprompts.resolve_still_recipe(project, unit, state)
    subj_spec = still_ad._effective_subject_pass(unit, state, recipe_hit)
    use_stage1_plate = bool(recipe_hit is None and still_ad._uses_stage1_plate(subj_spec))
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
        first_role = str(raw_images[0].get("role") or "").strip() if raw_images else ""
        if first_role not in ("blocking", "shot_field"):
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
            elif role == "shot_field":
                field = str(item.get("field") or "").strip()
                try:
                    sf_path = still_ad._resolve_shot_field_path(project, unit, state, item, render)
                    pictures.append({
                        "slot": f"Picture {len(pictures) + 1}",
                        "role": f"shot_field:{field}",
                        "path": project.rel(sf_path),
                        "exists": sf_path.is_file(),
                    })
                except Exception as e:
                    pictures.append({
                        "slot": f"Picture {len(pictures) + 1}",
                        "role": f"shot_field:{field}",
                        "path": str(unit.data.get(field) or ""),
                        "exists": False,
                    })
                    errors.append(f"recipe {recipe_name!r} shot_field invalid: {e}")
            elif role == "cast_ref":
                refs = still_ad._resolve_unit_cast_refs(project, unit, state, explicit_key=item.get("ref_key"))
                if not refs and item.get("optional") is not True:
                    errors.append(f"recipe {recipe_name!r} cast_ref resolved no cast reference for {unit.id}")
                for who, ref_path in refs:
                    exists = ref_path.is_file()
                    pictures.append({
                        "slot": f"Picture {len(pictures) + 1}",
                        "role": f"cast:{who}",
                        "path": project.rel(ref_path) if exists else str(ref_path),
                        "exists": exists,
                    })
                    if not exists:
                        errors.append(f"recipe {recipe_name!r} cast reference missing: {ref_path}")
            elif role == "still_refs":
                refs = unit.data.get("still_refs", [])
                if isinstance(refs, dict):
                    refs = refs.get(state) or []
                for ref in refs:
                    p = project.root / ref
                    exists = p.is_file()
                    pictures.append({
                        "slot": f"Picture {len(pictures) + 1}",
                        "role": "still_ref",
                        "path": str(ref),
                        "exists": exists,
                    })
                    if not exists:
                        errors.append(f"still_refs file missing: {ref}")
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
        for item in raw_images:
            if (
                isinstance(item, dict)
                and str(item.get("role") or "") == "blocking"
                and str(item.get("pass") or "") in ("", "preview")
                and item.get("faceless") is False
                and unit.data.get("face_visible", True) is not False
            ):
                warnings.append(
                    f"recipe {recipe_name!r} sets faceless: false on blocking:preview with face_visible: true; "
                    "Qwen may trace the 3D CG stand-in face/shading verbatim instead of synthesizing live-action likeness"
                )
        max_imgs = int(recipe.get("max_images", still_ad.MAX_IMAGES))
        if len(pictures) > max_imgs:
            errors.append(f"recipe {recipe_name!r} stages {len(pictures)} images (max {max_imgs})")
        template = str(recipe.get("prompt_template") or "").strip()
        if not template:
            errors.append(f"recipe {recipe_name!r} has no prompt_template")
        else:
            cast_parts = still_ad._resolve_unit_cast_parts(project, unit, state)
            prompt = metaprompts.render_template(template, {
                "framing": " ".join(str(unit.data.get("framing") or "").split()),
                "picture": " ".join(str(unit.data.get("picture") or "").split()),
                "still": " ".join(str((unit.data.get("still") or {}).get(state) or "").split()),
                "style": still_ad._still_style(project, unit),
                "triggers": cast_parts["triggers"],
                "canon": cast_parts["canon"],
                "identity_triggers": cast_parts["identity_triggers"],
                "costume_triggers": cast_parts["costume_triggers"],
                "identity_canon": cast_parts["identity_canon"],
                "costume_canon": cast_parts["costume_canon"],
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
    if subj_spec:
        try:
            subject_pass = still_ad._validate_subject_pass(project, unit, state)
            if subject_pass is not None:
                sp_l = bool(subj_spec.get("lightning", True))
                sp_steps = int(subj_spec.get("steps", 4 if sp_l else 20))
                sp_cfg = float(subj_spec.get("cfg", 1.0 if sp_l else 2.5))
                sp_den = float(subj_spec.get("denoise", 1.0))
                sp_loras, _ = still_ad._stage2_cast_loras(project, unit, state)
                subject_pass["stage2_sampler"] = {
                    "workflow": str(subj_spec.get("workflow") or "qwen_masked_inpaint_v1"),
                    "lightning": sp_l,
                    "steps": sp_steps,
                    "cfg": sp_cfg,
                    "denoise": sp_den,
                    "loras": [n for n, _ in sp_loras],
                }
                if not sp_l and sp_cfg > 1.5:
                    warnings.append(
                        f"still_subject_pass sets lightning=false with cfg={sp_cfg}: fp8 Qwen portraits frequently "
                        "overflow to black NaN above cfg=1.5; prefer default 4-step Lightning (cfg=1.0)"
                    )
        except Exception as e:
            errors.append(f"still_subject_pass invalid: {e}")

    # Resolve effective workflow & sampler parameters (eliminating ad-hoc graph inspection scripts)
    def _shot_ov(key, default):
        if key not in unit.data or unit.data.get(key) is None:
            return default
        v = unit.data.get(key)
        if isinstance(v, dict):
            return v.get(state, v.get("default", default))
        return v

    if recipe_hit is not None:
        _, rspec = recipe_hit
        wf_name = str(rspec.get("workflow") or "qwen_edit_v1")
        r_lightning = bool(rspec.get("lightning", False))
        s_lightning = bool(_shot_ov("still_lightning", r_lightning))
        r_steps = int(rspec.get("steps", 4 if r_lightning else 20))
        r_cfg = float(rspec.get("cfg", 1.0 if r_lightning else 3.0))
        s_steps = int(_shot_ov("still_steps", 4 if (s_lightning and not r_lightning) else r_steps))
        s_cfg = float(_shot_ov("still_cfg", 1.0 if (s_lightning and not r_lightning) else r_cfg))
        s_denoise = float(_shot_ov("still_denoise", float(rspec.get("denoise", 1.0))))
    else:
        wf_name = str(unit.data.get("still_workflow", project.config.get("still_workflow", "qwen_edit_v1")))
        raw_l = unit.data.get("still_lightning", project.config.get("still_lightning", True))
        if isinstance(raw_l, dict):
            raw_l = raw_l.get(state, raw_l.get("default", True))
        s_lightning = bool(raw_l)
        raw_s = unit.data.get("still_steps", project.config.get("still_steps", 4 if s_lightning else 20))
        if isinstance(raw_s, dict):
            raw_s = raw_s.get(state, raw_s.get("default", 4 if s_lightning else 20))
        s_steps = int(raw_s)
        raw_c = unit.data.get("still_cfg", project.config.get("still_cfg", 1.0 if s_lightning else 3.0))
        if isinstance(raw_c, dict):
            raw_c = raw_c.get(state, raw_c.get("default", 1.0 if s_lightning else 3.0))
        s_cfg = float(raw_c)
        raw_d = unit.data.get("still_denoise", project.config.get("still_denoise", 1.0))
        if isinstance(raw_d, dict):
            raw_d = raw_d.get(state, raw_d.get("default", 1.0))
        s_denoise = float(raw_d)
    neg_prompt = ""
    try:
        wf_spec = recipes.load(wf_name, project=project)
        neg_prompt = str((wf_spec.get("defaults") or {}).get("negative_prompt") or "")
    except Exception as e:
        errors.append(f"workflow recipe {wf_name!r} invalid: {e}")
    sampler = {
        "workflow": wf_name,
        "lightning": s_lightning,
        "steps": s_steps,
        "cfg": s_cfg,
        "denoise": s_denoise,
        "negative_prompt": neg_prompt,
    }

    prompt_words = len(prompt.split())
    if prompt_words > 360:
        warnings.append(
            f"assembled prompt is {prompt_words} words (>360); avoid repeating cast/costume canon in still.{state} "
            "that is already injected from project.yaml"
        )

    # Multi-element unmasked denoise=1.0 structural warning
    if recipe_hit is None and not use_stage1_plate and subject_pass is None and s_denoise >= 0.99:
        has_cast_pic = any(p["role"].startswith("cast:") for p in pictures)
        has_still_ref = any(p["role"] == "still_ref" for p in pictures)
        ctext = " ".join([str(unit.data.get("framing") or ""), str(unit.data.get("picture") or ""), str((unit.data.get("still") or {}).get(state) or "")])
        if has_cast_pic and has_still_ref and _SECOND_FIGURE_RE.search(ctext):
            warnings.append(
                "Multi-element unmasked denoise=1.0 risk: pairing a cast reference + secondary human-shaped prop + "
                "cross-angle still_ref from empty noise can shift camera framing or leak cast identity onto the prop; "
                "use a spatially-locked/masked project recipe (`still_recipe`) instead."
            )

    # Built-in board vs still_ref RGB exposure & warmth check (eliminates ad-hoc PIL ImageStat scripts)
    exposure_check = None
    pic1_path = (project.root / pictures[0]["path"]) if pictures and pictures[0].get("exists") else None
    ref_paths = [project.root / p["path"] for p in pictures if p.get("role") == "still_ref" and p.get("exists")]
    if pic1_path and pic1_path.is_file() and ref_paths and ref_paths[0].is_file():
        try:
            from PIL import Image, ImageStat
            b_mean = [round(x, 1) for x in ImageStat.Stat(Image.open(pic1_path).convert("RGB")).mean]
            r_mean = [round(x, 1) for x in ImageStat.Stat(Image.open(ref_paths[0]).convert("RGB")).mean]
            b_luma = round(sum(b_mean) / 3.0, 1)
            r_luma = round(sum(r_mean) / 3.0, 1)
            b_warmth = round(b_mean[0] - b_mean[2], 1)
            r_warmth = round(r_mean[0] - r_mean[2], 1)
            exposure_check = {
                "board_rgb_mean": b_mean,
                "still_ref_rgb_mean": r_mean,
                "luma_delta": round(b_luma - r_luma, 1),
                "warmth_delta": round(b_warmth - r_warmth, 1),
            }
            if abs(b_luma - r_luma) > 25.0 or abs(b_warmth - r_warmth) > 22.0:
                warnings.append(
                    f"Board vs still_ref lighting mismatch: board RGB mean {b_mean} (warmth {b_warmth:+.1f}) vs "
                    f"still_ref {r_mean} (warmth {r_warmth:+.1f}); unmasked edit passes may stay tied to board exposure."
                )
        except Exception:
            exposure_check = None

    if recipe_hit is not None and prompt_words > 240 and unit.cast:
        warnings.append(
            f"custom recipe prompt is {prompt_words} words (>240); avoid micromanaging cast likeness/costume "
            "feature-by-feature when a cast LoRA + reference image are already attached"
        )
    has_still_ref = any(p.get("role") == "still_ref" for p in pictures)
    suggested_refs = [] if has_still_ref else _suggest_approved_still_refs(project, unit)
    if suggested_refs and recipe_hit is None:
        warnings.append(
            f"Approved same-cast/costume stills exist for continuity anchoring (Picture 3 via still_refs): "
            f"{', '.join(suggested_refs[:3])}"
        )

    return {
        "state": state,
        "route": route_name,
        "sampler": sampler,
        "pictures": pictures,
        "subject_pass": subject_pass,
        "prompt": prompt,
        "prompt_words": prompt_words,
        "exposure_check": exposure_check,
        "suggested_still_refs": suggested_refs,
        "errors": errors,
        "warnings": warnings,
    }



def _suggest_approved_still_refs(project, unit, limit: int = 4) -> list[str]:
    """Return C5-approved still paths from sibling shots sharing cast + costume (ADR 0010)."""
    if not unit.cast:
        return []
    want_cast = set(unit.cast)
    want_costume = unit.data.get("costume", unit.parent.get("costume"))
    units_by_shot = {}
    for u in shots.load(project):
        units_by_shot.setdefault(u.shot, []).append(u)
    found: list[str] = []
    seen: set[str] = set()
    for rec in reversed(decisions.read(project)):
        if rec.get("checkpoint") != "C5" or rec.get("verdict") != "approved":
            continue
        sc = str(rec.get("scope") or "")
        if not sc.startswith("shot:"):
            continue
        other_shot = sc.split(":", 1)[1].split(".")[0] if "." not in sc.split(":", 1)[1] else sc.split(":", 1)[1]
        if other_shot == unit.shot:
            continue
        other_units = units_by_shot.get(other_shot) or []
        if not any(
            (set(ou.cast) & want_cast)
            and (want_costume is None or ou.data.get("costume", ou.parent.get("costume")) == want_costume)
            for ou in other_units
        ):
            continue
        for rel in (rec.get("files") or []):
            rel_s = str(rel).strip()
            if not rel_s or rel_s in seen or not rel_s.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            if (project.root / rel_s).is_file():
                seen.add(rel_s)
                found.append(rel_s)
                if len(found) >= limit:
                    return found
    return found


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
    from .adapters import i2v as i2v_ad
    cast_cfg = project.config.get("cast") or {}
    if unit.route == "i2v":
        fam_label = "Wan" if i2v_ad.family(i2v_ad.resolve_models(project)) == "wan" else "LTX"
        for who in unit.cast:
            c = cast_cfg.get(who) or {}
            if not c.get("video_lora"):
                warnings.append(f"cast.{who} has no video_lora; {fam_label} i2v may drift")
    seeds = t.get("seeds")
    if isinstance(seeds, list) and len(seeds) == 1:
        warnings.append("take.seeds has only 1 seed; recommend >= 2 seeds to avoid stalling on a single bad roll")
    if not str(t.get("negative") or "").strip():
        warnings.append("take.negative is empty; adding negative constraints helps prevent drift/artefacts")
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
        retro = proposals.retrospective_status(project, u, "stills")
        if retro["retrospective_required"]:
            all_warnings.append(
                f"{u.id}: retrospective_required (hold_streak={retro['hold_streak']}, "
                f"quarantined_since_director={retro['quarantined_since_director']}) — {retro['guidance']}"
            )
        unit_reports.append({
            "unit": u.id,
            "cast": list(u.cast),
            "face_visible": u.data.get("face_visible", True) is not False,
            "stills": stills_plans,
            "take": take_plan,
            "open_director_notes": notes,
            "retrospective": retro,
        })
    from . import vision as vision_mod
    from .runtime import Runtime
    if Runtime(project).reviewer():
        try:
            vcfg = vision_mod.resolve_config(project, caller=None)
            if isinstance(vcfg, dict):
                tw = vision_mod.model_tier_warning(vcfg.get("provider"), vcfg.get("model"))
                if tw:
                    all_warnings.append(f"reviewer: {tw}")
        except Exception:
            pass
    return {
        "shot": units[0].shot,
        "ok": len(all_errors) == 0,
        "retrospective_required": any(u["retrospective"]["retrospective_required"] for u in unit_reports),
        "errors": all_errors,
        "warnings": all_warnings,
        "open_director_notes": all_open_notes,
        "units": unit_reports,
    }
