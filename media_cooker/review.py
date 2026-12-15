"""Independent objective checks for a shot. Never records approved/rejected.

The director toggles the reviewer with `cooker reviewer on|off` (default off). When on, after stills/takes
Cooker runs a present-gate review: taste memory from the card + decisions.log, hard heuristics (and optional
Ollama vision), then sets may_present. Agents must not show the sheet when may_present is false.
Taste stays with the director; may_approve is always false.
"""
from __future__ import annotations

import base64
import io
import json
import math
import urllib.error
import urllib.request
from pathlib import Path

from . import decisions, faces, gates, shots
from .handoff import edit_path, polish_dir
from .runtime import Runtime

STRUCTURAL = {
    "no black or flat voided output in stills/takes",
    "fix source stills before patching video frames",
    "C7 take exists only after C5/C6 when those gates apply",
}

# Mean / tile-median absolute RGB difference vs board: below this ≈ still is still the board.
BOARD_LIKE_MAD = 12.0
# Low-frequency luminance correlation vs board (on non-flat boards): below this on sub-1.0 denoise ≈ layout rewrite/drift.
LAYOUT_CORR_MIN = 0.50
# still_preserve: still vs source inside the ID matte; above this ⇒ paste did not stick.
PRESERVE_MATCH_MAD = 12.0
# still_preserve source vs locked plate fitted into the matte; above ⇒ wrong explicit source asset.
PLATE_SOURCE_MAD = 45.0
# still_preserve ID matte vs Blender's rendered <unit>_<state>_id.png; below ⇒ hand-drawn/misplaced mask.
PRESERVE_ID_MIN_IOU = 0.70
# still_preserve perimeter step-edge jump vs board; exceeding BOTH ⇒ visible floating/paste-box seam.
PRESERVE_SEAM_EXCESS = 15.0
PRESERVE_SEAM_RATIO = 1.8
_BAD_PRESERVE_DIRS = {"_hold", "_failed_gate", "_void"}
# Present-gate only the latest ≤N seeds (stop-rule batch); older candidates stay on disk but
# must not rescue may_present after a failed re-run.
LATEST_BATCH = 4
DEFAULT_PLATE_CANON = None


def objectives_for(unit) -> list[str]:
    """Stated objectives: shot.yaml objectives list, plus durable rules from the card and project lessons."""
    raw = unit.data.get("objectives") or unit.data.get("objective") or []
    if isinstance(raw, str):
        objs = [raw]
    else:
        objs = [str(x) for x in raw]
    objs.append("no black or flat voided output in stills/takes")
    objs.append("fix source stills before patching video frames")
    if unit.data.get("take", {}).get("prompt") or unit.data.get("take", {}).get("start"):
        objs.append("C7 take exists only after C5/C6 when those gates apply")
    framing = (unit.data.get("framing") or "") + " " + (unit.data.get("take", {}).get("prompt") or "")
    if "skin" in framing.lower() or any("skin" in o.lower() for o in objs):
        objs.append("no unintended skin where canon forbids it (director confirms)")
    return objs


def taste_memory(project, shot: str) -> list[dict]:
    """Incremental taste: card text + director notes/rejects/approvals for this shot (and project-wide notes)."""
    units = [u for u in shots.load(project) if shot in (u.id, u.shot)]
    out: list[dict] = []
    for u in units:
        for key in ("beat", "framing", "picture"):
            text = " ".join(str(u.data.get(key) or "").split())
            if text:
                out.append({"source": "card", "unit": u.id, "field": key, "text": text[:500]})
        still = u.data.get("still") or {}
        if isinstance(still, dict):
            for st, text in still.items():
                t = " ".join(str(text).split())
                if t:
                    out.append({"source": "card", "unit": u.id, "field": f"still.{st}", "text": t[:500]})
        take = u.data.get("take") or {}
        for key in ("prompt", "negative"):
            t = " ".join(str(take.get(key) or "").split())
            if t:
                out.append({"source": "card", "unit": u.id, "field": f"take.{key}", "text": t[:400]})
        refs = u.data.get("still_refs") or []
        if isinstance(refs, dict):
            refs = [r for v in refs.values() for r in (v if isinstance(v, list) else [v])]
        for r in refs:
            out.append({"source": "card", "unit": u.id, "field": "still_refs", "text": str(r)})
        if u.data.get("face_visible") is False:
            out.append({"source": "card", "unit": u.id, "field": "face_visible",
                        "text": "face_visible false: subject must not face the lens; no readable face"})
    scope_shot = f"shot:{shot}"
    for r in decisions.read(project):
        sc = r.get("scope") or ""
        if sc != scope_shot and sc != "project" and not sc.startswith(f"shot:{shot}"):
            # same scene prefix e.g. shot:2.01 notes only; allow scene:N loosely via shot id
            if not (sc.startswith("shot:") and sc.split(":", 1)[1].split(".")[0] == str(shot).split(".")[0]):
                continue
        if r.get("verdict") not in ("note", "rejected", "approved"):
            continue
        note = " ".join(str(r.get("note") or "").split())
        if not note:
            continue
        out.append({
            "source": "decisions",
            "verdict": r.get("verdict"),
            "checkpoint": r.get("checkpoint"),
            "scope": sc,
            "text": note[:500],
        })
    return out[-48:]


def _check_void(p, unit, *, only_files: list | None = None) -> list[dict]:
    from . import guards
    findings = []
    # When reviewing a specific freshly generated batch (only_files is not None), only block on voids
    # produced by THIS run (guards.voided) so stale _void/ files from earlier runs do not permanently
    # poison later clean batches. Standalone review (only_files is None) checks all files in _void/.
    run_voids = {Path(v).resolve() for v in guards.voided} if only_files is not None else None
    for sub in ("stills", "takes"):
        void = unit.folder / sub / "_void"
        if void.is_dir():
            files = sorted(f for f in void.iterdir() if f.is_file())
            if not files:
                continue
            if run_voids is not None:
                fresh = [f for f in files if f.resolve() in run_voids]
                if fresh:
                    findings.append({
                        "id": f"void_{sub}",
                        "status": "fail",
                        "objective": "no black or flat voided output in stills/takes",
                        "evidence": [p.rel(f) for f in fresh[:8]],
                        "note": "voided results in this run; restart Comfy if needed, then one seed unchanged",
                        "blocks_present": True,
                    })
                else:
                    findings.append({
                        "id": f"void_{sub}_prior",
                        "status": "unsure",
                        "objective": "no black or flat voided output in stills/takes",
                        "evidence": [p.rel(f) for f in files[:8]],
                        "note": "prior run left voided files in _void/ (none in this batch)",
                        "blocks_present": False,
                    })
            else:
                findings.append({
                    "id": f"void_{sub}",
                    "status": "fail",
                    "objective": "no black or flat voided output in stills/takes",
                    "evidence": [p.rel(f) for f in files[:8]],
                    "note": "voided results present; restart Comfy if needed, then one seed unchanged",
                    "blocks_present": True,
                })
    return findings


def _check_files(p, unit, records) -> list[dict]:
    findings = []
    for c, folder, pattern in (
        ("C5", "stills", f"{unit.id}_*_s*.png"),
        ("C7", "takes", f"{unit.id}_*.mp4"),
    ):
        st = gates.state(p, c, unit, records=records)
        if st.status == "approved" and st.record:
            for rel in st.record.get("files", {}):
                if unit.owns(rel) and not (p.root / rel).is_file():
                    findings.append({
                        "id": f"missing_{c}",
                        "status": "fail",
                        "objective": f"approved {c} file must exist on disk",
                        "evidence": [rel],
                        "note": "approval points at a missing file",
                        "blocks_present": True,
                    })
        folder_path = unit.folder / folder
        cands = list(folder_path.glob(pattern)) if folder_path.is_dir() else []
        if st.status == "pending" and cands:
            findings.append({
                "id": f"pending_{c}",
                "status": "unsure",
                "objective": f"director must pick at {c}",
                "evidence": [p.rel(f) for f in cands[:4]],
                "note": "candidates exist; reviewer cannot approve — present only if may_present",
                "blocks_present": False,
            })
    edit = edit_path(unit)
    st7 = gates.state(p, "C7", unit, records=records)
    if st7.status == "approved" and not edit.is_file():
        findings.append({
            "id": "edit_missing",
            "status": "fail",
            "objective": "conformed edit/<unit>.mp4 after C7 for the cut",
            "evidence": [p.rel(edit)],
            "note": "run cooker conform <shot>",
            "blocks_present": False,
        })
    pol = polish_dir(unit)
    takes = unit.folder / "takes"
    if takes.is_dir():
        ups = [f for f in takes.glob(f"{unit.id}_*up*.mp4")]
        if ups and not pol.is_dir():
            findings.append({
                "id": "polish_in_takes",
                "status": "unsure",
                "objective": "keep polish derivatives under polish/, not mixed into takes/",
                "evidence": [p.rel(f) for f in ups[:4]],
                "note": "BMT lesson: separate upscale folder; cut should use edit/ or polish via conform",
                "blocks_present": False,
            })
    return findings


def _check_stated(p, unit, objs: list[str]) -> list[dict]:
    out = []
    for i, o in enumerate(objs):
        if o in STRUCTURAL:
            continue
        out.append({
            "id": f"stated_{i}",
            "status": "unsure",
            "objective": o,
            "evidence": [],
            "note": "stated objective: director eye/ear decides",
            "blocks_present": False,
        })
    return out


def _check_locked_refs(p, unit) -> list[dict]:
    findings = []
    refs = unit.data.get("still_refs") or []
    if isinstance(refs, dict):
        refs = [r for v in refs.values() for r in (v if isinstance(v, list) else [v])]
    for i, ref in enumerate(refs):
        path = p.root / ref
        if not path.is_file():
            findings.append({
                "id": f"still_ref_{i}",
                "status": "fail",
                "objective": "still_refs files must exist on disk",
                "evidence": [str(ref)],
                "note": "missing locked reference; fix the card before presenting",
                "blocks_present": True,
            })
    spec = unit.data.get("still_preserve") or {}
    if isinstance(spec, dict) and spec.get("id"):
        blocks = {"_": spec}
    elif isinstance(spec, dict):
        blocks = {k: v for k, v in spec.items() if isinstance(v, dict)}
    else:
        blocks = {}
    for state, block in blocks.items():
        for key in ("id", "source"):
            rel = block.get(key)
            if rel and not (p.root / rel).is_file():
                findings.append({
                    "id": f"still_preserve_{state}_{key}",
                    "status": "fail",
                    "objective": "still_preserve paths must exist",
                    "evidence": [str(rel)],
                    "note": f"missing still_preserve.{state}.{key}",
                    "blocks_present": True,
                })
    return findings


def _rgb_thumb(path: Path, size=(64, 36)):
    from PIL import Image
    return Image.open(path).convert("RGB").resize(size, Image.BILINEAR)


def _mad(a, b) -> float:
    """Mean absolute difference across RGB channels (0–255). Near 0 ⇒ same pixels as the board."""
    pa, pb = a.load(), b.load()
    w, h = a.size
    total = 0
    for y in range(h):
        for x in range(w):
            ca, cb = pa[x, y], pb[x, y]
            total += abs(ca[0] - cb[0]) + abs(ca[1] - cb[1]) + abs(ca[2] - cb[2])
    return total / (w * h * 3)


def _tile_median_mad(a, b, grid=(4, 4), size=(128, 72)) -> float:
    """Median RGB MAD across a 4x4 tile grid so one localized paste/artifact cannot mask an unphotorealized 3D room."""
    from PIL import Image
    ra = a.convert("RGB").resize(size, Image.BILINEAR)
    rb = b.convert("RGB").resize(size, Image.BILINEAR)
    pa, pb = ra.load(), rb.load()
    w, h = size
    tw, th = max(1, w // grid[0]), max(1, h // grid[1])
    vals = []
    for gy in range(grid[1]):
        for gx in range(grid[0]):
            s = 0
            for y in range(gy * th, (gy + 1) * th):
                for x in range(gx * tw, (gx + 1) * tw):
                    ca, cb = pa[x, y], pb[x, y]
                    s += abs(ca[0] - cb[0]) + abs(ca[1] - cb[1]) + abs(ca[2] - cb[2])
            vals.append(s / (tw * th * 3))
    vals.sort()
    return vals[len(vals) // 2]


def _luma_corr(a, b, size=(32, 18)) -> tuple[float | None, float]:
    """Low-frequency normalized luminance correlation vs board, plus board luminance std.
    Returns (None, std) when the board itself is flat/uniform (std <= 12)."""
    from PIL import Image
    ga = a.convert("L").resize(size, Image.BILINEAR)
    gb = b.convert("L").resize(size, Image.BILINEAR)
    pa, pb = ga.load(), gb.load()
    w, h = size
    va = [pa[x, y] for y in range(h) for x in range(w)]
    vb = [pb[x, y] for y in range(h) for x in range(w)]
    n = len(va)
    ma, mb = sum(va) / n, sum(vb) / n
    da2 = sum((x - ma) ** 2 for x in va)
    std_a = math.sqrt(da2 / n)
    if std_a <= 12.0:
        return None, std_a
    db2 = sum((y - mb) ** 2 for y in vb)
    if db2 <= 1e-6:
        return 0.0, std_a
    num = sum((x - ma) * (y - mb) for x, y in zip(va, vb))
    return num / math.sqrt(da2 * db2), std_a


def _mask_iou(pts_a: set[tuple[int, int]], pts_b: set[tuple[int, int]]) -> float:
    if not pts_a or not pts_b:
        return 0.0
    union = len(pts_a | pts_b)
    return len(pts_a & pts_b) / union if union else 0.0


def _preserve_seam(still_im, board_im, id_im, ox: int = 0, oy: int = 0) -> dict | None:
    """Measure step-edge discontinuity across the #00FF00 preserve perimeter in candidate vs board.
    A misplaced/floating paste cuts over smooth wall (low board jump, high candidate jump -> high excess & ratio)."""
    from PIL import Image
    still = still_im.convert("RGB")
    board = board_im.convert("RGB").resize(still.size, Image.LANCZOS)
    idi = id_im.convert("RGB").resize(still.size, Image.NEAREST)
    w, h = still.size
    pts = set(_green_mask_points(idi))
    if len(pts) < 64:
        return None
    ps, pb = still.load(), board.load()
    sj, bj = [], []
    for x, y in pts:
        sx, sy = x + ox, y + oy
        if not (0 <= sx < w and 0 <= sy < h):
            continue
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3)):
            nx, ny = x + dx, y + dy
            snx, sny = sx + dx, sy + dy
            if (
                0 <= nx < w and 0 <= ny < h
                and 0 <= snx < w and 0 <= sny < h
                and (nx, ny) not in pts and (x + dx // 3, y + dy // 3) not in pts
            ):
                cs, cso = ps[sx, sy], ps[snx, sny]
                cb, cbo = pb[x, y], pb[nx, ny]
                sj.append((abs(cs[0] - cso[0]) + abs(cs[1] - cso[1]) + abs(cs[2] - cso[2])) / 3.0)
                bj.append((abs(cb[0] - cbo[0]) + abs(cb[1] - cbo[1]) + abs(cb[2] - cbo[2])) / 3.0)
    if len(sj) < 16:
        return None
    ms = sum(sj) / len(sj)
    mb = sum(bj) / len(bj)
    excess = sum(max(0.0, s - b) for s, b in zip(sj, bj)) / len(sj)
    ratio = ms / max(mb, 6.0)
    return {"still": round(ms, 1), "board": round(mb, 1), "excess": round(excess, 1), "ratio": round(ratio, 2)}


def _taste_themes(memory: list[dict]) -> set[str]:
    texts = " ".join(
        m.get("text", "") for m in memory
        if m.get("verdict") in ("note", "rejected") or m.get("source") == "card"
    ).lower()
    themes = set()
    if "concentric" in texts or "outfitter" in texts or "twin-rail" in texts or "twin rail" in texts:
        themes.add("outfitter")
    if "iya" in texts or "abeokuta" in texts or "native woman" in texts:
        themes.add("plate")
    if "plate" in texts and ("frame" in texts or "iya" in texts or "abeokuta" in texts or "photograph" in texts):
        themes.add("plate")
    if ("back" in texts and "camera" in texts) or "face_visible false" in texts:
        themes.add("back")
    if "3d" in texts or "blender" in texts or ("board" in texts and ("photo" in texts or "3d" in texts)):
        themes.add("photoreal")
    return themes


def _preserve_blocks(unit) -> dict[str, dict]:
    spec = unit.data.get("still_preserve") or {}
    if isinstance(spec, dict) and spec.get("id"):
        return {"start": spec}
    if isinstance(spec, dict):
        return {k: v for k, v in spec.items() if isinstance(v, dict) and v.get("id")}
    return {}


def _green_mask_points(id_im) -> list[tuple[int, int]]:
    pix = id_im.load()
    w, h = id_im.size
    pts = []
    for y in range(h):
        for x in range(w):
            r, g, b = pix[x, y]
            if r < 40 and g > 200 and b < 40:
                pts.append((x, y))
    return pts


def _masked_mad(a, b, pts: list[tuple[int, int]], ox: int = 0, oy: int = 0) -> float:
    """Mean RGB error of `a` (still) vs `b` (plate) inside the mask, after the same 0.85–1.18 exposure grade
    preserve_locked_print applies. A warmer print of the locked plate is a match; a different photograph is not."""
    if len(pts) < 64:
        return 999.0
    pa, pb = a.load(), b.load()
    w, h = a.size
    pairs = []
    sr = sg = sb = tr = tg = tb = 0
    for x, y in pts:
        ax, ay = x + ox, y + oy
        if 0 <= ax < w and 0 <= ay < h:
            ca, cb = pa[ax, ay], pb[x, y]
            pairs.append((ca, cb))
            tr += ca[0]; tg += ca[1]; tb += ca[2]
            sr += cb[0]; sg += cb[1]; sb += cb[2]
    if len(pairs) < 64:
        return 999.0

    def _gain(total_still, total_src):
        if total_src <= 0:
            return 1.0
        return max(0.85, min(1.18, total_still / total_src))

    gr, gg, gb = _gain(tr, sr), _gain(tg, sg), _gain(tb, sb)
    total = 0
    for ca, cb in pairs:
        total += (
            abs(ca[0] - min(255, int(cb[0] * gr)))
            + abs(ca[1] - min(255, int(cb[1] * gg)))
            + abs(ca[2] - min(255, int(cb[2] * gb)))
        )
    return total / (len(pairs) * 3)


def _best_preserve_shift(still_im, src_im, pts: list[tuple[int, int]], max_shift: int = 28) -> tuple[int, int, float]:
    """Find registered (ox, oy) in [-max_shift, max_shift] where preserve_locked_print composited src onto still."""
    zero = _masked_mad(still_im, src_im, pts, 0, 0)
    if zero <= 4.0:
        return (0, 0, zero)
    sub = pts[::8] if len(pts) > 512 else pts
    best = (_masked_mad(still_im, src_im, sub, 0, 0), 0, 0)
    for dy in range(-max_shift, max_shift + 1, 4):
        for dx in range(-max_shift, max_shift + 1, 4):
            sc = _masked_mad(still_im, src_im, sub, dx, dy)
            if sc < best[0]:
                best = (sc, dx, dy)
    _, bx, by = best
    best_f = (best[0], bx, by)
    for dy in range(max(-max_shift, by - 3), min(max_shift, by + 3) + 1):
        for dx in range(max(-max_shift, bx - 3), min(max_shift, bx + 3) + 1):
            sc = _masked_mad(still_im, src_im, sub, dx, dy)
            if sc < best_f[0]:
                best_f = (sc, dx, dy)
    ox, oy = best_f[1], best_f[2]
    full = _masked_mad(still_im, src_im, pts, ox, oy)
    if full < zero:
        return (ox, oy, full)
    return (0, 0, zero)


def _fit_plate_into_mask(plate, size, pts: list[tuple[int, int]]):
    """Contain-fit locked plate into the ID-matte bbox on a canvas the size of the still."""
    from PIL import Image, ImageOps
    xs = [x for x, _ in pts]
    ys = [y for _, y in pts]
    x0, x1, y0, y1 = min(xs), max(xs) + 1, min(ys), max(ys) + 1
    bw, bh = x1 - x0, y1 - y0
    fitted = ImageOps.contain(plate.convert("RGB"), (bw, bh), Image.LANCZOS)
    canvas = Image.new("RGB", size, (0, 0, 0))
    ox = x0 + (bw - fitted.size[0]) // 2
    oy = y0 + (bh - fitted.size[1]) // 2
    canvas.paste(fitted, (ox, oy))
    return canvas


def _still_candidates(unit, *, latest_only: bool = True) -> list[Path]:
    out_dir = unit.folder / "stills"
    if not out_dir.is_dir():
        return []
    all_c = sorted(
        (p for p in out_dir.glob(f"{unit.id}_*_s*.png") if p.stem.rsplit("_s", 1)[-1].isdigit()),
        key=lambda p: int(p.stem.rsplit("_s", 1)[-1]),
    )
    if latest_only and len(all_c) > LATEST_BATCH:
        return all_c[-LATEST_BATCH:]
    return all_c


def _take_candidates(unit) -> list[Path]:
    out_dir = unit.folder / "takes"
    if not out_dir.is_dir():
        return []
    prefix = f"{unit.id}_{unit.data.get('take', {}).get('name', 's')}"
    return sorted(
        (p for p in out_dir.glob(f"{prefix}*.mp4") if p.stem[len(prefix):].isdigit()),
        key=lambda p: int(p.stem[len(prefix):]),
    )


def _check_preserve_source(p, unit, themes: set[str]) -> list[dict]:
    """Fail present when still_preserve uses a misplaced/hand-drawn ID mask, a _hold source, or wrong plate."""
    from PIL import Image
    findings = []
    blocks = _preserve_blocks(unit)
    need_plate = "plate" in themes or bool(blocks)
    if not blocks:
        if "plate" in themes:
            findings.append({
                "id": "taste_plate_needs_preserve",
                "status": "fail",
                "objective": "locked plate must use still_preserve",
                "evidence": [],
                "note": (
                    "render Blender id pass (cooker block <shot> --passes grey,preview,id) and add "
                    "still_preserve.<state>.id pointing to blocking/<unit>_<state>_id.png (omit source to use board preview)"
                ),
                "blocks_present": True,
                "fix_hint": (
                    f"run cooker block {unit.shot} --passes grey,preview,id; bind still_preserve.start.id to "
                    f"shots/{unit.shot}/blocking/{unit.id}_start_id.png (omit source); re-run cooker stills ≤4 seeds"
                ),
            })
        return findings
    for state, block in blocks.items():
        id_rel, src_rel = block.get("id"), block.get("source")
        if not id_rel:
            continue
        id_path = p.root / id_rel
        # 1. Reject _hold / _failed_gate / _void sources
        if src_rel and (set(Path(src_rel).parts) & _BAD_PRESERVE_DIRS):
            findings.append({
                "id": f"preserve_source_bad_dir_{state}",
                "status": "fail",
                "objective": "still_preserve source must not come from _hold/_failed_gate/_void",
                "evidence": [str(src_rel)],
                "note": (
                    f"still_preserve.{state}.source ({src_rel}) points inside a rejected/hold folder; "
                    "omit source to use the Blender board preview, or use a locked plate / C5-approved still"
                ),
                "blocks_present": True,
                "fix_hint": (
                    f"remove still_preserve.{state}.source (use board preview default) and bind id to "
                    f"shots/{unit.shot}/blocking/{unit.id}_{state}_id.png; re-run cooker stills ≤4 seeds"
                ),
            })
        # 2. Validate still_preserve.id against Blender's rendered <unit>_<state>_id.png when present
        blender_id = unit.folder / "blocking" / f"{unit.id}_{state}_id.png"
        if id_path.is_file() and blender_id.is_file() and id_path.resolve() != blender_id.resolve():
            try:
                id_im = Image.open(id_path).convert("RGB")
                ref_im = Image.open(blender_id).convert("RGB").resize(id_im.size, Image.NEAREST)
                iou = _mask_iou(set(_green_mask_points(id_im)), set(_green_mask_points(ref_im)))
                if iou < PRESERVE_ID_MIN_IOU:
                    findings.append({
                        "id": f"preserve_id_mismatch_{state}",
                        "status": "fail",
                        "objective": "still_preserve ID matte must match Blender's rendered id pass",
                        "evidence": [str(id_rel), p.rel(blender_id)],
                        "note": (
                            f"still_preserve.{state}.id diverges from Blender id pass (IoU={iou:.2f}<{PRESERVE_ID_MIN_IOU}); "
                            "hand-drawn/misplaced mask causes floating double-frame artifacts"
                        ),
                        "blocks_present": True,
                        "fix_hint": (
                            f"set still_preserve.{state}.id to {p.rel(blender_id)} (and omit source to use board preview); "
                            "re-run cooker stills ≤4 seeds"
                        ),
                    })
            except OSError:
                pass
        # 3. Validate explicit source matches locked canon plate
        if not src_rel:
            continue
        src_path = p.root / src_rel
        if not id_path.is_file() or not src_path.is_file():
            continue
        canon_rel = block.get("canon") or p.config.get("default_plate_canon") or DEFAULT_PLATE_CANON
        canon_path = (p.root / canon_rel) if canon_rel else None
        if not (need_plate and canon_path and canon_path.is_file()):
            continue
        try:
            id_im = Image.open(id_path).convert("RGB")
            src = Image.open(src_path).convert("RGB").resize(id_im.size, Image.LANCZOS)
            plate = Image.open(canon_path).convert("RGB")
            pts = _green_mask_points(id_im)
            if len(pts) < 64:
                continue
            fitted = _fit_plate_into_mask(plate, id_im.size, pts)
            mad = _masked_mad(src, fitted, pts)
            if mad > PLATE_SOURCE_MAD:
                findings.append({
                    "id": f"preserve_source_not_canon_{state}",
                    "status": "fail",
                    "objective": "still_preserve source must be the locked plate in frame",
                    "evidence": [str(src_rel), str(canon_rel)],
                    "note": (
                        f"preserve source drifts from locked plate (mad={mad:.1f}>{PLATE_SOURCE_MAD}); "
                        "omit source to use Blender board preview (or use locked plate) and re-run cooker stills — "
                        "never PIL-patch generated candidates to force a present"
                    ),
                    "blocks_present": True,
                    "fix_hint": (
                        f"use Blender id pass ({p.rel(blender_id)}) and omit still_preserve.{state}.source "
                        "(board preview already carries the locked plate); then cooker stills ≤4 seeds"
                    ),
                })
        except OSError:
            continue
    return findings


def _check_taste_card(unit, themes: set[str]) -> list[dict]:
    findings = []
    if "back" in themes and unit.data.get("face_visible", True) is not False:
        findings.append({
            "id": "taste_back_needs_face_visible_false",
            "status": "fail",
            "objective": "back-to-camera taste requires face_visible: false",
            "evidence": [],
            "note": "set face_visible false on the card before presenting",
            "blocks_present": True,
            "fix_hint": "set face_visible: false; strengthen still.start back-to-camera; re-run ≤4 seeds",
        })
    if "outfitter" in themes and not unit.data.get("still_refs"):
        still_txt = " ".join(str(v) for v in (unit.data.get("still") or {}).values()).lower()
        has_canon_rules = ("bronze arch" in still_txt or "two slim rails" in still_txt) and (
            "concentric" in still_txt or "one thin" in still_txt or "one white ring" in still_txt
            or "one glowing white ring" in still_txt or "one ring" in still_txt or "single" in still_txt
        )
        findings.append({
            "id": "taste_outfitter_needs_refs",
            "status": "unsure" if has_canon_rules else "fail",
            "objective": "Outfitter/Arch taste: verify canon single bronze arch + one ring (no concentric rings)",
            "evidence": [],
            "note": (
                "still_refs omitted intentionally; relying on C4 board + explicit canon Arch rules in still.start"
                if has_canon_rules
                else "point still_refs at an approved Arch still or specify canon Arch rules in still.start before presenting"
            ),
            "blocks_present": not has_canon_rules,
            "fix_hint": "set still_refs to approved Arch still or specify canon bronze arch + forbid concentric rings in still.start; re-run ≤4 seeds",
        })
    return findings


def _candidate_state(unit, path: Path) -> str:
    stem = path.stem
    prefix = f"{unit.id}_"
    if stem.startswith(prefix):
        rest = stem[len(prefix):]
        state, _, seed = rest.rpartition("_s")
        if state and seed.isdigit():
            return state
    return "start"


def _unit_denoise(p, unit, state: str) -> float:
    denoise = unit.data.get("still_denoise", p.config.get("still_denoise", 1.0))
    if isinstance(denoise, dict):
        denoise = denoise.get(state, denoise.get("default", 1.0))
    try:
        return float(denoise)
    except (TypeError, ValueError):
        return 1.0


def _check_candidates_present(p, unit, themes: set[str] | None = None, only_files: list | None = None) -> tuple[list[dict], list[dict]]:
    """Hard heuristics on stills before showing the director. Returns (findings, per_candidate).

    only_files, when given, is this run's stills. Do not backfill with older seeds when some of the run voided.
    """
    from PIL import Image
    themes = themes or set()
    findings: list[dict] = []
    per: list[dict] = []
    if only_files is not None:
        cands = [Path(f) for f in only_files if Path(f).is_file() and unit.owns(str(p.rel(Path(f))))]
    else:
        cands = _still_candidates(unit, latest_only=True)
    if not cands:
        return findings, per
    first_state = _candidate_state(unit, cands[0])
    board = unit.folder / "blocking" / f"{unit.id}_{first_state}_preview.png"
    if not board.is_file():
        board = unit.folder / "blocking" / f"{unit.id}_start_preview.png"
    if not board.is_file():
        findings.append({
            "id": "board_missing",
            "status": "fail",
            "objective": "board preview required to judge still framing",
            "evidence": [p.rel(board)],
            "note": "run cooker block before stills",
            "blocks_present": True,
        })
        return findings, per

    board_im = Image.open(board).convert("RGB")
    board_t = _rgb_thumb(board)
    face_ok = unit.data.get("face_visible", True)
    face_scores = {}
    if not face_ok and cands:
        try:
            face_scores = faces.check(p, cands)
        except Exception:
            face_scores = {}

    # Preload preserve mattes (source defaults to that state's Blender board preview when omitted)
    preserve_map = {}
    for st, block in _preserve_blocks(unit).items():
        id_path = p.root / block["id"] if block.get("id") else None
        src_path = (
            p.root / block["source"]
            if block.get("source")
            else unit.folder / "blocking" / f"{unit.id}_{st}_preview.png"
        )
        if id_path and id_path.is_file() and src_path.is_file():
            try:
                preserve_map[st] = (id_path, Image.open(id_path).convert("RGB"), Image.open(src_path).convert("RGB"))
            except OSError:
                pass

    showable = 0
    for path in cands:
        st = _candidate_state(unit, path)
        entry = {"file": p.rel(path), "state": st, "status": "pass", "issues": []}
        st_board_path = unit.folder / "blocking" / f"{unit.id}_{st}_preview.png"
        cur_board_im = Image.open(st_board_path).convert("RGB") if st_board_path.is_file() else board_im
        cur_board_t = _rgb_thumb(st_board_path) if st_board_path.is_file() else board_t
        still_im = None
        try:
            still_im = Image.open(path).convert("RGB")
            mad = _mad(cur_board_t, _rgb_thumb(path))
            tile_mad = _tile_median_mad(cur_board_im, still_im)
            eff_mad = min(mad, tile_mad)
            luma_r, _ = _luma_corr(cur_board_im, still_im)
        except OSError:
            mad, tile_mad, eff_mad, luma_r = 999.0, 999.0, 999.0, None
        entry["board_mad"] = round(mad, 2)
        entry["board_tile_mad"] = round(tile_mad, 2)
        if luma_r is not None:
            entry["layout_corr"] = round(luma_r, 3)
        if eff_mad < BOARD_LIKE_MAD:
            entry["status"] = "fail"
            entry["issues"].append(
                f"still too similar to board (mad={mad:.1f}, tile_median={tile_mad:.1f}<{BOARD_LIKE_MAD}); "
                "looks unphotorealized / denoise too low"
            )
        if luma_r is not None and luma_r < LAYOUT_CORR_MIN and _unit_denoise(p, unit, st) < 1.0:
            entry["status"] = "fail"
            entry["issues"].append(
                f"layout drifted sharply from board (layout_corr={luma_r:.2f}<{LAYOUT_CORR_MIN}); "
                "possible extra arch/structure hallucination from still_refs"
            )
        if not face_ok:
            r = face_scores.get(str(path.resolve()), {})
            if r.get("sim") is not None and r.get("bbox") and float(r["sim"]) >= 0.35:
                entry["status"] = "fail"
                entry["issues"].append(
                    f"face_visible false but face detector scored likeness {r['sim']:.2f}; likely facing camera"
                )
        pres = preserve_map.get(st) or (next(iter(preserve_map.values()), None) if len(preserve_map) == 1 else None)
        if pres is not None and still_im is not None:
            _, id_raw, src_raw = pres
            try:
                src_r = src_raw.resize(still_im.size, Image.LANCZOS)
                id_r = id_raw.resize(still_im.size, Image.NEAREST)
                pts = _green_mask_points(id_r)
                if len(pts) >= 64:
                    ox, oy, pm = _best_preserve_shift(still_im, src_r, pts)
                    entry["preserve_mad"] = round(pm, 2)
                    if ox or oy:
                        entry["preserve_shift"] = [ox, oy]
                    if pm > PRESERVE_MATCH_MAD:
                        entry["status"] = "fail"
                        entry["issues"].append(
                            f"still_preserve region does not match source (mad={pm:.1f}>{PRESERVE_MATCH_MAD}); "
                            "print/frame unlocked — fix source or re-run stills through Cooker"
                        )
                    seam = _preserve_seam(still_im, cur_board_im, id_r, ox=ox, oy=oy)
                    if seam is not None:
                        entry["preserve_seam"] = seam
                        if seam["excess"] > PRESERVE_SEAM_EXCESS and seam["ratio"] > PRESERVE_SEAM_RATIO:
                            entry["status"] = "fail"
                            entry["issues"].append(
                                f"still_preserve perimeter shows floating/paste seam "
                                f"(excess={seam['excess']}>{PRESERVE_SEAM_EXCESS}, ratio={seam['ratio']}x>{PRESERVE_SEAM_RATIO}x vs board); "
                                "check still_preserve.id aligns with Blender id pass"
                            )
            except OSError:
                pass
        if entry["status"] == "pass":
            showable += 1
        per.append(entry)

    if showable == 0:
        findings.append({
            "id": "no_showable_stills",
            "status": "fail",
            "objective": "at least one still must clear hard present-gate checks",
            "evidence": [e["file"] for e in per],
            "note": "hold junk; apply fix_hint then cooker stills ≤4 seeds — do not paste-patch candidates",
            "blocks_present": True,
            "fix_hint": _fix_hint_from_candidates(per, unit, themes),
        })
    elif any(e["status"] == "fail" for e in per):
        findings.append({
            "id": "some_stills_fail_gate",
            "status": "unsure",
            "objective": "prefer candidates that clear the present gate",
            "evidence": [e["file"] for e in per if e["status"] == "fail"],
            "note": "do not lead with failing seeds; show only pass candidates or say which failed",
            "blocks_present": False,
        })
    return findings, per


def _fix_hint_from_candidates(per: list[dict], unit, themes: set[str] | None = None) -> str:
    themes = themes or set()
    issues = " ".join(i for e in per for i in e.get("issues") or [])
    bits = []
    if "seam" in issues or "still_preserve" in issues or "preserve" in issues:
        bits.append(
            f"render Blender id pass (cooker block {unit.shot} --passes grey,preview,id), bind still_preserve.id to "
            f"blocking/{unit.id}_start_id.png and omit source; re-run cooker stills ≤4 seeds"
        )
    if "layout drifted" in issues:
        bits.append("remove conflicting cross-angle still_refs or tighten framing lock in still.start")
    if "unphotorealized" in issues or "denoise" in issues or "photoreal" in themes:
        bits.append("raise still_denoise toward 0.90-1.0; stills must read photographic")
    if "facing camera" in issues or "face_visible" in issues or "back" in themes:
        bits.append("keep face_visible false; back to camera, no face, no profile")
    if unit.data.get("still_refs") or "outfitter" in themes:
        bits.append("tighten still.start against still_refs (canon Arch); forbid concentric rings; re-run ≤4 seeds")
    return "; ".join(bits) if bits else (
        "record a C5 note with one diagnosis, then one card change and re-run ≤4 seeds"
    )


def _fix_hint_from_taste(memory: list[dict]) -> str | None:
    texts = " ".join(m.get("text", "") for m in memory if m.get("verdict") in ("note", "rejected")).lower()
    if not texts:
        return None
    hints = []
    if "concentric" in texts or "outfitter" in texts or "twin-rail" in texts or "arch" in texts:
        hints.append(
            "lock Outfitter to twin bronze rails + one ring (still_refs to approved Arch still); forbid concentric rings"
        )
    if "iya" in texts or "abeokuta" in texts or "photograph" in texts or "plate" in texts:
        hints.append(
            "still_preserve source must be the locked canon plate; do not regenerate the print"
        )
    if "back" in texts and "camera" in texts:
        hints.append("enforce back-to-camera (face_visible false + still text); hold front-facing seeds")
    if "3d" in texts or "board" in texts or "blender" in texts:
        hints.append("raise still_denoise; stills must read photographic, not Blender")
    return "; ".join(hints) if hints else None


def _vision_available(project) -> tuple[str, str] | None:
    cfg = project.config.get("ollama") or {}
    url = (cfg.get("url") or "http://127.0.0.1:11434").rstrip("/")
    model = cfg.get("model")
    if not model:
        return None
    return url, model


def _b64_image(im, max_side: int = 1024) -> str:
    from PIL import Image
    rgb = im.convert("RGB")
    rgb.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode()


def _make_preserve_crop(board_path: Path, cand_path: Path, id_path: Path):
    """Side-by-side zoomed crop around the #00FF00 preserve bbox (+80% margin) so seams/double frames are unmistakable."""
    from PIL import Image, ImageDraw
    board = Image.open(board_path).convert("RGB")
    cand = Image.open(cand_path).convert("RGB").resize(board.size, Image.LANCZOS)
    idi = Image.open(id_path).convert("RGB").resize(board.size, Image.NEAREST)
    pts = _green_mask_points(idi)
    if len(pts) < 64:
        return None
    w, h = board.size
    xs = [x for x, _ in pts]
    ys = [y for _, y in pts]
    x0, x1, y0, y1 = min(xs), max(xs) + 1, min(ys), max(ys) + 1
    mx = max(60, int((x1 - x0) * 0.8))
    my = max(60, int((y1 - y0) * 0.8))
    box = (max(0, x0 - mx), max(0, y0 - my), min(w, x1 + mx), min(h, y1 + my))
    cb = board.crop(box)
    cc = cand.crop(box)
    scale = max(1.0, 420.0 / max(1, cb.width, cb.height))
    nw, nh = max(1, int(cb.width * scale)), max(1, int(cb.height * scale))
    cb = cb.resize((nw, nh), Image.LANCZOS)
    cc = cc.resize((nw, nh), Image.LANCZOS)
    strip = Image.new("RGB", (nw * 2 + 16, nh + 32), (20, 20, 20))
    d = ImageDraw.Draw(strip)
    d.text((8, 6), "BOARD CROP", fill=(255, 220, 120))
    d.text((nw + 16, 6), "CANDIDATE CROP", fill=(255, 220, 120))
    strip.paste(cb, (0, 28))
    strip.paste(cc, (nw + 16, 28))
    return strip


def _vision_check_candidate(
    project,
    unit,
    board: Path,
    candidate: Path,
    entry: dict,
    rules: list[str],
    themes: set[str],
    *,
    preserve_id: Path | None = None,
    ref_path: Path | None = None,
    keep_alive: str | int = "30s",
) -> tuple[bool | None, list[str], dict]:
    """Atomic cropped vision checklist on one candidate. Returns (passed|None, fail_reasons, details)."""
    from PIL import Image
    avail = _vision_available(project)
    if not avail:
        return None, [], {"error": "ollama not configured"}
    url, model = avail
    face_visible = unit.data.get("face_visible", True) is not False
    try:
        imgs = [_b64_image(Image.open(board)), _b64_image(Image.open(candidate))]
        img_desc = [
            "IMAGE 1 = raw 3D Blender blocking board (rough stand-in props/costumes are intentionally replaced per Shot Rules).",
            "IMAGE 2 = AI-generated photographic still candidate.",
        ]
        has_crop = False
        if preserve_id and preserve_id.is_file():
            crop = _make_preserve_crop(board, candidate, preserve_id)
            if crop is not None:
                imgs.append(_b64_image(crop, max_side=1024))
                img_desc.append(
                    f"IMAGE {len(imgs)} = zoomed side-by-side crop around the framed wall photograph "
                    "(left=BOARD, right=CANDIDATE)."
                )
                has_crop = True
        if ref_path and ref_path.is_file():
            imgs.append(_b64_image(Image.open(ref_path), max_side=768))
            img_desc.append(f"IMAGE {len(imgs)} = locked reference look for key props/set.")
        rule_txt = "\n".join(f"- {r}" for r in rules[:10]) or "- follow board camera/framing and shot card"
        prompt = (
            "You are Cooker's strict film continuity QC inspector. Describe what you literally see before setting each boolean.\n"
            + "\n".join(img_desc) + "\n"
            + "Shot Rules:\n" + rule_txt + "\n"
            + ("CRITICAL: The subject must have their BACK to the camera — face NOT visible.\n" if not face_visible else "")
            + "Only fail costume_props_ok if IMAGE 2 violates the Shot Rules or invents defects (e.g. mannequin wearing the "
              "woman's shirt, extra people, double arches, concentric rings, wrong prop shape).\n"
            + "Return ONLY JSON with these exact keys:\n"
            '{"orientation_note": "describe which way the subject faces in IMAGE 2", '
            '"orientation_ok": true/false, '
            '"costume_props_note": "describe subject clothes, mannequin/props, and background architecture vs Shot Rules", '
            '"costume_props_ok": true/false, '
            '"preserve_seam_note": "inspect the framed wall photograph / zoomed crop. A slightly warmer grade of the SAME print is correct, not a defect. Fail only for a second or ghost frame, a floating box, a hard cut-out border, or a different photograph than the board.", '
            '"preserve_seam_ok": true/false, '
            '"photoreal_note": "Compared to the raw 3D Blender board in IMAGE 1, has IMAGE 2 clearly converted the person, cloth, and room into a photographic film still (true), or does it still look mostly like the raw 3D Blender viewport render with plastic surfaces (false)?", '
            '"photoreal_ok": true/false, '
            '"defects": ["concise list of any defects observed"]}'
        )
        body = json.dumps({
            "model": model,
            "stream": False,
            "format": "json",
            "think": False,
            "keep_alive": keep_alive,
            "messages": [{"role": "user", "content": prompt, "images": imgs}],
        }).encode()
        req = urllib.request.Request(
            f"{url}/api/chat", data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=150) as resp:
            data = json.loads(resp.read().decode())
        content = (data.get("message") or {}).get("content") or "{}"
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            return None, [], {"error": "non-dict vision json"}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as e:
        return None, [], {"error": str(e)}

    reasons: list[str] = []
    check_orientation = (not face_visible) or ("back" in themes) or bool(unit.cast)
    check_preserve = has_crop or ("plate" in themes) or bool(_preserve_blocks(unit))
    check_photoreal = ("photoreal" in themes) or (float(entry.get("board_mad", 999.0)) < 24.0)

    if check_orientation and parsed.get("orientation_ok") is False:
        reasons.append(f"vision orientation: {parsed.get('orientation_note') or 'wrong orientation'}")
    if parsed.get("costume_props_ok") is False:
        reasons.append(f"vision costume/props: {parsed.get('costume_props_note') or 'prop/costume defect'}")
    if check_preserve and parsed.get("preserve_seam_ok") is False:
        reasons.append(f"vision preserve/seam: {parsed.get('preserve_seam_note') or 'floating/corrupted print'}")
    if check_photoreal and parsed.get("photoreal_ok") is False:
        reasons.append(f"vision photoreal: {parsed.get('photoreal_note') or 'still reads as 3D board'}")

    passed = len(reasons) == 0
    details = {
        "status": "pass" if passed else "fail",
        "orientation_ok": parsed.get("orientation_ok"),
        "costume_props_ok": parsed.get("costume_props_ok"),
        "preserve_seam_ok": parsed.get("preserve_seam_ok"),
        "photoreal_ok": parsed.get("photoreal_ok"),
        "defects": parsed.get("defects") if isinstance(parsed.get("defects"), list) else [],
    }
    return passed, reasons, details


def _vision_check(project, board: Path, candidate: Path, rules: list[str]) -> dict | None:
    """Backward-compatible single-image vision wrapper."""
    from .shots import Unit
    dummy = Unit(id=candidate.stem.split("_")[0], shot=candidate.stem.split("_")[0], scene="0",
                 route="i2v", folder=board.parent.parent, data={})
    passed, reasons, details = _vision_check_candidate(
        project, dummy, board, candidate, {"board_mad": 30.0}, rules, set()
    )
    if passed is None:
        return {
            "id": "vision_unavailable",
            "status": "unsure",
            "objective": "vision present-gate vs board + taste rules",
            "evidence": [],
            "note": f"vision skipped ({details.get('error', 'unavailable')})",
            "blocks_present": False,
        }
    status = "pass" if passed else "fail"
    return {
        "id": "vision_present",
        "status": "unsure" if passed else "fail",
        "objective": "vision present-gate vs board + taste rules",
        "evidence": [project.rel(candidate)],
        "note": "; ".join(reasons)[:400] or "vision checklist passed",
        "blocks_present": not passed,
        "vision_raw": status,
    }


def _first_ref_path(p, unit, state: str) -> Path | None:
    refs = unit.data.get("still_refs") or []
    if isinstance(refs, dict):
        refs = refs.get(state) or []
    for r in refs:
        path = p.root / r
        if path.is_file():
            return path
    return None


def _present_findings(p, units, memory: list[dict], use_vision: bool, only_files: list | None = None) -> tuple[list[dict], list[dict], str | None]:
    findings: list[dict] = []
    candidates: list[dict] = []
    themes = _taste_themes(memory)
    taste_hint = _fix_hint_from_taste(memory)
    hint = None
    # Prioritize card still text + recent director notes/rejections for vision
    card_rules = [m["text"] for m in memory if m.get("source") == "card" and m.get("field", "").startswith(("still.", "face_visible"))]
    dir_rules = [m["text"] for m in memory if m.get("source") == "decisions" and m.get("verdict") in ("note", "rejected")][-6:]
    rules = (card_rules + dir_rules)[:10]
    for u in units:
        findings.extend(_check_locked_refs(p, u))
        findings.extend(_check_taste_card(u, themes))
        findings.extend(_check_preserve_source(p, u, themes))
        mine = None
        if only_files is not None:
            mine = [f for f in only_files if u.owns(str(p.rel(Path(f))))]
        f, per = _check_candidates_present(p, u, themes, only_files=mine)
        findings.extend(f)
        for e in per:
            e["unit"] = u.id
        # Run atomic cropped vision on EVERY candidate that cleared deterministic heuristics
        survivors = [c for c in per if c.get("status") == "pass"]
        if use_vision and survivors:
            pres_blocks = _preserve_blocks(u)
            v_passed, v_failed, v_errors = [], [], []
            for idx, entry in enumerate(survivors):
                st = entry.get("state") or "start"
                board = u.folder / "blocking" / f"{u.id}_{st}_preview.png"
                if not board.is_file():
                    board = u.folder / "blocking" / f"{u.id}_start_preview.png"
                path = p.root / entry["file"]
                if not (board.is_file() and path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}):
                    continue
                pb = pres_blocks.get(st) or (next(iter(pres_blocks.values()), None) if len(pres_blocks) == 1 else None)
                pres_id = (p.root / pb["id"]) if (pb and pb.get("id")) else None
                ref_path = _first_ref_path(p, u, st)
                # Release Ollama VRAM immediately after the final candidate
                ka: str | int = 0 if idx == len(survivors) - 1 else "30s"
                passed, reasons, details = _vision_check_candidate(
                    p, u, board, path, entry, rules, themes, preserve_id=pres_id, ref_path=ref_path, keep_alive=ka
                )
                if passed is None:
                    v_errors.append(details.get("error", "unavailable"))
                    break
                entry["vision"] = details
                if passed:
                    v_passed.append(entry["file"])
                else:
                    entry["status"] = "fail"
                    entry["issues"].extend(reasons)
                    v_failed.append((entry["file"], "; ".join(reasons)))
            if v_errors and not v_passed and not v_failed:
                findings.append({
                    "id": "vision_unavailable",
                    "status": "unsure",
                    "objective": "vision present-gate vs board + taste rules",
                    "evidence": [],
                    "note": f"vision skipped ({v_errors[0]})",
                    "blocks_present": False,
                })
            elif v_passed:
                findings.append({
                    "id": "vision_present",
                    "status": "unsure",  # vision never hard-approves taste
                    "objective": "atomic cropped vision checklist vs board + shot rules",
                    "evidence": v_passed,
                    "note": (
                        f"{len(v_passed)} candidate(s) cleared vision checklist"
                        + (f"; {len(v_failed)} failed vision" if v_failed else "")
                    ),
                    "blocks_present": False,
                    "vision_raw": "pass",
                })
            elif v_failed:
                summary = "; ".join(f"{Path(fn).name}: {why}" for fn, why in v_failed)[:500]
                findings.append({
                    "id": "vision_present",
                    "status": "fail",
                    "objective": "atomic cropped vision checklist vs board + shot rules",
                    "evidence": [fn for fn, _ in v_failed],
                    "note": summary,
                    "blocks_present": True,
                    "vision_raw": "fail",
                    "fix_hint": _fix_hint_from_candidates(per, u, themes),
                })
                hint = summary or hint
        candidates.extend(per)
        if not hint:
            for fnd in findings:
                if fnd.get("blocks_present") and fnd.get("fix_hint"):
                    hint = fnd["fix_hint"]
                    break
        if not hint:
            for fnd in findings:
                if fnd.get("fix_hint"):
                    hint = fnd["fix_hint"]
                    break
    return findings, candidates, hint or taste_hint


def run(p, shot: str, *, present: bool = False, vision: bool | None = None, only_files: list | None = None) -> dict:
    """Check one shot. status is pass | fail | unsure. Never writes decisions.log approvals.

    present=True runs the pre-present gate (heuristics + optional vision) and sets may_present.
    vision=None means auto when present and Ollama is configured; False skips; True attempts.
    """
    units = [u for u in shots.load(p) if shot in (u.id, u.shot)]
    if not units:
        raise LookupError(f"no shot or unit {shot}")
    records = decisions.read(p)
    memory = taste_memory(p, units[0].shot)
    themes = _taste_themes(memory)
    findings: list[dict] = []
    objectives = []
    for u in units:
        objs = objectives_for(u)
        for m in memory:
            if m.get("source") == "decisions" and m.get("verdict") in ("note", "rejected"):
                objs.append(f"[taste] {m['text'][:200]}")
        objectives.append({"unit": u.id, "objectives": objs})
        findings.extend(_check_void(p, u, only_files=only_files))
        findings.extend(_check_files(p, u, records))
        findings.extend(_check_stated(p, u, objs))

    candidates: list[dict] = []
    fix_hint = _fix_hint_from_taste(memory)
    if present:
        use_vision = (_vision_available(p) is not None) if vision is None else bool(vision)
        pf, candidates, hint = _present_findings(p, units, memory, use_vision, only_files=only_files)
        findings.extend(pf)
        fix_hint = hint or fix_hint

    statuses = {f["status"] for f in findings}
    if "fail" in statuses:
        overall = "fail"
    elif "unsure" in statuses:
        overall = "unsure"
    else:
        overall = "pass"

    blocks = any(f.get("blocks_present") for f in findings if f.get("status") == "fail")
    may_present = not blocks
    if present and candidates and all(c.get("status") == "fail" for c in candidates):
        may_present = False
    # Pass candidates that still fail open taste (Outfitter) without vision: hold for director/vision
    if present and may_present and "outfitter" in themes and not any(
        f.get("id") == "vision_present" and f.get("vision_raw") == "pass" for f in findings
    ):
        # Only hold when Ollama is configured (vision was attempted or available); else allow present
        # but annotate — agents must not treat pass as Arch-approved.
        if _vision_available(p) is not None and (vision is None or vision is True):
            may_present = False
            findings.append({
                "id": "taste_outfitter_needs_vision_pass",
                "status": "fail",
                "objective": "Outfitter/Arch taste: vision must pass before present",
                "evidence": [c["file"] for c in candidates if c.get("status") == "pass"],
                "note": "heuristics cannot verify twin-rail Arch; vision fail/skip holds the sheet",
                "blocks_present": True,
                "fix_hint": fix_hint or (
                    "lock Outfitter via still_refs; re-run ≤4 seeds or ask director"
                ),
            })
            overall = "fail"
            fix_hint = findings[-1].get("fix_hint") or fix_hint

    action = "present" if (present and may_present) else ("hold" if present else "review")
    note = (
        "Reviewer never records approved/rejected. "
        + ("Present gate: do not show the sheet when may_present is false; apply fix_hint (≤4 seeds) via "
           "cooker stills/takes — never paste-patch candidates. " if present else "")
        + "On hold, stop show-and-tell. On may_present true, show only candidate status=pass and wait for "
          "the director's pick — pass means fit to show, not approved."
    )

    stage = "C5" if any(gates.state(p, "C5", u, records=records).status != "approved" for u in units) else "C7"
    out = {
        "shot": units[0].shot,
        "units": [u.id for u in units],
        "stage": stage,
        "status": overall,
        "objectives": objectives,
        "findings": findings,
        "taste_memory": memory,
        "taste_themes": sorted(themes),
        "may_approve": False,
        "may_present": may_present,
        "fix_hint": fix_hint,
        "action": action,
        "note": note,
    }
    if present:
        out["candidates"] = candidates
        out["present"] = True
        out["show"] = [c["file"] for c in candidates if c.get("status") == "pass"] if may_present else []
    return out


def write_report(project, report: dict) -> Path:
    """Persist the latest review under .media-cooker/reviews/<shot>.json for agents and the Studio."""
    shot = report["shot"]
    dest = project.root / ".media-cooker" / "reviews" / f"{shot}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return dest


def after_generation(project, shot: str, candidates: list | None = None) -> dict | None:
    """If reviewer is on, run present-gate review and print COOKER REVIEW / COOKER HOLD.

    candidates is the stills this run just wrote. Older files on disk are not part of the batch.
    """
    if not Runtime(project).reviewer():
        return None
    report = run(project, shot, present=True, only_files=candidates)
    path = write_report(project, report)
    print(
        f"COOKER REVIEW {report['shot']} {report['status']} may_present={report['may_present']} "
        f"action={report.get('action')} may_approve={report['may_approve']} report={project.rel(path)}"
        + (f" fix_hint={report['fix_hint']!r}" if report.get("fix_hint") else ""),
        flush=True,
    )
    if not report.get("may_present"):
        print(
            f"COOKER HOLD {report['shot']}: do not present the sheet; "
            f"apply fix_hint then re-queue through Cooker (≤4 seeds). "
            f"Do not paste-patch candidates.",
            flush=True,
        )
    elif report.get("show"):
        print(
            f"COOKER SHOW {report['shot']}: may_present; show only {', '.join(report['show'])}",
            flush=True,
        )
    return report
