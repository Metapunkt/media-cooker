"""still: a photographic start frame from a Blender preview render, with Qwen-Image-Edit-2511 + Lightning (4 steps)
and the character's LoRA. Picture 1 is the render (camera, layout, light); Picture 2 onward are cast references.
Proven on Seam Allowance 2.05, 3.05, 3.06 and the pre-pipeline 3.07 stills.

A faceless mannequin shot has no one in cast. The stand-in cap and dress in Picture 1 are not the costume.
Those stills use the locked outfit plate as Picture 2 and start from noise (denoise 1), which is how 3.06
and the approved mannequin frames were made. The chat does not choose that stack.
"""
from pathlib import Path
import re

from .. import gates, guards, identity

# The cloth plate used by the 3.06 still: pleated indigo gèlè, àdìrẹ bodice and wrapper, face greyed out.
LOCKED_OUTFIT = "lookdev/outfit_hero_faceless.png"
MAX_IMAGES = 3
_BAD_PRESERVE_DIRS = {"_hold", "_failed_gate", "_void"}
_INSERT_FRAMING_RE = re.compile(r"\b(ecu|extreme close-up|insert)\b", re.I)
_DEFAULT_BACK_CANON = (
    "The person in Picture 1 is a 3D stand-in seen from behind: keep their exact pose, position and back-to-camera "
    "orientation, with their face not visible; replace the 3D stand-in's skin, hair and clothes with real photographic "
    "human skin, hair and woven fabric. Do not turn them toward the camera."
)

MODELS = {
    "unet": "qwen_image_edit_2511_fp8mixed.safetensors",
    "lightning": "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
    "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
    "vae": "qwen_image_vae.safetensors",
}


def graph(images, prompt, seed, prefix, size=(1280, 720), loras=(), models=None, denoise=1.0, steps=4,
          cfg=1.0, lightning=True):
    """images: ComfyUI input names, Picture 1 first. loras: [(file, strength), ...] stacked after Lightning.
    denoise < 1 starts from Picture 1 itself instead of noise, which holds the board's framing and scale.
    lightning=False is the hero route: base Qwen, no Lightning. Lightning turns the rounded gèlè into a flat disc."""
    if len(images) > MAX_IMAGES:
        raise ValueError(
            f"TextEncodeQwenImageEditPlus accepts at most {MAX_IMAGES} images (Picture 1 + {MAX_IMAGES - 1} refs), "
            f"got {len(images)}"
        )
    m = {**MODELS, **(models or {})}
    w, h = size
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": m["unet"], "weight_dtype": "default"}},
        "5": {"class_type": "CLIPLoader", "inputs": {"clip_name": m["clip"], "type": "qwen_image", "device": "default"}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]}},
        "13": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["6", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": prefix}},
    }
    model = ["1", 0]
    if lightning:
        g["2"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": m["lightning"], "strength_model": 1}}
        model = ["2", 0]
    for i, (name, strength) in enumerate(loras):
        g[f"7{i}"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": model, "lora_name": name, "strength_model": strength}}
        model = [f"7{i}", 0]
    g["3"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model, "shift": 3.1}}
    g["4"] = {"class_type": "CFGNorm", "inputs": {"model": ["3", 0], "strength": 1}}
    pos = {"clip": ["5", 0], "vae": ["6", 0], "prompt": prompt}
    neg = {"clip": ["5", 0], "vae": ["6", 0], "prompt": ""}
    for i, name in enumerate(images):
        g[f"2{i}"] = {"class_type": "LoadImage", "inputs": {"image": name}}
        pos[f"image{i + 1}"] = neg[f"image{i + 1}"] = [f"2{i}", 0]
    g["9"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": pos}
    g["10"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": neg}
    for n, src in (("11", "9"), ("12", "10")):
        g[n] = {"class_type": "FluxKontextMultiReferenceLatentMethod",
                "inputs": {"conditioning": [src, 0], "reference_latents_method": "index_timestep_zero"}}
    g["14"] = {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["11", 0], "negative": ["12", 0],
                                                    "latent_image": ["13", 0], "seed": seed, "steps": steps, "cfg": cfg,
                                                    "sampler_name": "euler", "scheduler": "simple", "denoise": denoise}}
    if denoise < 1:
        g["17"] = {"class_type": "ImageScale", "inputs": {"image": ["20", 0], "upscale_method": "lanczos",
                                                          "width": w, "height": h, "crop": "center"}}
        g["18"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["17", 0], "vae": ["6", 0]}}
        g["14"]["inputs"]["latent_image"] = ["18", 0]
        del g["13"]
    return g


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


def face_detail(project, comfy, still_path, face_ref, loras, seed, prefix, size=1024, denoise=0.82, max_turn=25.0, render_path=None):
    """Detailer for medium/wide shots where Lola's face is a small fraction of the frame: crop around her face,
    repaint the head at 1024 px with the locked anchor and LoRA, and keep whichever of before/after scores higher."""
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
                # Tiny faces on the board are set dressing (the shelf photograph), not Lola.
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
    prompt = (f"{trig}Picture 1 is a close crop of a film frame; the subject's face is a grey placeholder. "
              "Draw their real photographic face and hair there so they are "
              "exactly the person from Picture 2: the same face shape, eyes, natural brows, nose, lips, skin tone "
              "with real pores and texture, hairline and hair, no makeup. "
              "Keep the head angle, warm evening lighting, colour and focus of Picture 1 exactly; change "
              "nothing else.") if blank else (
              f"{trig}Picture 1 is a close crop of a film frame. Redraw only the subject's face and hair so they are "
              "exactly the person from Picture 2: the same face shape, eyes, natural brows, nose, lips, skin tone "
              "with real pores and texture, hairline and hair, no makeup. "
              "Keep the head angle, expression, warm evening lighting, colour and focus of Picture 1 exactly; change "
              "nothing else.")
    d = 1.0 if blank else denoise
    g = graph([cname, rname], prompt, seed, f"{prefix}_fp", size=(size, size), loras=loras, denoise=d)
    if d >= 1:
        g["17"] = {"class_type": "ImageScale", "inputs": {"image": ["20", 0], "upscale_method": "lanczos",
                                                          "width": size, "height": size, "crop": "center"}}
        g["18"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["17", 0], "vae": ["6", 0]}}
        del g["13"]
    g["33"] = {"class_type": "LoadImageMask", "inputs": {"image": mname, "channel": "red"}}
    g["34"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["18", 0], "mask": ["33", 0]}}
    g["35"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": ["4", 0], "strength": 1.0}}
    g["14"]["inputs"].update({"latent_image": ["34", 0], "model": ["35", 0]})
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


def faceless_mannequin(unit):
    """No one is in the shot, and the head on the mannequin is not a face to replace."""
    return not unit.cast and unit.data.get("face_visible", True) is False


def keep_authored_still(unit):
    """3.09 and 4.01 already name their own pictures. Other faceless shots use the locked outfit."""
    return bool(unit.data.get("still_keep"))


def mannequin_prompt(unit):
    """The 3.06 still, with this shot's own framing and picture. Picture 2 is the locked outfit."""
    framing = " ".join(str(unit.data.get("framing") or "").split())
    return (
        "Picture 1 is the camera, the room, the bronze arch and the matte-white faceless mannequin. Its head is "
        "bare. There is one glowing white ring. Do not add another ring or a halo. " + framing + " "
        "Picture 2 is the exact cloth, a reference only. Do not copy its background, its body, its grey face, or "
        "its jewellery. Copy its cloth onto the mannequin in Picture 1. Picture 3 is the gèlè only: the wrap on the "
        "mannequin is that cloth, with those pleats and that side volume. Do not copy Picture 3's grey oval, "
        "earrings, or necklace. The gèlè is not a flat disc and not a cap of even horizontal gold rings. "
        "The bodice is Picture 2's off-shoulder indigo with pale-blue àdìrẹ flounces. The wrapper is Picture 2's "
        "indigo and pale-blue leaf àdìrẹ, knotted at the left hip, with the dark pleated gold-thread fall. "
        "The mannequin stays the matte-white faceless dress form from Picture 1: no skin, no face, no person, "
        "no earrings, no necklace. Photoreal cloth, no text."
    )


def gele_plate(project, outfit):
    """The gèlè from the locked outfit, cropped so the still copies those pleats rather than a flat disc."""
    from PIL import Image
    dst = project.root / ".media-cooker" / "tmp" / "locked_gele.png"
    dst.parent.mkdir(parents=True, exist_ok=True)
    im = Image.open(outfit).convert("RGB")
    w, h = im.size
    im.crop((int(w * 0.34), 0, int(w * 0.66), int(h * 0.22))).save(dst)
    return dst


def _bare_preview(project, unit, state, render):
    """Picture 1 with the stand-in gèlè hidden. Kept when it is newer than the board preview."""
    from .. import blocking
    bare = render.with_name(f"{unit.id}_{state}_bare.png")
    if bare.is_file() and bare.stat().st_mtime >= render.stat().st_mtime:
        return bare
    blocking.render(project, [unit], passes=("bare",))
    if not bare.is_file():
        raise FileNotFoundError(f"{bare.name} was not rendered")
    return bare


def generate(project, comfy, unit, state, seeds, out_dir):
    """Candidates for one unit state: <out_dir>/<unit>_<state>_s<seed>.png. The prompt is the unit's still text
    after the cast canon; Picture 1 is the unit's lit blocking frame.

    A faceless mannequin shot without still_keep does not use the card's still text, still_refs, or still_denoise.
    Those fields are how the stand-in costume was being kept. Picture 2 is the locked outfit and denoise is 1.
    """
    render = from_still(project, unit, state) or unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    if not render.is_file():
        raise FileNotFoundError(f"{render}: run cooker block {unit.shot} first")
    matte = unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"
    locked = faceless_mannequin(unit) and not keep_authored_still(unit)
    if locked:
        outfit = project.root / LOCKED_OUTFIT
        if not outfit.is_file():
            raise FileNotFoundError(f"{LOCKED_OUTFIT} is missing; the mannequin still has no costume plate")
        if not (str(unit.data.get("framing") or "").strip() or str(unit.data.get("picture") or "").strip()):
            raise ValueError(f"{unit.id} needs a framing or a picture; Cooker builds the still prompt from those")
        bare = _bare_preview(project, unit, state, render)
        gele = gele_plate(project, outfit)
        images = [comfy.stage(bare, f"fk_{unit.id}_{state}.png"),
                  comfy.stage(outfit, "fk_outfit_hero_faceless.png"),
                  comfy.stage(gele, "fk_locked_gele.png")]
        prompt = mannequin_prompt(unit)
        loras, face_anchor = [], None
        print(f"COOKER STILL ROUTE locked {LOCKED_OUTFIT}", flush=True)
    else:
        images, loras, face_anchor, prompt = _authored(project, comfy, unit, state, render, matte)
    _validate_preserve(project, unit, state, render)
    made = []
    for seed in seeds:
        comfy.free()
        if locked:
            denoise, steps, cfg, lightning = 1.0, 20, 3.0, False
        else:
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
        size = tuple(unit.data.get("still_size", project.config.get("working_size", (1280, 720))))
        result = comfy.run(graph(images, prompt, seed, f"cooker/{unit.id}_{state}", size, loras,
                                 denoise=denoise, steps=steps, cfg=cfg, lightning=lightning))
        dst = comfy.fetch(result, out_dir / f"{unit.id}_{state}_s{seed}.png", node="16")
        if guards.void(dst):
            continue
        if face_anchor and unit.data.get("face_visible", True):
            face_detail(project, comfy, dst, face_anchor, loras, seed, f"cooker/{unit.id}_{state}_s{seed}", render_path=render)
        preserve_locked_print(project, unit, state, dst, render)
        made.append(dst)
        print("COOKER STILL", made[-1], flush=True)
    return made, prompt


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
    return id_path, src_path, src_rel


def _validate_preserve(project, unit, state, render):
    """Fail fast before ComfyUI runs if still_preserve points to a missing file, empty matte, or _hold/_failed_gate."""
    resolved = _preserve_spec(project, unit, state, render)
    if resolved is None:
        return
    id_path, src_path, src_rel = resolved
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
    id_im = Image.open(id_path).convert("RGB")
    ip = id_im.load()
    hits = sum(
        1
        for y in range(id_im.size[1])
        for x in range(id_im.size[0])
        if ip[x, y][0] < 40 and ip[x, y][1] > 200 and ip[x, y][2] < 40
    )
    if hits < 64:
        raise ValueError(
            f"{unit.id} still_preserve.{state}.id ({id_path.name}) has only {hits} green (#00FF00) mask pixels (<64)"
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
    """Paste the board's photograph print back through an ID matte (#00FF00). The locked Native-woman plate
    must never be regenerated (IMPLEMENTATION_PLAN); Qwen otherwise rewrites the face and caption.

    shot.yaml:
      still_preserve:
        end: {id: shots/1.06/blocking/1.06_end_id.png}   # source defaults to this state's board preview
    """
    from PIL import Image, ImageFilter

    resolved = _preserve_spec(project, unit, state, render)
    if resolved is None or not Path(still_path).is_file():
        return
    _validate_preserve(project, unit, state, render)
    id_path, src_path, _ = resolved
    still = Image.open(still_path).convert("RGB")
    src = Image.open(src_path).convert("RGB").resize(still.size, Image.LANCZOS)
    id_im = Image.open(id_path).convert("RGB").resize(still.size, Image.NEAREST)
    # layout.py photo id colour is #00FF00
    mask = Image.new("L", still.size, 0)
    mp = mask.load()
    ip = id_im.load()
    hits = 0
    x0, y0, x1, y1 = still.size[0], still.size[1], 0, 0
    for y in range(still.size[1]):
        for x in range(still.size[0]):
            r, g, b = ip[x, y]
            if r < 40 and g > 200 and b < 40:
                mp[x, y] = 255
                hits += 1
                if x < x0: x0 = x
                if x > x1: x1 = x
                if y < y0: y0 = y
                if y > y1: y1 = y
    if hits < 64:
        raise ValueError(f"{unit.id} still_preserve.{state}.id has <64 green pixels at {still.size}")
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
            canon += [c.get("canon", ""), (c.get("costumes") or {}).get(costume, "")]
        else:
            canon += [
                c.get("canon_back") or _DEFAULT_BACK_CANON,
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
    prompt = " ".join(x.strip() for x in (*triggers, picture1, *canon, text,
                                          _still_style(project, unit)) if x and x.strip())
    return images, loras, face_anchor, prompt
