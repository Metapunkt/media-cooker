"""still: a photographic start frame from a 3D blocking render, built via versioned recipes
(`media_cooker/recipes/qwen_edit_v1.json`, `qwen_masked_inpaint_v1.json`, or `<project>/recipes/*.json`).

Picture 1 is the blocking render (camera, layout, light); Picture 2 onward are cast or look references.
Project-specific recipes (e.g., locked costume/prop workflows) live declaratively in
`<project>/metaprompts/stills.yaml` and run only when explicitly matched or opted in — never hardcoded here.
"""
from pathlib import Path
import re

from .. import gates, guards, identity, metaprompts, recipes

MAX_IMAGES = 3
_BAD_PRESERVE_DIRS = {"_hold", "_failed_gate", "_void"}
_INSERT_FRAMING_RE = re.compile(r"\b(ecu|extreme close-up|insert)\b", re.I)
_DEFAULT_BACK_CANON = metaprompts.DEFAULT_BACK_CANON

MODELS = dict(recipes.DEFAULT_MODELS)


def graph(images, prompt, seed, prefix, size=(1280, 720), loras=(), models=None, denoise=1.0, steps=4,
          cfg=1.0, lightning=True, workflow="qwen_edit_v1", project=None):
    """Build a ComfyUI still graph via the versioned recipe loader (defaults to `qwen_edit_v1`).
    images: ComfyUI input names, Picture 1 first. loras: [(file, strength), ...] stacked after Lightning.
    denoise < 1 starts from Picture 1 itself instead of noise, holding the board's framing and scale."""
    return recipes.build(
        workflow,
        project=project,
        images=images,
        prompt=prompt,
        seed=seed,
        prefix=prefix,
        size=size,
        loras=loras,
        models=models,
        denoise=denoise,
        steps=steps,
        cfg=cfg,
        lightning=lightning,
    )


GREY = (140, 140, 140)


def faceless_render(project, render_path, matte_path=None):
    """Grey out the 3D stand-in's head in Picture 1 before sending it to Qwen so the proxy's CG face can never bleed
    into the generated still (ADR-007 / repaint.faceless)."""
    from pathlib import Path
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    from .. import faces
    render_path = Path(render_path)
    info = faces.check(project, [render_path]).get(str(render_path.resolve()), {})
    if not info.get("bbox"):
        return render_path
    im = Image.open(render_path).convert("RGB")
    x0, y0, x1, y1 = info["bbox"]
    w, h = x1 - x0, y1 - y0
    head = Image.new("L", im.size, 0)
    ImageDraw.Draw(head).ellipse((x0 - 0.5 * w, y0 - 0.8 * h, x1 + 0.5 * w, y1 + 0.15 * h), fill=255)
    if matte_path and Path(matte_path).is_file():
        mat = Image.open(matte_path).convert("L").resize(im.size).filter(ImageFilter.MaxFilter(17)).point(lambda v: 255 if v > 127 else 0)
        head = ImageChops.multiply(head, mat)
    alpha = head.filter(ImageFilter.GaussianBlur(4))
    tmp_dir = project.root / ".media-cooker" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dst = tmp_dir / f"{render_path.stem}_faceless.png"
    Image.composite(Image.new("RGB", im.size, GREY), im, alpha).save(dst)
    return dst


def face_detail(
    project,
    comfy,
    still_path,
    face_ref,
    loras,
    seed,
    prefix,
    size=1024,
    denoise=0.82,
    max_turn=25.0,
    render_path=None,
    preserve_headwear=False,
    face_only=False,
    steps=4,
    cfg=1.0,
    lightning=True,
    max_edge_shift=28.0,
):
    """Detailer for medium/wide shots where the cast subject's face is a small fraction of the frame: crop around the face,
    repaint the face (or head when `face_only=False`) at 1024 px with the locked anchor and LoRA, and keep whichever of
    before/after scores higher without introducing background halo/bleed (ADR 0010)."""
    from pathlib import Path
    from PIL import Image, ImageDraw, ImageFilter, ImageStat
    from .. import faces
    still_path = Path(still_path)
    before = faces.check(project, [still_path]).get(str(still_path.resolve()), {})
    fallback = False
    if not before.get("bbox"):
        if render_path and Path(render_path).is_file():
            rinfo = faces.check(project, [Path(render_path)]).get(str(Path(render_path).resolve()), {})
            if rinfo.get("bbox"):
                im_w, im_h = Image.open(still_path).size
                rw, rh = Image.open(render_path).size
                rx0, ry0, rx1, ry1 = rinfo["bbox"]
                # Ignore tiny faces on the board that belong to background set dressing rather than foreground cast.
                if (ry1 - ry0) >= rh * 0.08:
                    before = {"bbox": [int(rx0 * im_w / rw), int(ry0 * im_h / rh), int(rx1 * im_w / rw), int(ry1 * im_h / rh)],
                              "sim": 0.0, "yaw": None}
                    fallback = True
        if not before.get("bbox"):
            return
    if (before.get("sim") or 0) >= 0.65:
        return
    im = Image.open(still_path).convert("RGB")
    x0, y0, x1, y1 = before["bbox"]
    # Skip prop faces (framed photograph on a shelf) and already-full close-ups.
    if (y1 - y0) < im.height * 0.08 or max(x1 - x0, y1 - y0) > im.height * 0.42:
        return
    cx, cy, s = (x0 + x1) / 2, (y0 + y1) / 2 - 0.1 * (y1 - y0), max(x1 - x0, y1 - y0)
    half = int(1.3 * s)
    box = (int(cx - half), int(cy - half), int(cx + half), int(cy + half))
    crop = im.crop(box).resize((size, size), Image.LANCZOS)
    orig = crop
    k = size / (2 * half)
    oval = Image.new("L", (size, size), 0)
    fcx_o, fcy_o = (cx - box[0]) * k, ((y0 + y1) / 2 - box[1]) * k
    if face_only:
        # Tight inner-face ellipse: decouples face likeness from hair, headwear, costume, and background wall.
        ex, ey = 0.48 * s * k, 0.56 * s * k
        ImageDraw.Draw(oval).ellipse((fcx_o - ex, fcy_o - ey, fcx_o + ex, fcy_o + ey), fill=255)
    elif preserve_headwear:
        ex, ey = 0.62 * s * k, 0.62 * s * k
        ImageDraw.Draw(oval).ellipse((fcx_o - ex, fcy_o - ey, fcx_o + ex, fcy_o + ey), fill=255)
    else:
        ex, ey = 0.62 * s * k, 0.8 * s * k
        ImageDraw.Draw(oval).ellipse((size / 2 - ex, size / 2 - ey - 0.05 * size, size / 2 + ex, size / 2 + ey), fill=255)
    # Blank out the inner face oval when sim < 0.35 so Qwen cannot hand back a CG or drifted face unchanged
    blank = (before.get("sim") or 0) < 0.35
    if blank:
        face_oval = Image.new("L", (size, size), 0)
        fcx, fcy = (cx - box[0]) * k, ((y0 + y1) / 2 - box[1]) * k
        fx, fy = 0.46 * (x1 - x0) * k, 0.5 * (y1 - y0) * k
        ImageDraw.Draw(face_oval).ellipse((fcx - fx, fcy - fy, fcx + fx, fcy + fy), fill=255)
        crop = Image.composite(Image.new("RGB", (size, size), GREY), crop, face_oval.filter(ImageFilter.GaussianBlur(6)))
    oval = oval.filter(ImageFilter.GaussianBlur(size // 40))
    tmp_dir = project.root / ".media-cooker" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    cpath = tmp_dir / f"{still_path.stem}_fcrop.png"
    mpath = tmp_dir / f"{still_path.stem}_fmask.png"
    alt = tmp_dir / f"{still_path.stem}_fp.png"
    crop.save(cpath)
    oval.convert("RGB").save(mpath)
    cname = comfy.stage(cpath, f"fk_fcrop_{still_path.stem}.png")
    mname = comfy.stage(mpath, f"fk_fmask_{still_path.stem}.png")
    rname = comfy.stage(face_ref, "fk_face_anchor.png")
    trig = ""
    for _c in (project.config.get("cast") or {}).values():
        if isinstance(_c, dict) and _c.get("trigger"):
            trig = _c["trigger"].strip() + " "
            break
    if face_only:
        prompt = (f"{trig}Picture 1 is a close crop of a film frame; the subject's face is a grey placeholder. "
                  "Draw only their real photographic face inside the face area so they are exactly the person from Picture 2: "
                  "the same face shape, eyes, natural brows, nose, lips, cheekbones, and skin tone with real pores and texture, no makeup. "
                  "Do not alter the hair, hairline, headwear, collar, costume, or background. "
                  "Keep the exact head angle, expression, lighting, colour and focus of Picture 1; change nothing else.") if blank else (
                  f"{trig}Picture 1 is a close crop of a film frame. Redraw only the subject's face so they are "
                  "exactly the person from Picture 2: the same face shape, eyes, natural brows, nose, lips, cheekbones, and skin tone "
                  "with real pores and texture, no makeup. Do not alter the hair, hairline, headwear, collar, costume, or background. "
                  "Keep the exact head angle, expression, lighting, colour and focus of Picture 1; change nothing else.")
    elif preserve_headwear:
        prompt = (f"{trig}Picture 1 is a close crop of a film frame; the subject's face is a grey placeholder beneath her wrapped headwear. "
                  "Draw only her real photographic face there so she is exactly the person from Picture 2: the same face shape, "
                  "eyes, natural brows, nose, lips, cheekbones, and skin tone with real pores and texture, no makeup. "
                  "Do not draw bare hair or alter the wrapped headwear/gele covering her forehead and head. "
                  "Keep the exact headwear, earrings, head angle, expression, lighting, colour and focus of Picture 1; change nothing else.") if blank else (
                  f"{trig}Picture 1 is a close crop of a film frame. Redraw only the subject's face beneath her wrapped headwear so she is "
                  "exactly the person from Picture 2: the same face shape, eyes, natural brows, nose, lips, cheekbones, and skin tone "
                  "with real pores and texture, no makeup. Do not draw bare hair or alter the wrapped headwear/gele covering her forehead and head. "
                  "Keep the exact headwear, earrings, head angle, expression, lighting, colour and focus of Picture 1; change nothing else.")
    else:
        prompt = (f"{trig}Picture 1 is a close crop of a film frame; the subject's face is a grey placeholder. "
                  "Draw their real photographic face and hair there so they are "
                  "exactly the person from Picture 2: the same face shape, eyes, natural brows, nose, lips, skin tone "
                  "with real pores and texture, hairline and hair, no makeup. "
                  "Keep the head angle, lighting, colour and focus of Picture 1 exactly; change "
                  "nothing else.") if blank else (
                  f"{trig}Picture 1 is a close crop of a film frame. Redraw only the subject's face and hair so they are "
                  "exactly the person from Picture 2: the same face shape, eyes, natural brows, nose, lips, skin tone "
                  "with real pores and texture, hairline and hair, no makeup. "
                  "Keep the head angle, expression, lighting, colour and focus of Picture 1 exactly; change "
                  "nothing else.")
    d = 1.0 if blank else denoise
    g = recipes.build(
        "qwen_masked_inpaint_v1",
        project=project,
        images=[cname, rname],
        mask_image=mname,
        prompt=prompt,
        seed=seed,
        prefix=f"{prefix}_fp",
        size=(size, size),
        loras=loras,
        denoise=d,
        steps=int(steps),
        cfg=float(cfg),
        lightning=bool(lightning),
    )
    comfy.free()
    res = comfy.run(g)
    comfy.fetch(res, alt, node="16")
    rep = Image.open(alt).convert("RGB").resize((size, size), Image.LANCZOS)
    # A CG stand-in (sim < 0.2) has plastic skin. Regrading the new face to those stats paints the proxy back on.
    if blank and not fallback and (before.get("sim") or 0) >= 0.2:
        sr = ImageStat.Stat(rep, face_oval)
        so = ImageStat.Stat(orig, face_oval)
        chans = []
        for c, ch in enumerate(rep.split()):
            rm, rs = sr.mean[c], sr.stddev[c] + 1e-3
            om, os_ = so.mean[c], so.stddev[c]
            scale = 0.5 + 0.5 * os_ / rs
            chans.append(ch.point(lambda v, rm=rm, scale=scale, om=om: max(0, min(255, int(round((v - rm) * scale + om))))))
        rep = Image.merge("RGB", chans)
    # Boundary halo guard: reject overwrites that paint a strong colour shift along the outer feather band
    # (e.g. blue/bright wall halos or hair-spill artifacts around the head silhouette).
    if max_edge_shift is not None and max_edge_shift > 0:
        band = oval.point(lambda v: 255 if 24 <= v <= 220 else 0)
        if band.getbbox():
            o_stat = ImageStat.Stat(orig, band)
            r_stat = ImageStat.Stat(rep, band)
            edge_shift = sum(abs(r_stat.mean[i] - o_stat.mean[i]) for i in range(3)) / 3.0
            if edge_shift > float(max_edge_shift):
                for p in (cpath, mpath, alt):
                    p.unlink(missing_ok=True)
                print(
                    f"COOKER FACE_DETAIL REJECT {still_path.name}: outer-band shift {edge_shift:.1f} > {max_edge_shift:.1f} (halo guard)",
                    flush=True,
                )
                return
    rep = rep.resize((2 * half, 2 * half), Image.LANCZOS)
    a = oval.resize((2 * half, 2 * half))
    out = im.copy()
    out.paste(Image.composite(rep, im.crop(box), a), box[:2])
    out.save(alt)
    after = faces.check(project, [alt]).get(str(alt.resolve()), {})
    for p in (cpath, mpath):
        p.unlink(missing_ok=True)
    if before.get("yaw") is not None and (after.get("yaw") is None or abs(after["yaw"] - before["yaw"]) > max_turn):
        alt.unlink(missing_ok=True)
        return
    if (after.get("sim") or -1) > (before.get("sim") or -1):
        still_path.with_name(still_path.stem + "_prefp.png").write_bytes(still_path.read_bytes())
        still_path.write_bytes(alt.read_bytes())
    alt.unlink(missing_ok=True)


def _render_blocking_pass(project, unit, state, render, pass_name: str) -> Path:
    """Resolve or render a named blocking pass (e.g. `bare`) for Picture 1 when newer than board preview."""
    from .. import blocking
    dst = render.with_name(f"{unit.id}_{state}_{pass_name}.png")
    if dst.is_file() and dst.stat().st_mtime >= render.stat().st_mtime:
        return dst
    blocking.render(project, [unit], passes=(pass_name,))
    if not dst.is_file():
        raise FileNotFoundError(f"{dst.name} was not rendered by blocking pass {pass_name!r}")
    return dst


def _resolve_shot_field_path(project, unit, state: str, spec: dict, render: Path) -> Path:
    """Resolve a project-relative image path declared on a shot card field (e.g. `still_refine_from`)."""
    field = str(spec.get("field") or "").strip()
    if not field:
        raise ValueError(f"{unit.id}: recipe image with role='shot_field' requires `field`")
    raw = unit.data.get(field)
    if isinstance(raw, dict):
        raw = raw.get(state) or raw.get("default")
    rel = str(raw or "").strip()
    if not rel:
        if spec.get("fallback") == "blocking":
            return render
        raise ValueError(f"{unit.id}: shot card field {field!r} is required by this recipe")
    src = (project.root / rel).resolve()
    try:
        src.relative_to(project.root.resolve())
    except ValueError:
        raise ValueError(f"{unit.id}: {field}={rel!r} must stay inside project root") from None
    if not src.is_file():
        raise FileNotFoundError(f"{unit.id}: {field} file missing: {rel}")
    return src


def _resolve_unit_cast_refs(project, unit, state: str, explicit_key: str | None = None) -> list[tuple[str, Path]]:
    """Resolve the shot's cast reference images using the same `face_visible` / `cast_ref` rules as `_authored`."""
    face_visible = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    cast_cfg = project.config.get("cast") or {}
    out: list[tuple[str, Path]] = []
    if unit.data.get("cast_ref") is False and not explicit_key:
        return out
    for who in unit.cast:
        c = cast_cfg.get(who)
        if not isinstance(c, dict):
            continue
        refs = c.get("references", [])
        chosen: list[str] = []
        if face_visible:
            if isinstance(refs, dict):
                ref_key = explicit_key or unit.data.get("cast_ref") or costume
                picked = refs.get(ref_key) or refs.get(costume) or refs.get("default", [])
                chosen = [picked] if isinstance(picked, str) else list(picked or [])
            else:
                chosen = [refs] if isinstance(refs, str) else list(refs or [])
        else:
            if isinstance(refs, dict):
                ref_key = explicit_key or unit.data.get("cast_ref") or "back"
                picked = refs.get(ref_key)
                if picked:
                    chosen = [picked] if isinstance(picked, str) else list(picked)
        for ref in chosen:
            out.append((who, project.root / ref))
    return out


def _resolve_unit_cast_parts(project, unit, state: str) -> dict[str, str]:
    """Return decoupled identity vs. costume trigger and canon text for a unit's cast members (ADR 0010)."""
    face_visible = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    cast_cfg = project.config.get("cast") or {}
    stills_cfg = metaprompts.load_stills_config(project)
    back_default = str(stills_cfg.get("default_back_canon") or _DEFAULT_BACK_CANON).strip()
    skip_cast_ref = (unit.data.get("cast_ref") is False)
    id_trigs, cos_trigs, id_canon, cos_canon = [], [], [], []
    for who in unit.cast:
        c = cast_cfg.get(who)
        if not isinstance(c, dict):
            continue
        id_trigs.append(c.get("trigger", ""))
        cos_trigs.append((c.get("tokens") or {}).get(costume, ""))
        if face_visible:
            id_canon.append(c.get("canon", ""))
            cos_canon.append((c.get("costumes") or {}).get(costume, ""))
        else:
            id_canon.append(back_default if skip_cast_ref else (c.get("canon_back") or back_default))
            cos_canon.append((c.get("costumes_back") or {}).get(costume, ""))
    join = lambda xs: " ".join(x.strip() for x in xs if x and x.strip())
    id_t, cos_t = join(id_trigs), join(cos_trigs)
    id_c, cos_c = join(id_canon), join(cos_canon)
    return {
        "identity_triggers": id_t,
        "costume_triggers": cos_t,
        "identity_canon": id_c,
        "costume_canon": cos_c,
        "triggers": join([id_t, cos_t]),
        "canon": join([id_c, cos_c]),
    }


def _resolve_unit_cast_text(project, unit, state: str) -> tuple[str, str]:
    """Return `(triggers, canon)` text snippets for a unit's cast members."""
    parts = _resolve_unit_cast_parts(project, unit, state)
    return parts["triggers"], parts["canon"]


def _effective_subject_pass(unit, state: str, recipe_hit) -> dict | None:
    """Resolve `still_subject_pass`, honouring recipe-level `subject_pass: false` overrides (ADR 0008)."""
    if recipe_hit is not None:
        _, recipe = recipe_hit
        if recipe.get("subject_pass") is False:
            return None
    return _subject_pass_spec(unit, state)


def _stage_recipe_images(project, comfy, unit, state, render: Path, spec: dict, idx: int) -> list[str]:
    """Resolve and stage one image slot entry declared in a project recipe (`metaprompts/stills.yaml`)."""
    from PIL import Image
    role = str(spec.get("role") or ("blocking" if idx == 0 else "asset")).strip()
    if role == "blocking":
        pass_name = str(spec.get("pass") or "").strip()
        src = _render_blocking_pass(project, unit, state, render, pass_name) if pass_name else render
        # Guard (ADR 0010): blank the 3D stand-in's head on preview boards when face_visible is true
        # (unless the recipe explicitly opts out with `faceless: false`) so Qwen treats the Blender
        # figure as a pose/staging proxy rather than tracing the 3D CG doll face verbatim.
        if (
            pass_name in ("", "preview")
            and unit.data.get("face_visible", True) is not False
            and spec.get("faceless", True) is not False
            and unit.cast
        ):
            matte = unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"
            src = faceless_render(project, src, matte)
        stage_name = spec.get("stage_name") or f"fk_{unit.id}_{state}.png"
        return [comfy.stage(src, str(stage_name))]
    if role == "shot_field":
        src = _resolve_shot_field_path(project, unit, state, spec, render)
        stage_name = spec.get("stage_name") or f"fk_{unit.id}_{state}_{src.stem}.png"
        return [comfy.stage(src, str(stage_name))]
    if role == "cast_ref":
        refs = _resolve_unit_cast_refs(project, unit, state, explicit_key=spec.get("ref_key"))
        if not refs and spec.get("optional") is not True:
            raise FileNotFoundError(f"{unit.id}: recipe cast_ref slot resolved no cast reference")
        staged = []
        for i, (who, ref_path) in enumerate(refs):
            if not ref_path.is_file():
                raise FileNotFoundError(f"{unit.id}: cast reference missing: {ref_path}")
            stage_name = spec.get("stage_name") or f"fk_{who}_ref_{idx}_{i}.png"
            staged.append(comfy.stage(ref_path, str(stage_name)))
        return staged
    if role == "still_refs":
        refs = unit.data.get("still_refs", [])
        if isinstance(refs, dict):
            refs = refs.get(state) or []
        staged = []
        for i, rel in enumerate(refs):
            ref_path = project.root / rel
            if not ref_path.is_file():
                raise FileNotFoundError(f"{unit.id}: still_refs file missing: {rel}")
            staged.append(comfy.stage(ref_path, f"fk_{unit.id}_ref{idx}_{i}.png"))
        return staged
    rel = str(spec.get("path") or "").strip()
    if not rel:
        raise ValueError(f"{unit.id}: recipe image #{idx + 1} needs a `path`")
    src = project.root / rel
    if not src.is_file():
        raise FileNotFoundError(f"{rel} is missing (required by project still recipe)")
    crop = spec.get("crop")
    if isinstance(crop, (list, tuple)) and len(crop) == 4:
        x0, y0, x1, y1 = [float(v) for v in crop]
        im = Image.open(src).convert("RGB")
        w, h = im.size
        box = (
            int(round(x0 * w)) if x0 <= 1.0 else int(round(x0)),
            int(round(y0 * h)) if y0 <= 1.0 else int(round(y0)),
            int(round(x1 * w)) if x1 <= 1.0 else int(round(x1)),
            int(round(y1 * h)) if y1 <= 1.0 else int(round(y1)),
        )
        tmp_name = str(spec.get("tmp_name") or f"recipe_crop_{idx}_{src.stem}.png")
        dst = project.root / ".media-cooker" / "tmp" / tmp_name
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.crop(box).save(dst)
        src = dst
    stage_name = str(spec.get("stage_name") or f"fk_{src.stem}.png")
    return [comfy.stage(src, stage_name)]


def _prepare_project_recipe(project, comfy, unit, state, render: Path, recipe_name: str, recipe: dict):
    """Prepare images, prompt, and workflow parameters for a project-declared recipe in `metaprompts/stills.yaml`."""
    req_any = recipe.get("require_any_field") or []
    if req_any and not any(str(unit.data.get(k) or "").strip() for k in req_any):
        raise ValueError(
            f"{unit.id} (recipe {recipe_name!r}) needs at least one of {req_any} in shot.yaml"
        )
    blocking_pass = str(recipe.get("blocking_pass") or "").strip()
    raw_images = recipe.get("images") or []
    first_role = str(raw_images[0].get("role") or "").strip() if raw_images else ""
    images: list[str] = []
    if first_role in ("blocking", "shot_field"):
        for idx, item in enumerate(raw_images):
            images.extend(_stage_recipe_images(project, comfy, unit, state, render, item, idx))
    else:
        pic1 = _render_blocking_pass(project, unit, state, render, blocking_pass) if blocking_pass else render
        images.append(comfy.stage(pic1, f"fk_{unit.id}_{state}.png"))
        for idx, item in enumerate(raw_images, start=1):
            images.extend(_stage_recipe_images(project, comfy, unit, state, render, item, idx))
    max_imgs = int(recipe.get("max_images", MAX_IMAGES))
    if len(images) > max_imgs:
        raise ValueError(f"{unit.id}: recipe {recipe_name!r} staged {len(images)} images (max {max_imgs})")
    template = str(recipe.get("prompt_template") or "").strip()
    if not template:
        raise ValueError(f"{unit.id}: recipe {recipe_name!r} has no prompt_template")
    cast_parts = _resolve_unit_cast_parts(project, unit, state)
    ctx = {
        "framing": " ".join(str(unit.data.get("framing") or "").split()),
        "picture": " ".join(str(unit.data.get("picture") or "").split()),
        "still": " ".join(str((unit.data.get("still") or {}).get(state) or "").split()),
        "style": _still_style(project, unit),
        "triggers": cast_parts["triggers"],
        "canon": cast_parts["canon"],
        "identity_triggers": cast_parts["identity_triggers"],
        "costume_triggers": cast_parts["costume_triggers"],
        "identity_canon": cast_parts["identity_canon"],
        "costume_canon": cast_parts["costume_canon"],
        "shot": unit.shot,
        "unit": unit.id,
        "state": state,
    }
    prompt = metaprompts.render_template(template, ctx)
    params = {
        "workflow": str(recipe.get("workflow") or "qwen_edit_v1"),
        "denoise": float(recipe.get("denoise", 1.0)),
        "lightning": bool(recipe.get("lightning", False)),
        "steps": int(recipe.get("steps", 4 if recipe.get("lightning") else 20)),
        "cfg": float(recipe.get("cfg", 1.0 if recipe.get("lightning") else 3.0)),
        "use_cast_loras": bool(recipe.get("use_cast_loras", False)),
        # Project-declared recipes opt in explicitly to post-render face_detail (ADR 0002 / ADR 0010).
        "face_detail": recipe.get("face_detail", False),
        "size": tuple(recipe["size"]) if recipe.get("size") else None,
    }
    return images, prompt, params


def generate(project, comfy, unit, state, seeds, out_dir):
    """Candidates for one unit state: <out_dir>/<unit>_<state>_s<seed>.png.

    Route priority (explicit opt-in only):
      1. Project-declared recipe in `<project>/metaprompts/stills.yaml` (matched by `still_recipe` or `when:`)
      2. Stage-1 clean room plate + Stage-2 masked cast pass (`still_subject_pass.stage1: plate`)
      3. Standard authored still (`still.<state>` + cast refs + `still_refs`)
    """
    render = from_still(project, unit, state) or unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    if not render.is_file():
        raise FileNotFoundError(f"{render}: run cooker block {unit.shot} first")
    matte = unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"
    size = tuple(unit.data.get("still_size", project.config.get("working_size", (1280, 720))))
    recipe_hit = metaprompts.resolve_still_recipe(project, unit, state)
    subj_spec = _effective_subject_pass(unit, state, recipe_hit)
    _validate_preserve(project, unit, state, render)
    if subj_spec:
        _validate_subject_pass(project, unit, state, size=size)
    use_stage1_plate = _uses_stage1_plate(subj_spec)
    subject_loras = []
    recipe_params = None
    if recipe_hit is not None:
        recipe_name, recipe = recipe_hit
        images, prompt, recipe_params = _prepare_project_recipe(project, comfy, unit, state, render, recipe_name, recipe)
        subject_loras, face_anchor = _stage2_cast_loras(project, unit, state)
        loras = list(subject_loras) if recipe_params.get("use_cast_loras") else []
        print(f"COOKER STILL ROUTE recipe:{recipe_name} workflow={recipe_params['workflow']}", flush=True)
    elif use_stage1_plate:
        plate_path = _resolve_stage1_plate(project, unit, state, subj_spec)
        images, loras, subject_loras, face_anchor, prompt = _authored_plate_stage1(project, comfy, unit, state, plate_path, subj_spec)
        print(f"COOKER STILL ROUTE stage1_plate {project.rel(plate_path)}", flush=True)
    else:
        images, loras, face_anchor, prompt = _authored(project, comfy, unit, state, render, matte)
        subject_loras = list(loras)
    made = []
    for seed in seeds:
        comfy.free()
        if recipe_params is not None:
            workflow = recipe_params["workflow"]
            # Allow explicit shot-level technical steering overrides on top of recipe defaults (ADR 0009).
            def _shot_ov(key, default):
                if key not in unit.data or unit.data.get(key) is None:
                    return default
                v = unit.data.get(key)
                if isinstance(v, dict):
                    return v.get(state, v.get("default", default))
                return v
            lightning = bool(_shot_ov("still_lightning", recipe_params["lightning"]))
            denoise = float(_shot_ov("still_denoise", recipe_params["denoise"]))
            default_steps = 4 if (lightning and not recipe_params["lightning"]) else recipe_params["steps"]
            default_cfg = 1.0 if (lightning and not recipe_params["lightning"]) else recipe_params["cfg"]
            steps = int(_shot_ov("still_steps", default_steps))
            cfg = float(_shot_ov("still_cfg", default_cfg))
        else:
            workflow = str(unit.data.get("still_workflow", project.config.get("still_workflow", "qwen_edit_v1")))
            denoise = unit.data.get("still_denoise", project.config.get("still_denoise", 1.0))
            if isinstance(denoise, dict):
                denoise = denoise.get(state, denoise.get("default", 1.0))
            denoise = float(denoise)
            lightning = unit.data.get("still_lightning", project.config.get("still_lightning", True))
            if isinstance(lightning, dict):
                lightning = lightning.get(state, lightning.get("default", True))
            lightning = bool(lightning)
            default_steps = 4 if lightning else 20
            default_cfg = 1.0 if lightning else 3.0
            steps = unit.data.get("still_steps", project.config.get("still_steps", default_steps))
            if isinstance(steps, dict):
                steps = steps.get(state, steps.get("default", default_steps))
            steps = int(steps)
            cfg = unit.data.get("still_cfg", project.config.get("still_cfg", default_cfg))
            if isinstance(cfg, dict):
                cfg = cfg.get(state, cfg.get("default", default_cfg))
            cfg = float(cfg)
        _rec_sz = recipe_params.get("size") if recipe_params else None
        size = tuple(unit.data.get("still_size", _rec_sz or project.config.get("working_size", (1280, 720))))
        result = comfy.run(graph(images, prompt, seed, f"cooker/{unit.id}_{state}", size, loras,
                                 denoise=denoise, steps=steps, cfg=cfg, lightning=lightning,
                                 workflow=workflow, project=project))
        dst = comfy.fetch(result, out_dir / f"{unit.id}_{state}_s{seed}.png", node="16")
        if guards.blank(dst):
            # Automatic 1x VRAM-free retry on transient ComfyUI black/flat NaN voids.
            # When non-Lightning Qwen fp8mixed returns NaN (especially without LoRAs), fall back
            # cleanly to 4-step bf16 Lightning (steps=4, cfg=1.0) which is immune to bare-fp8 NaN.
            try:
                comfy.free(unload=True)
            except Exception:
                pass
            if not lightning:
                retry_lightning, retry_steps, retry_cfg = True, 4, 1.0
                print(
                    f"COOKER VOID RETRY {dst}: black/flat result (fp8 NaN at cfg={cfg}); "
                    f"freed VRAM and falling back to 4-step Lightning (cfg=1.0)",
                    flush=True,
                )
            else:
                retry_lightning, retry_steps, retry_cfg = lightning, steps, cfg
                print(f"COOKER VOID RETRY {dst}: black/flat result; freed VRAM and retrying once", flush=True)
            result = comfy.run(graph(images, prompt, seed, f"cooker/{unit.id}_{state}", size, loras,
                                     denoise=denoise, steps=retry_steps, cfg=retry_cfg, lightning=retry_lightning,
                                     workflow=workflow, project=project))
            dst = comfy.fetch(result, out_dir / f"{unit.id}_{state}_s{seed}.png", node="16")
            if guards.void(dst):
                continue
        if subj_spec:
            ok_subj = subject_detail(project, comfy, dst, unit, state, subject_loras, seed, f"cooker/{unit.id}_{state}_s{seed}")
            if ok_subj is False:
                guards.void_force(dst, reason="Stage-2 subject_detail returned black/flat (fp8 NaN)")
                continue
        fd_cfg = unit.data.get("still_face_detail", False) if recipe_params is None else recipe_params.get("face_detail", False)
        run_face_detail = bool(fd_cfg)
        if run_face_detail and unit.data.get("face_visible", True):
            fd_opts = fd_cfg if isinstance(fd_cfg, dict) else {}
            fd_ref = (project.root / fd_opts["ref"]) if fd_opts.get("ref") else face_anchor
            if fd_ref and Path(fd_ref).is_file():
                face_detail(
                    project,
                    comfy,
                    dst,
                    fd_ref,
                    subject_loras,
                    seed,
                    f"cooker/{unit.id}_{state}_s{seed}",
                    denoise=float(fd_opts.get("denoise", 0.82)),
                    render_path=render,
                    preserve_headwear=bool(fd_opts.get("preserve_headwear")),
                    face_only=bool(fd_opts.get("face_only")),
                    steps=int(fd_opts.get("steps", 4)),
                    cfg=float(fd_opts.get("cfg", 1.0)),
                    lightning=bool(fd_opts.get("lightning", True)),
                    max_edge_shift=float(fd_opts.get("max_edge_shift", 28.0)),
                )
        preserve_locked_print(project, unit, state, dst, render)
        made.append(dst)
        print("COOKER STILL", made[-1], flush=True)
    return made, prompt


def _uses_stage1_plate(spec: dict | None) -> bool:
    """True when `still_subject_pass` declares a clean Stage-1 plate (explicit `stage1_plate`, `stage1: plate`, or `use_plate`)."""
    return bool(spec and (spec.get("stage1") == "plate" or spec.get("use_plate") or spec.get("stage1_plate")))


def _stage1_excludes_actor(project, unit, state: str, spec: dict | None) -> bool:
    """True when Stage 1 rendered a clean room plate without the foreground 3D actor proxy."""
    if not spec:
        return False
    if spec.get("composite_board") is not None:
        return bool(spec.get("composite_board"))
    if _uses_stage1_plate(spec):
        return True
    recipe_hit = metaprompts.resolve_still_recipe(project, unit, state)
    if recipe_hit is not None:
        _, rec = recipe_hit
        passes = [str(rec.get("blocking_pass") or "")]
        for im_s in rec.get("images") or []:
            if isinstance(im_s, dict) and str(im_s.get("role") or "blocking") == "blocking":
                passes.append(str(im_s.get("pass") or ""))
        if any("plate" in p for p in passes):
            return True
    return False


def _resolve_subject_matte(project, unit, state: str, spec: dict | None) -> Path:
    explicit = str((spec or {}).get("matte") or "").strip()
    if explicit:
        return project.root / explicit
    return unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"


def _subject_pass_spec(unit, state: str) -> dict | None:
    """Resolve optional two-stage masked subject repaint config (`still_subject_pass`) for one state."""
    raw = unit.data.get("still_subject_pass")
    if not isinstance(raw, dict):
        return None
    if state in raw and isinstance(raw[state], dict):
        spec = raw[state]
    elif "default" in raw and isinstance(raw["default"], dict):
        spec = raw["default"]
    elif any(k in raw for k in ("box", "crop", "cast_ref", "denoise", "prompt", "matte", "mask_mode", "stage1", "use_plate", "stage1_plate", "composite_board", "enabled")):
        spec = raw
    else:
        return None
    if spec.get("enabled") is False:
        return None
    return spec


def _resolve_box_px(box, size: tuple[int, int]) -> tuple[int, int, int, int]:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError(f"box must be [x0, y0, x1, y1], got {box!r}")
    vals = [float(v) for v in box]
    w, h = size
    if all(0.0 <= v <= 1.0 for v in vals):
        x0, y0 = int(round(vals[0] * w)), int(round(vals[1] * h))
        x1, y1 = int(round(vals[2] * w)), int(round(vals[3] * h))
    else:
        x0, y0, x1, y1 = (int(round(v)) for v in vals)
    x0, y0 = max(0, min(w - 1, x0)), max(0, min(h - 1, y0))
    x1, y1 = max(x0 + 1, min(w, x1)), max(y0 + 1, min(h, y1))
    if (x1 - x0) < 16 or (y1 - y0) < 16:
        raise ValueError(f"box too small at {size}: {(x0, y0, x1, y1)}")
    return (x0, y0, x1, y1)


def _resolve_subject_ref(project, unit, spec: dict) -> Path | None:
    explicit = spec.get("cast_ref")
    if isinstance(explicit, str) and ("/" in explicit or explicit.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))):
        return project.root / explicit
    face_visible = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    cast_cfg = project.config.get("cast") or {}
    for who in unit.cast:
        c = cast_cfg.get(who)
        if not isinstance(c, dict):
            continue
        refs = c.get("references", {})
        if isinstance(refs, dict):
            if isinstance(explicit, str) and explicit in refs:
                picked = refs[explicit]
            elif not face_visible:
                picked = refs.get("back") or refs.get(costume) or refs.get("default")
            else:
                picked = refs.get(costume) or refs.get("default")
            if isinstance(picked, list):
                picked = picked[0] if picked else None
            if isinstance(picked, str) and picked:
                return project.root / picked
        elif isinstance(refs, str) and refs:
            return project.root / refs
    return None


def _resolve_stage1_plate(project, unit, state: str, spec: dict) -> Path:
    explicit = spec.get("stage1_plate")
    if isinstance(explicit, str) and explicit.strip():
        return project.root / explicit.strip()
    return unit.folder / "blocking" / f"{unit.id}_{state}_plate.png"


def _stage1_plate_prompt(project, unit, state: str, spec: dict) -> str:
    custom = str(spec.get("stage1_prompt") or "").strip()
    if custom:
        body = custom
    else:
        stills_cfg = metaprompts.load_stills_config(project)
        body = str(stills_cfg.get("default_stage1_plate_prompt") or metaprompts.DEFAULT_STAGE1_PLATE_PROMPT).strip()
    style = re.sub(r"\bOne person only\.?\s*", "", _still_style(project, unit), flags=re.I).strip()
    return " ".join(x for x in (body, style) if x)


def _stage2_cast_loras(project, unit, state: str):
    """Collect cast still LoRAs and front face anchor strictly for Stage 2 (`subject_detail` / `face_detail`)."""
    subject_loras = []
    face_anchor = None
    face_visible = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    for who in unit.cast:
        c = (project.config.get("cast") or {}).get(who) or {}
        if c.get("lora"):
            strength = unit.data.get("still_lora_strength", c.get("lora_strength", 1.0))
            if isinstance(strength, dict):
                strength = strength.get(state, strength.get("default", c.get("lora_strength", 1.0)))
            subject_loras.append((c["lora"], float(strength)))
        if face_visible and face_anchor is None:
            crefs = c.get("references", {})
            if isinstance(crefs, dict):
                picked = crefs.get(costume) or crefs.get("default")
                if isinstance(picked, list):
                    picked = picked[0] if picked else None
                if isinstance(picked, str) and picked:
                    face_anchor = project.root / picked
            elif isinstance(crefs, str) and crefs:
                face_anchor = project.root / crefs
    return subject_loras, face_anchor


def _authored_plate_stage1(project, comfy, unit, state: str, plate_path: Path, spec: dict):
    """Stage 1 on a clean room plate (without cast proxy): runs without cast LoRAs, cast triggers, or cast refs
    so Stage 1 renders a 100% clean photographic room + props with zero proxy ghost behind the Stage 2 subject."""
    images = [comfy.stage(plate_path, f"fk_{unit.id}_{state}_plate.png")]
    refs = unit.data.get("still_refs", [])
    if isinstance(refs, dict):
        refs = refs.get(state) or []
    for i, ref in enumerate(refs):
        images.append(comfy.stage(project.root / ref, f"fk_{unit.id}_ref{i}.png"))
    if len(images) > MAX_IMAGES:
        raise ValueError(f"{unit.id}: {len(images)} Stage-1 plate images exceeds Qwen's {MAX_IMAGES}-image limit")
    subject_loras, face_anchor = _stage2_cast_loras(project, unit, state)
    prompt = _stage1_plate_prompt(project, unit, state, spec)
    return images, [], subject_loras, face_anchor, prompt


def _validate_subject_pass(project, unit, state: str, size: tuple[int, int] = (1280, 720)) -> dict | None:
    """Validate still_subject_pass coordinates, optional stage1 clean plate, and cast reference before ComfyUI runs."""
    spec = _subject_pass_spec(unit, state)
    if spec is None:
        return None
    if not unit.cast:
        raise ValueError(f"{unit.id} still_subject_pass requires at least one character in cast")
    ref = _resolve_subject_ref(project, unit, spec)
    if ref is None or not ref.is_file():
        raise FileNotFoundError(
            f"{unit.id} still_subject_pass cast reference missing ({ref}); configure cast.<who>.references or still_subject_pass.cast_ref"
        )
    stage1_plate_rel = None
    if _uses_stage1_plate(spec):
        plate = _resolve_stage1_plate(project, unit, state, spec)
        if not plate.is_file():
            raise FileNotFoundError(
                f"{unit.id} still_subject_pass.stage1=plate missing ({plate}); run `cooker block {unit.shot} --passes plate_cycles`"
            )
        stage1_plate_rel = project.rel(plate)
    matte = _resolve_subject_matte(project, unit, state, spec)
    if spec.get("box"):
        bx = _resolve_box_px(spec["box"], size)
    else:
        if not matte.is_file():
            raise FileNotFoundError(
                f"{unit.id} still_subject_pass needs `box: [x0, y0, x1, y1]` or {project.rel(matte)}"
            )
        bx = None
    if spec.get("crop"):
        cx = _resolve_box_px(spec["crop"], size)
        if bx is not None and (cx[0] > bx[0] or cx[1] > bx[1] or cx[2] < bx[2] or cx[3] < bx[3]):
            raise ValueError(f"{unit.id} still_subject_pass.crop {cx} must enclose box {bx}")
    out = {
        "cast_ref": project.rel(ref),
        "spec": spec,
        "composite_board": _stage1_excludes_actor(project, unit, state, spec),
    }
    if stage1_plate_rel:
        out["stage1_plate"] = stage1_plate_rel
    return out


def _matte_bbox_px(matte_path: Path, size: tuple[int, int]) -> tuple[int, int, int, int] | None:
    from PIL import Image
    m = Image.open(matte_path).convert("L").resize(size, Image.NEAREST)
    w, h = size
    mp = m.load()
    x0, y0, x1, y1, hits = w, h, 0, 0, 0
    for y in range(h):
        for x in range(w):
            if mp[x, y] > 128:
                hits += 1
                if x < x0: x0 = x
                if y < y0: y0 = y
                if x > x1: x1 = x
                if y > y1: y1 = y
    if hits < 256 or x1 <= x0 + 16 or y1 <= y0 + 16:
        return None
    return (x0, y0, x1 + 1, y1 + 1)


def _feathered_box_mask(crop_size: tuple[int, int], rel_box: tuple[int, int, int, int], feather: int = 22):
    """Build an L mask for rel_box inside crop_size, keeping image-border edges un-feathered to avoid edge fade."""
    from PIL import Image, ImageDraw, ImageFilter
    cw, ch = crop_size
    x0, y0, x1, y1 = rel_box
    pad = max(4, int(feather) * 2)
    ex0 = 0 if x0 <= 4 else x0 + pad
    ey0 = 0 if y0 <= 4 else y0 + pad
    ex1 = cw + 2 * pad if x1 >= cw - 4 else x1 + pad
    ey1 = ch + 2 * pad if y1 >= ch - 4 else y1 + pad
    canvas = Image.new("L", (cw + 2 * pad, ch + 2 * pad), 0)
    radius = max(8, min(ex1 - ex0, ey1 - ey0) // 10)
    ImageDraw.Draw(canvas).rounded_rectangle((ex0, ey0, ex1, ey1), radius=radius, fill=255)
    if feather > 0:
        canvas = canvas.filter(ImageFilter.GaussianBlur(radius=float(feather)))
    return canvas.crop((pad, pad, pad + cw, pad + ch))


def _default_subject_prompt(project, unit, state: str) -> str:
    face_visible = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    cast_cfg = project.config.get("cast") or {}
    stills_cfg = metaprompts.load_stills_config(project)
    front_default = str(stills_cfg.get("default_subject_prompt_front") or metaprompts.DEFAULT_SUBJECT_PROMPT_FRONT).strip()
    back_default = str(stills_cfg.get("default_subject_prompt_back") or metaprompts.DEFAULT_SUBJECT_PROMPT_BACK).strip()
    bits = []
    for who in unit.cast:
        c = cast_cfg.get(who) or {}
        if c.get("trigger"):
            bits.append(str(c["trigger"]).strip())
        tok = (c.get("tokens") or {}).get(costume)
        if tok:
            bits.append(str(tok).strip())
        if face_visible:
            bits.append(front_default)
            if (c.get("costumes") or {}).get(costume):
                bits.append(str(c["costumes"][costume]).strip())
        else:
            bits.append(back_default)
            if c.get("canon_back"):
                bits.append(str(c["canon_back"]).strip())
            if (c.get("costumes_back") or {}).get(costume):
                bits.append(str(c["costumes_back"][costume]).strip())
    return " ".join(b for b in bits if b)


def subject_detail(project, comfy, still_path, unit, state, loras, seed, prefix):
    """Two-stage masked cast repaint: crops around the cast character (leaving mannequins/props outside the mask
    and crop), optionally blurs out the boxy 3D proxy silhouette inside the core mask, and repaints ONLY inside
    the feathered subject mask using Picture 2 = locked cast reference + cast LoRA via DifferentialDiffusion."""
    from PIL import Image, ImageFilter

    spec = _subject_pass_spec(unit, state)
    if spec is None:
        return
    still_path = Path(still_path)
    if not still_path.is_file():
        return
    im = Image.open(still_path).convert("RGB")
    w, h = im.size
    ref = _resolve_subject_ref(project, unit, spec)
    if ref is None or not ref.is_file():
        raise FileNotFoundError(f"{unit.id} still_subject_pass cast ref missing: {ref}")

    matte_path = _resolve_subject_matte(project, unit, state, spec)
    if spec.get("box"):
        bx0, by0, bx1, by1 = _resolve_box_px(spec["box"], (w, h))
    else:
        found = _matte_bbox_px(matte_path, (w, h)) if matte_path.is_file() else None
        if found is None:
            raise ValueError(f"{unit.id} still_subject_pass has no valid box or matte")
        bx0, by0, bx1, by1 = found

    if spec.get("crop"):
        cx0, cy0, cx1, cy1 = _resolve_box_px(spec["crop"], (w, h))
    else:
        bw, bh = bx1 - bx0, by1 - by0
        cx0 = max(0, bx0 - int(bw * 0.28))
        cy0 = max(0, by0 - int(bh * 0.16))
        cx1 = min(w, bx1 + int(bw * 0.28))
        cy1 = min(h, by1 + int(bh * 0.10))

    crop_box = (cx0, cy0, cx1, cy1)
    crop_w, crop_h = cx1 - cx0, cy1 - cy0
    max_side = int(spec.get("size", 1024))
    scale = max_side / float(max(crop_w, crop_h))
    cw = max(256, int(round((crop_w * scale) / 16.0)) * 16)
    ch = max(256, int(round((crop_h * scale) / 16.0)) * 16)

    sx, sy = cw / float(crop_w), ch / float(crop_h)
    rel_box = (
        int(round((bx0 - cx0) * sx)),
        int(round((by0 - cy0) * sy)),
        int(round((bx1 - cx0) * sx)),
        int(round((by1 - cy0) * sy)),
    )
    feather = int(spec.get("feather", 22))
    use_matte = (spec.get("mask_mode") == "matte") or (not spec.get("box") and matte_path.is_file())
    raw_matte_big = None
    if use_matte and matte_path.is_file():
        m_full = Image.open(matte_path).convert("L").resize((w, h), Image.NEAREST)
        m_crop = m_full.crop(crop_box).resize((cw, ch), Image.NEAREST).point(lambda v: 255 if v > 128 else 0)
        if spec.get("box"):
            # Optional box with mask_mode=matte clips the Blender matte (e.g. trimming oversized 3D proxy elbows off a prop)
            clip_m = Image.new("L", (cw, ch), 0)
            from PIL import ImageDraw as _IDraw
            _IDraw.Draw(clip_m).rectangle(rel_box, fill=255)
            from PIL import ImageChops as _IChops
            m_crop = _IChops.multiply(m_crop, clip_m)
        raw_matte_big = m_crop
        dilate_px = int(spec.get("dilate", 15))
        # Pad downward when subject touches bottom edge so blur never fades the bottom border
        pad = max(4, feather * 2 + dilate_px)
        m_pad = Image.new("L", (cw + 2 * pad, ch + 2 * pad), 0)
        m_pad.paste(m_crop, (pad, pad))
        if rel_box[3] >= ch - 8:
            bottom_strip = m_crop.crop((0, ch - 2, cw, ch)).resize((cw, pad), Image.NEAREST)
            m_pad.paste(bottom_strip, (pad, pad + ch))
        if dilate_px >= 3:
            k = dilate_px if (dilate_px % 2 == 1) else (dilate_px + 1)
            m_pad = m_pad.filter(ImageFilter.MaxFilter(k))
        if feather > 0:
            m_pad = m_pad.filter(ImageFilter.GaussianBlur(radius=float(feather)))
        mask_big = m_pad.crop((pad, pad, pad + cw, pad + ch))
    else:
        mask_big = _feathered_box_mask((cw, ch), rel_box, feather=feather)

    crop_orig = im.crop(crop_box)
    crop_big = crop_orig.resize((cw, ch), Image.LANCZOS)

    # When Stage 1 rendered a clean empty room plate (`stage1_plate` / `plate_cycles`), composite the 3D stand-in
    # and held props from `board_preview` onto `crop_big` as Stage 2's spatial guide while keeping `crop_orig`
    # clean underneath `mask_back` so narrower real shoulders never leave a 3D proxy halo.
    composite_board = _stage1_excludes_actor(project, unit, state, spec)
    board_preview = unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    composited_actor = False
    if composite_board and board_preview.is_file() and raw_matte_big is not None:
        face_visible = unit.data.get("face_visible", True) is not False
        src_board = faceless_render(project, board_preview, matte_path) if face_visible else board_preview
        board_crop_big = Image.open(src_board).convert("RGB").resize((w, h), Image.LANCZOS).crop(crop_box).resize((cw, ch), Image.LANCZOS)
        comp_alpha = raw_matte_big.filter(ImageFilter.GaussianBlur(radius=2.0))
        crop_big = Image.composite(board_crop_big, crop_big, comp_alpha)
        composited_actor = True

    blank_mode = spec.get("blank_proxy", False if composited_actor else "blur")
    if blank_mode in (True, "blur"):
        # Destroy sharp 3D proxy sleeve/shoulder/hair edges inside the subject core while keeping room/mannequin sharp
        if raw_matte_big is not None:
            inner_mask = raw_matte_big.filter(ImageFilter.GaussianBlur(radius=max(4.0, feather * 0.5)))
        else:
            inner_mask = _feathered_box_mask(
                (cw, ch),
                (
                    min(rel_box[2] - 16, rel_box[0] + max(12, feather)),
                    min(rel_box[3] - 16, rel_box[1] + max(12, feather)),
                    max(rel_box[0] + 16, rel_box[2] - max(12, feather)),
                    rel_box[3] if rel_box[3] >= ch - 8 else max(rel_box[1] + 16, rel_box[3] - max(12, feather)),
                ),
                feather=max(10, feather // 2),
            )
        blur_r = float(spec.get("blur_radius", 28))
        blurred = crop_big.filter(ImageFilter.GaussianBlur(radius=blur_r))
        crop_in = Image.composite(blurred, crop_big, inner_mask)
    elif blank_mode == "grey":
        g_mask = raw_matte_big.copy() if raw_matte_big is not None else mask_big.copy()
        erode_px = int(spec.get("erode_blank", 0))
        if erode_px >= 3:
            ek = erode_px if (erode_px % 2 == 1) else (erode_px + 1)
            # Keep bottom-edge pixels un-eroded when subject exits bottom of frame
            if rel_box[3] >= ch - 8:
                epad = ek
                gp = Image.new("L", (cw, ch + epad), 0)
                gp.paste(g_mask, (0, 0))
                gp.paste(g_mask.crop((0, ch - 2, cw, ch)).resize((cw, epad), Image.NEAREST), (0, ch))
                g_mask = gp.filter(ImageFilter.MinFilter(ek)).crop((0, 0, cw, ch))
            else:
                g_mask = g_mask.filter(ImageFilter.MinFilter(ek))
        g_mask = g_mask.filter(ImageFilter.GaussianBlur(radius=4.0))
        crop_in = Image.composite(Image.new("RGB", (cw, ch), GREY), crop_big, g_mask)
    else:
        crop_in = crop_big

    tmp_dir = project.root / ".media-cooker" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    presubj = tmp_dir / f"{still_path.stem}_presubj.png"
    im.save(presubj)

    cpath = tmp_dir / f"{still_path.stem}_scrop.png"
    mpath = tmp_dir / f"{still_path.stem}_smask.png"
    alt = tmp_dir / f"{still_path.stem}_sp.png"
    crop_in.save(cpath)
    mask_big.convert("RGB").save(mpath)

    cname = comfy.stage(cpath, f"fk_scrop_{still_path.stem}.png")
    mname = comfy.stage(mpath, f"fk_smask_{still_path.stem}.png")
    rname = comfy.stage(ref, f"fk_sref_{ref.stem}.png")

    lightning = bool(spec.get("lightning", True))
    steps = int(spec.get("steps", 4 if lightning else 20))
    cfg = float(spec.get("cfg", 1.0 if lightning else 2.5))
    denoise = float(spec.get("denoise", 1.0 if (blank_mode or composited_actor) else 0.92))

    stage2_loras = list(loras)
    if spec.get("lora_strength") is not None and stage2_loras:
        ls = float(spec["lora_strength"])
        stage2_loras = [(name, ls) for name, _ in stage2_loras]

    custom_prompt = str(spec.get("prompt") or "").strip()
    if custom_prompt:
        trig_bits = []
        low_custom = custom_prompt.lower()
        costume = unit.data.get("costume", unit.parent.get("costume"))
        for who in unit.cast:
            c = (project.config.get("cast") or {}).get(who) or {}
            t_str = str(c.get("trigger") or "").strip()
            if t_str and t_str.lower() not in low_custom:
                trig_bits.append(t_str)
            tok_str = str((c.get("tokens") or {}).get(costume) or "").strip()
            if tok_str and tok_str.lower() not in low_custom:
                trig_bits.append(tok_str)
        prompt = " ".join(x for x in (*trig_bits, custom_prompt) if x)
    else:
        prompt = _default_subject_prompt(project, unit, state)

    def _run_stage2(s_seed: int, *, use_lightning: bool = lightning, use_steps: int = steps, use_cfg: float = cfg):
        workflow_name = str(spec.get("workflow") or "qwen_masked_inpaint_v1")
        g = recipes.build(
            workflow_name,
            project=project,
            images=[cname, rname],
            mask_image=mname,
            prompt=prompt,
            seed=s_seed,
            prefix=f"{prefix}_subj",
            size=(cw, ch),
            loras=stage2_loras,
            denoise=denoise,
            steps=use_steps,
            cfg=use_cfg,
            lightning=use_lightning,
        )
        comfy.free()
        res = comfy.run(g)
        comfy.fetch(res, alt, node="16")
        return Image.open(alt).convert("RGB")

    def _is_void_image(img) -> bool:
        from PIL import ImageStat
        st = ImageStat.Stat(img)
        return max(st.mean) < 12 or max(st.stddev) < 4

    rep_raw = _run_stage2(int(seed) + 1000)
    if _is_void_image(rep_raw):
        comfy.free(unload=True)
        if not lightning and spec.get("nan_fallback", True) is not False:
            print(
                f"COOKER SUBJECT_PASS VOID {still_path}: Stage 2 returned black/flat (fp8 NaN at cfg={cfg}); "
                "falling back to 4-step Lightning (cfg=1.0) on retry",
                flush=True,
            )
            rep_raw = _run_stage2(int(seed) + 1007, use_lightning=True, use_steps=4, use_cfg=1.0)
        else:
            print(f"COOKER SUBJECT_PASS VOID {still_path}: Stage 2 returned black/flat; retrying once", flush=True)
            rep_raw = _run_stage2(int(seed) + 1007)
        if _is_void_image(rep_raw):
            for tmp_f in (cpath, mpath, alt, presubj):
                tmp_f.unlink(missing_ok=True)
            return False

    rep = rep_raw.resize((crop_w, crop_h), Image.LANCZOS)
    mask_back = mask_big.resize((crop_w, crop_h), Image.LANCZOS)
    out = im.copy()
    out.paste(Image.composite(rep, crop_orig, mask_back), (cx0, cy0))
    out.save(still_path)
    for tmp_f in (cpath, mpath, alt):
        tmp_f.unlink(missing_ok=True)
    print(
        f"COOKER SUBJECT_PASS {still_path} box={rel_box} ref={project.rel(ref)} composite_board={composited_actor}",
        flush=True,
    )
    return True


def _preserve_spec(project, unit, state, render):
    spec = unit.data.get("still_preserve") or {}
    if isinstance(spec, dict) and state in spec:
        spec = spec[state]
    elif not (isinstance(spec, dict) and spec.get("id")):
        return None
    if not isinstance(spec, dict) or not spec.get("id"):
        return None
    id_path = project.root / spec["id"]
    src_rel = spec.get("source")
    src_path = project.root / src_rel if src_rel else Path(render)
    return id_path, src_path, src_rel, spec


def _validate_preserve(project, unit, state, render):
    """Fail fast before ComfyUI runs if still_preserve points to a missing file, empty matte, or _hold/_failed_gate."""
    resolved = _preserve_spec(project, unit, state, render)
    if resolved is None:
        return
    id_path, src_path, src_rel, spec = resolved
    if src_rel:
        parts = set(Path(src_rel).parts)
        bad = parts & _BAD_PRESERVE_DIRS
        if bad:
            raise ValueError(
                f"{unit.id} still_preserve.{state}.source ({src_rel}) cannot point inside {sorted(bad)}; "
                "omit source to use the Blender board preview, or point to a locked plate / C5-approved still"
            )
    if not id_path.is_file():
        raise FileNotFoundError(
            f"{unit.id} still_preserve.{state}.id is missing ({id_path}); run `cooker block {unit.shot} --passes grey,preview,id`"
        )
    if not src_path.is_file():
        raise FileNotFoundError(f"{unit.id} still_preserve.{state}.source is missing ({src_path})")
    from PIL import Image
    color, tol = metaprompts.preserve_color(project, spec, unit)
    target = metaprompts.parse_hex_color(color)
    id_im = Image.open(id_path).convert("RGB")
    ip = id_im.load()
    hits = sum(
        1
        for y in range(id_im.size[1])
        for x in range(id_im.size[0])
        if metaprompts.color_matches(ip[x, y], target, tol=tol)
    )
    if hits < 64:
        raise ValueError(
            f"{unit.id} still_preserve.{state}.id ({id_path.name}) has only {hits} {color} mask pixels (<64)"
        )


def _find_preserve_shift(src, still, bbox: tuple[int, int, int, int], max_shift: int = 28) -> tuple[int, int]:
    """Find small (dx, dy) offset in [-max_shift, max_shift] where Qwen placed the preserved frame.
    Qwen Image Edit applies a ~2-4% outward zoom on 1280x720 inputs, shifting off-center wall frames by 10-20px.
    Uses zero-mean Normalized Cross-Correlation (NCC) on Gaussian-blurred grayscale luma over the frame + shelf
    neighborhood (+24px border), which is invariant to exposure/grain and never fooled by flat wall regions."""
    import math
    from PIL import ImageFilter
    w, h = still.size
    x0, y0, x1, y1 = bbox
    pad = 24
    wx0 = max(max_shift + 1, x0 - pad)
    wy0 = max(max_shift + 1, y0 - pad)
    wx1 = min(w - max_shift - 2, x1 + pad)
    wy1 = min(h - max_shift - 2, y1 + pad)
    if wx1 - wx0 < 24 or wy1 - wy0 < 24:
        return (0, 0)
    gs = src.convert("L").filter(ImageFilter.GaussianBlur(2.0)).load()
    gt = still.convert("L").filter(ImageFilter.GaussianBlur(2.0)).load()

    def _ncc(dx: int, dy: int, step: int) -> float:
        xs, ys = [], []
        for y in range(wy0, wy1, step):
            for x in range(wx0, wx1, step):
                xs.append(gs[x, y])
                ys.append(gt[x + dx, y + dy])
        n = len(xs)
        if n < 16:
            return -1.0
        mx = sum(xs) / n
        my = sum(ys) / n
        num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
        den = math.sqrt(sum((a - mx) ** 2 for a in xs) * sum((b - my) ** 2 for b in ys))
        return num / den if den > 1e-6 else -1.0

    zero_c = _ncc(0, 0, 4)
    best = (zero_c, 0, 0)
    for dy in range(-max_shift, max_shift + 1, 4):
        for dx in range(-max_shift, max_shift + 1, 4):
            sc = _ncc(dx, dy, 4)
            if sc > best[0]:
                best = (sc, dx, dy)
    _, bx, by = best
    zero_f = _ncc(0, 0, 2)
    best_f = (zero_f, 0, 0)
    for dy in range(max(-max_shift, by - 4), min(max_shift, by + 4) + 1):
        for dx in range(max(-max_shift, bx - 4), min(max_shift, bx + 4) + 1):
            sc = _ncc(dx, dy, 2)
            if sc > best_f[0]:
                best_f = (sc, dx, dy)
    # Require strong correlation (>0.75) and clear improvement over (0, 0)
    if best_f[0] > 0.75 and best_f[0] > zero_f + 0.03:
        return (best_f[1], best_f[2])
    return (0, 0)


def preserve_locked_print(project, unit, state, still_path, render):
    """Paste a locked graphic/print region from `source` (defaulting to the board preview) back through a
    color-keyed ID matte (default `#00FF00`, configurable via `color: "#RRGGBB"`).

    shot.yaml:
      still_preserve:
        end: {id: shots/<shot>/blocking/<unit>_end_id.png}   # source defaults to this state's board preview
    """
    from PIL import Image, ImageFilter

    resolved = _preserve_spec(project, unit, state, render)
    if resolved is None or not Path(still_path).is_file():
        return
    _validate_preserve(project, unit, state, render)
    id_path, src_path, _, spec = resolved
    color, tol = metaprompts.preserve_color(project, spec, unit)
    target = metaprompts.parse_hex_color(color)
    still = Image.open(still_path).convert("RGB")
    src = Image.open(src_path).convert("RGB").resize(still.size, Image.LANCZOS)
    id_im = Image.open(id_path).convert("RGB").resize(still.size, Image.NEAREST)
    mask = Image.new("L", still.size, 0)
    mp = mask.load()
    ip = id_im.load()
    hits = 0
    x0, y0, x1, y1 = still.size[0], still.size[1], 0, 0
    for y in range(still.size[1]):
        for x in range(still.size[0]):
            if metaprompts.color_matches(ip[x, y], target, tol=tol):
                mp[x, y] = 255
                hits += 1
                if x < x0: x0 = x
                if x > x1: x1 = x
                if y < y0: y0 = y
                if y > y1: y1 = y
    if hits < 64:
        raise ValueError(f"{unit.id} still_preserve.{state}.id has <64 {color} pixels at {still.size}")
    dx, dy = _find_preserve_shift(src, still, (x0, y0, x1 + 1, y1 + 1))
    if dx or dy:
        src_s = Image.new("RGB", still.size, (0, 0, 0))
        src_s.paste(src, (dx, dy))
        mask_s = Image.new("L", still.size, 0)
        mask_s.paste(mask, (dx, dy))
        src, mask = src_s, mask_s
    # Match per-channel mean exposure/warmth of src to still inside the eroded mask (clamped 0.85..1.18)
    # so the locked print blends seamlessly into Qwen's warm lighting instead of looking like a cold CG paste-up.
    eroded = mask.filter(ImageFilter.MinFilter(5))
    ep = eroded.load()
    sp = src.load()
    tp = still.load()
    sr = sg = sb = tr = tg = tb = cnt = 0
    for y in range(still.size[1]):
        for x in range(still.size[0]):
            if ep[x, y] > 128:
                r1, g1, b1 = sp[x, y]
                r2, g2, b2 = tp[x, y]
                sr += r1; sg += g1; sb += b1
                tr += r2; tg += g2; tb += b2
                cnt += 1
    if cnt >= 64 and sr > 0 and sg > 0 and sb > 0:
        gr = max(0.85, min(1.18, tr / sr))
        gg = max(0.85, min(1.18, tg / sg))
        gb = max(0.85, min(1.18, tb / sb))
        src_matched = src.copy()
        mp2 = src_matched.load()
        for y in range(still.size[1]):
            for x in range(still.size[0]):
                if mask.getpixel((x, y)) > 0:
                    r1, g1, b1 = sp[x, y]
                    mp2[x, y] = (min(255, int(r1 * gr)), min(255, int(g1 * gg)), min(255, int(b1 * gb)))
        src = src_matched
    # Erode 2px + 2px feather so Qwen's natural outer frame shadow/edge blends seamlessly into the wall
    # while keeping the entire locked portrait print + caption intact inside.
    soft_mask = eroded.filter(ImageFilter.GaussianBlur(2.0))
    Image.composite(src, still, soft_mask).save(still_path)


def from_still(project, unit, state):
    """still_from: <unit id>. A close-up is an edit of its wide frame: Picture 1 is that unit's approved C5 still,
    and the close-up is drawn at its own full size. Never a crop of a small frame scaled up."""
    src_id = unit.data.get("still_from")
    if not src_id:
        return None
    from .. import shots
    src = next((u for u in shots.load(project) if u.id == str(src_id)), None)
    if src is None:
        raise ValueError(f"{unit.id}: still_from {src_id} is not a unit")
    s = gates.state(project, "C5", src)
    files = [f for f in (s.record or {}).get("files", {}) if src.owns(f)] if s.status == "approved" else []
    if not files:
        raise gates.GateError(f"{unit.id}: still_from {src_id} needs its C5 still approved first ({s.status})")
    same = [f for f in files if f"_{state}_" in f]
    return project.root / (same or files)[0]


def _still_style(project, unit):
    """Pick project still_style, honouring per-unit override or interior insert style on ECU/insert framings."""
    override = unit.data.get("still_style")
    if override is False:
        return ""
    if isinstance(override, str):
        return override
    insert_style = project.config.get("still_style_insert")
    if insert_style and (
        unit.data.get("still_insert") is True
        or _INSERT_FRAMING_RE.search(str(unit.data.get("framing") or ""))
    ):
        return insert_style
    return project.config.get("still_style", "")


def _authored(project, comfy, unit, state, render, matte):
    """Cast shots, and faceless shots marked still_keep: the card names the pictures."""
    edit_of = unit.data.get("still_from")
    face_visible = unit.data.get("face_visible", True) is not False
    staged_render = faceless_render(project, render, matte) if unit.cast and face_visible \
        and not edit_of else render
    text = (unit.data.get("still") or {}).get(state)
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{unit.id} still.{state} must be a sentence in shot.yaml, not {type(text).__name__}")
    images = [comfy.stage(staged_render, f"fk_{unit.id}_{state}.png")]
    loras, triggers, canon = [], [], []
    face_anchor = None
    costume = unit.data.get("costume", unit.parent.get("costume"))
    for who in unit.cast:
        c = project.config["cast"][who]
        refs = c.get("references", [])
        skip_cast_ref = (unit.data.get("cast_ref") is False)
        if not skip_cast_ref:
            if face_visible:
                if isinstance(refs, dict):          # per costume or cast_ref: the face and that costume on one board
                    ref_key = unit.data.get("cast_ref") or costume
                    refs = refs.get(ref_key) or refs.get(costume) or refs.get("default", [])
                for i, ref in enumerate([refs] if isinstance(refs, str) else refs):
                    if face_anchor is None:
                        face_anchor = project.root / ref
                    images.append(comfy.stage(project.root / ref, f"fk_{who}_{costume}_{i}.png"))
            else:
                # Back-to-camera / face_visible: false — NEVER inject a front portrait or front-face/front-chest canon.
                ref_list = []
                if isinstance(refs, dict):
                    explicit = unit.data.get("cast_ref")
                    chosen = refs.get(explicit) if explicit else refs.get("back")
                    if chosen:
                        ref_list = [chosen] if isinstance(chosen, str) else list(chosen)
                for i, ref in enumerate(ref_list):
                    images.append(comfy.stage(project.root / ref, f"fk_{who}_back_{i}.png"))
        if c.get("lora"):
            strength = unit.data.get("still_lora_strength", c.get("lora_strength", 1.0))
            if isinstance(strength, dict):
                strength = strength.get(state, strength.get("default", c.get("lora_strength", 1.0)))
            loras.append((c["lora"], float(strength)))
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
            stills_cfg = metaprompts.load_stills_config(project)
            back_default = str(stills_cfg.get("default_back_canon") or _DEFAULT_BACK_CANON).strip()
            canon += [
                back_default if skip_cast_ref else (c.get("canon_back") or back_default),
                (c.get("costumes_back") or {}).get(costume, ""),
            ]
        if c.get("silhouette") and identity.size(unit) == "wide":
            canon.append("Always visible: " + ", ".join(c["silhouette"]) + ".")
    # look references after the cast (an approved neighbouring shot, a location plate); the still text names them.
    # still_refs may be a list (every state) or a map {start|end: [...]} for state-only plates.
    refs = unit.data.get("still_refs", [])
    if isinstance(refs, dict):
        refs = refs.get(state) or []
    for i, ref in enumerate(refs):
        images.append(comfy.stage(project.root / ref, f"fk_{unit.id}_ref{i}.png"))
    if len(images) > MAX_IMAGES:
        raise ValueError(
            f"{unit.id}: {len(images)} reference images staged (Picture 1 + cast + still_refs), "
            f"exceeds Qwen's {MAX_IMAGES}-image limit — reduce still_refs or cast references"
        )
    # the LoRA's captions all start with its trigger, so the prompt does too
    picture1 = ("Picture 1 is the approved wider frame of this moment; this shot is a closer view of it, drawn at full "
                "resolution." if edit_of else "Picture 1 is a 3D previsualisation render.")
    style = _still_style(project, unit)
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
    return images, loras, face_anchor, prompt
