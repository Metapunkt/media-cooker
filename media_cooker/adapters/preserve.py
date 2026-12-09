"""take.preserve: lock small set dressing through mid-roll LTX guides.

LTX i2v only image-guides the start frame and optional end frame. Tiny props (a calabash on a
side table, ~2% of frame) sit outside that lock for most of the take, so the model completes a
partial rim as a teapot/kettle. Prompt negatives cannot beat that prior.

Mirror still_preserve: an ID matte (#00FF00) names the pixels to keep. Cooker builds mid-roll
guide stills and feeds them to LTXVAddGuide.

shot.yaml:
  take:
    preserve:
      - id: shots/1.06/stills/1.06_calabash_id.png   # green matte, same size as the source still
        source: shots/1.06/stills/1.06_start_s2.png  # defaults to take.start
        at: [0.15, 0.3, 0.45]                        # fractions of the take, or absolute frame ints
        strength: 0.85
        mode: plate                                 # plate | start (see build_guide)

mode plate: lerp start→end (or start alone), paste source pixels through the ID matte at the
matte's location — holds prop appearance while the rest of the frame can move.
mode start: use the whole start still as the guide (stronger set lock; can freeze motion).
"""
from pathlib import Path

from PIL import Image, ImageFilter


def frame_index(at, frames):
    """Map a preserve `at` value to a guide frame index in [0, frames-1]."""
    if at == -1:
        return frames - 1
    if isinstance(at, float) or (isinstance(at, str) and "." in str(at)):
        t = float(at)
        if not 0.0 <= t <= 1.0:
            raise ValueError(f"preserve at fraction must be in [0, 1], got {at}")
        return min(frames - 1, max(0, round(t * (frames - 1))))
    idx = int(at)
    if idx < 0:
        idx = frames + idx
    if not 0 <= idx < frames:
        raise ValueError(f"preserve at frame {at} is outside 0..{frames - 1}")
    return idx


def id_mask(id_path, size):
    """#00FF00 ID matte → L mask at `size`. Same convention as still_preserve."""
    id_im = Image.open(id_path).convert("RGB").resize(size, Image.NEAREST)
    mask = Image.new("L", size, 0)
    mp, ip = mask.load(), id_im.load()
    hits = 0
    for y in range(size[1]):
        for x in range(size[0]):
            r, g, b = ip[x, y]
            if r < 40 and g > 200 and b < 40:
                mp[x, y] = 255
                hits += 1
    return mask, hits


def lerp(a, b, t):
    if t <= 0:
        return a.copy()
    if t >= 1 or b is None:
        return a.copy()
    return Image.blend(a, b, t)


def build_guide(start, end, source, mask, t, mode="plate"):
    """One full-frame guide image for fraction t along the take."""
    mode = (mode or "plate").lower()
    if mode == "start":
        return start.copy()
    if mode != "plate":
        raise ValueError(f"preserve mode must be 'plate' or 'start', got {mode!r}")
    base = lerp(start, end, t)
    return Image.composite(source, base, mask.filter(ImageFilter.GaussianBlur(1.0)))


def specs(take):
    """Normalize take.preserve to a list of dicts."""
    raw = take.get("preserve")
    if not raw:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    return [s for s in raw if isinstance(s, dict) and s.get("id") and s.get("at") is not None]


def build(project, unit, take, frames, out_dir):
    """Write mid-roll guide PNGs; return [(path, frame_index, strength), ...] for takes.py to stage."""
    out = []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    start_path = project.root / take["start"]
    end_path = project.root / take["end"] if take.get("end") else None
    start = Image.open(start_path).convert("RGB")
    end = Image.open(end_path).convert("RGB").resize(start.size, Image.LANCZOS) if end_path and end_path.is_file() else None

    for i, spec in enumerate(specs(take)):
        id_path = project.root / spec["id"]
        src_path = project.root / spec["source"] if spec.get("source") else start_path
        if not id_path.is_file():
            raise FileNotFoundError(f"{unit.id}: take.preserve id missing: {spec['id']}")
        if not src_path.is_file():
            raise FileNotFoundError(f"{unit.id}: take.preserve source missing: {spec.get('source', take['start'])}")
        source = Image.open(src_path).convert("RGB").resize(start.size, Image.LANCZOS)
        mask, hits = id_mask(id_path, start.size)
        if hits < 64:
            raise ValueError(f"{unit.id}: take.preserve id {spec['id']} has no #00FF00 region ({hits} px)")
        strength = float(spec.get("strength", 0.85))
        mode = spec.get("mode", "plate")
        ats = spec["at"] if isinstance(spec["at"], (list, tuple)) else [spec["at"]]
        for j, at in enumerate(ats):
            idx = frame_index(at, frames)
            t = idx / (frames - 1) if frames > 1 else 0.0
            guide = build_guide(start, end, source, mask, t, mode=mode)
            path = out_dir / f"{unit.id}_preserve_{i}_{j}_f{idx}.png"
            guide.save(path)
            out.append((path, idx, strength))
    return out
