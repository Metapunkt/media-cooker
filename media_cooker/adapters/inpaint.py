"""inpaint: replace one region of a still (a wrong landmark, a stray object) and leave the subject's pixels untouched.

The region is a list of boxes minus the subject's silhouette (RMBG-2.0) and any keep-boxes (window mullions, props).
Qwen-Image-Edit-2511 redraws only the masked latent; the result is composited back over the source, so outside the
mask, and everywhere on the subject, the output is the source pixel for pixel.

What the shoe fixes taught:
- An edit model copies its input image. To change a shape, draw the rough new shape into the source first; the model
  follows a rough drawing only at full strength (denoise 1).
- tight=True pastes back only the pixels the model actually changed inside the mask, so an unchanged region keeps
  its source grain instead of a regenerated copy of it.
- Boxes are pixel coordinates of this file. They are checked against its size before anything is queued.
"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import still


def subject_mask(comfy, staged, dst):
    g = {"1": {"class_type": "LoadImage", "inputs": {"image": staged}},
         "2": {"class_type": "RMBG", "inputs": {"image": ["1", 0], "model": "RMBG-2.0", "sensitivity": 1.0,
                                                 "process_res": 1024, "mask_blur": 0, "mask_offset": 0,
                                                 "invert_output": False, "refine_foreground": False, "background": "Alpha"}},
         "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 2], "filename_prefix": "cooker/subject_mask"}}}
    return comfy.fetch(comfy.run(g), dst, node="3")


def check_boxes(size, boxes):
    w, h = size
    for b in boxes:
        x0, y0, x1, y1 = b
        if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
            raise ValueError(f"box {list(b)} is outside the {w}x{h} image; read the file's size before setting boxes")


def changed(gen, orig, mask, threshold=10):
    """The part of mask where gen differs from orig, grown a little and feathered."""
    diff = ImageChops.difference(gen, orig).convert("L").point(lambda v: 255 if v > threshold else 0)
    diff = diff.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(2))
    return ImageChops.multiply(diff, mask)


def run(comfy, src, boxes, prompt, seeds, out_dir, keep_boxes=(), protect_subject=True, tag="fix",
        references=(), loras=(), tight=False):
    """references: more pictures for the prompt (Picture 2 onward); loras: [(file, strength)], e.g. a character LoRA
    when the region is the character's own head."""
    src, out_dir = Path(src), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    orig = Image.open(src).convert("RGB")
    check_boxes(orig.size, [*boxes, *keep_boxes])
    staged = comfy.stage(src, f"fk_{tag}_src.png")
    region = Image.new("L", orig.size, 0)
    d = ImageDraw.Draw(region)
    for b in boxes:
        d.rectangle(tuple(b), fill=255)
    for b in keep_boxes:
        d.rectangle(tuple(b), fill=0)
    subject = Image.new("L", orig.size, 0)
    if protect_subject:
        sm = subject_mask(comfy, staged, out_dir / f"{tag}_subject.png")
        # one pixel of growth: generation and composite share the same edge, so no source pixels from the old
        # background survive in a ring around the subject
        subject = Image.open(sm).convert("L").resize(orig.size).point(lambda v: 255 if v > 60 else 0).filter(ImageFilter.MaxFilter(3))
    mask = ImageChops.subtract(region, subject)
    mask.save(out_dir / f"{tag}_mask.png")
    comfy.stage(out_dir / f"{tag}_mask.png", f"fk_{tag}_mask.png")
    blend = ImageChops.multiply(mask.filter(ImageFilter.GaussianBlur(3)), ImageChops.invert(subject))
    refs = [comfy.stage(r, f"fk_{tag}_ref{i}.png") for i, r in enumerate(references)]
    made = []
    for seed in seeds:
        g = still.graph([staged, *refs], prompt, seed, f"cooker/{tag}", size=orig.size, loras=loras, denoise=0.99)
        g["14"]["inputs"]["denoise"] = 1.0
        g["30"] = {"class_type": "LoadImageMask", "inputs": {"image": f"fk_{tag}_mask.png", "channel": "red"}}
        g["31"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["18", 0], "mask": ["30", 0]}}
        g["14"]["inputs"]["latent_image"] = ["31", 0]
        comfy.free()
        raw = comfy.fetch(comfy.run(g), out_dir / f"{tag}_raw_s{seed}.png", node="16")
        gen = Image.open(raw).convert("RGB").resize(orig.size, Image.LANCZOS)
        dst = out_dir / f"{tag}_s{seed}.png"
        Image.composite(gen, orig, changed(gen, orig, blend) if tight else blend).save(dst)
        made.append(dst)
        print("COOKER FIX", dst, flush=True)
    return made
