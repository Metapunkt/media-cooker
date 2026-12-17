"""Independent objective checks for a shot. Never records approved/rejected.

The reviewer is ON by default (`cooker reviewer on|off`, director-only to toggle). When on, after stills
and takes Cooker runs a fail-closed present-gate review: provenance, taste memory from the card +
decisions.log, hard heuristics, and vision QC (continuity + standalone anatomy/artefact audit + per-shot
checks). Missing/errored vision or any listed defect holds the batch (`may_present=False`).
Taste stays with the director; `may_approve` is always false.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import decisions, faces, gates, guards, metaprompts, preflight, shots, vision
from .handoff import edit_path, polish_dir
from .runtime import Runtime

STRUCTURAL = {
    "no black or flat voided output in stills/takes",
    "fix source stills before patching video frames",
    "C7 take exists only after C5/C6 when those gates apply",
}

# Mean / tile-median absolute RGB difference vs board on downsampled thumbnails:
# below 10.0 catches raw board pass-throughs and thin 3D proxy paint-overs before vision QC.
BOARD_LIKE_MAD = 10.0
# Cast subject region RGB MAD vs 3D board proxy (when subject box/matte exists):
# below 14.0 catches unchanged/thinly-repainted 3D character proxies (empirical: proxy paint-overs 10-12 vs real repaint 35+).
SUBJECT_PROXY_MAD = 14.0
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

_TRIVIAL_DEFECTS = {
    "", "none", "none.", "no", "no defects", "no defects.", "no defects observed",
    "no defects observed.", "n/a", "na", "nil", "nothing", "clean", "ok", "none found",
}


def _clean_defects(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        s = " ".join(str(item or "").split()).strip()
        if s.lower().rstrip(".") in _TRIVIAL_DEFECTS or s.lower() in _TRIVIAL_DEFECTS:
            continue
        out.append(s[:240])
    return out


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
            "by": r.get("by"),
            "text": note[:500],
        })
    return out[-48:]


def _check_void(p, unit, *, only_files: list | None = None, stage: str | None = None) -> list[dict]:
    findings = []
    # When reviewing a specific freshly generated batch (only_files is not None), only block on voids
    # produced by THIS run (guards.voided) so stale _void/ files from earlier runs do not permanently
    # poison later clean batches. Standalone review (only_files is None) checks all files in _void/.
    run_voids = {Path(v).resolve() for v in guards.voided} if only_files is not None else None
    subs = ("takes",) if stage == "C7" else (("stills",) if stage == "C5" else ("stills", "takes"))
    for sub in subs:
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


def _unit_state_map(p, unit, records) -> dict[str, gates.State]:
    return {s.checkpoint: s for s in gates.unit_states(p, unit, records=records)}


def _check_files(p, unit, records) -> list[dict]:
    findings = []
    smap = _unit_state_map(p, unit, records)
    for c, folder, pattern in (
        ("C5", "stills", f"{unit.id}_*_s*.png"),
        ("C7", "takes", f"{unit.id}_*.mp4"),
    ):
        st = smap.get(c) or gates.state(p, c, unit, records=records)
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
        if st.status in ("pending", "stale") and cands:
            findings.append({
                "id": f"pending_{c}",
                "status": "unsure",
                "objective": f"director must pick at {c}",
                "evidence": [p.rel(f) for f in cands[:4]],
                "note": "candidates exist; reviewer cannot approve — present only if may_present",
                "blocks_present": False,
            })
    edit = edit_path(unit)
    st7 = smap.get("C7") or gates.state(p, "C7", unit, records=records)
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


def _preserve_seam(still_im, board_im, id_im, ox: int = 0, oy: int = 0, *, color: str = "#00FF00", tol: int = 48) -> dict | None:
    """Measure step-edge discontinuity across the color-keyed preserve perimeter in candidate vs board."""
    from PIL import Image
    still = still_im.convert("RGB")
    board = board_im.convert("RGB").resize(still.size, Image.LANCZOS)
    idi = id_im.convert("RGB").resize(still.size, Image.NEAREST)
    w, h = still.size
    pts = set(metaprompts.color_mask_points(idi, color=color, tol=tol))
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


def _taste_themes(memory: list[dict], project=None, shot: str | None = None) -> set[str]:
    """Derive structural taste themes strictly from this shot's own card + shot-scoped decisions (ADR 0010).

    Sibling shots in the same act (e.g. `shot:1.01` when reviewing `1.04`) are excluded so shot-specific
    gates (`back`, `plate`, etc.) never leak across unrelated shots.
    """
    def _in_scope(m: dict) -> bool:
        if m.get("source") == "card":
            return True
        if m.get("verdict") not in ("note", "rejected"):
            return False
        if not shot:
            return True
        sc = str(m.get("scope") or "").strip()
        if not sc or sc == f"shot:{shot}" or sc.startswith(f"shot:{shot}."):
            return True
        return False

    texts = " ".join(m.get("text", "") for m in memory if _in_scope(m)).lower()
    all_texts = " ".join(
        m.get("text", "") for m in memory
        if m.get("verdict") in ("note", "rejected") or m.get("source") == "card"
    ).lower()
    themes = set()
    # Universal project-agnostic taste themes
    if "plate" in texts and ("frame" in texts or "photograph" in texts or "locked" in texts or "preserve" in texts):
        themes.add("plate")
    if any(p in texts for p in ("back to camera", "back-to-camera", "back to the camera", "from behind", "face_visible false", "face_visible: false")):
        themes.add("back")
    if "3d" in all_texts or "blender" in all_texts or ("board" in all_texts and ("photo" in all_texts or "3d" in all_texts)):
        themes.add("photoreal")
    # Project-declared themes from <project>/metaprompts/review.yaml
    if project is not None:
        for name, spec in metaprompts.review_themes_spec(project).items():
            if not isinstance(spec, dict):
                continue
            kws = [str(k).lower() for k in (spec.get("keywords") or []) if str(k).strip()]
            if any(k in texts for k in kws):
                themes.add(str(spec.get("theme") or name))
    return themes


def _preserve_blocks(unit) -> dict[str, dict]:
    spec = unit.data.get("still_preserve") or {}
    if isinstance(spec, dict) and spec.get("id"):
        return {"start": spec}
    if isinstance(spec, dict):
        return {k: v for k, v in spec.items() if isinstance(v, dict) and v.get("id")}
    return {}


def _green_mask_points(id_im, color: str = "#00FF00", tol: int = 48) -> list[tuple[int, int]]:
    return metaprompts.color_mask_points(id_im, color=color, tol=tol)


def _masked_mad(a, b, pts: list[tuple[int, int]], ox: int = 0, oy: int = 0) -> float:
    """Mean RGB error of `a` (still) vs `b` (plate) inside the mask, after the same 0.85–1.18 exposure grade
    preserve_locked_print applies."""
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


def _take_candidates(unit, *, latest_only: bool = True) -> list[Path]:
    out_dir = unit.folder / "takes"
    if not out_dir.is_dir():
        return []
    prefix = f"{unit.id}_{unit.data.get('take', {}).get('name', 's')}"
    all_c = sorted(
        (p for p in out_dir.glob(f"{prefix}*.mp4") if p.stem[len(prefix):].isdigit()),
        key=lambda p: int(p.stem[len(prefix):]),
    )
    if latest_only and len(all_c) > LATEST_BATCH:
        return all_c[-LATEST_BATCH:]
    return all_c


def _plate_absent_in_id_passes(p, unit, state: str | None = None) -> bool:
    """Return True only when every expected Blender ID pass exists on disk and has <64 plate-mask pixels."""
    from PIL import Image
    states = [state] if state else (list((unit.data.get("still") or {}).keys()) or ["start"])
    if not states:
        return False
    color, tol = metaprompts.preserve_color(p, None, unit)
    for st in states:
        id_path = unit.folder / "blocking" / f"{unit.id}_{st}_id.png"
        if not id_path.is_file():
            return False
        try:
            with Image.open(id_path) as im:
                if len(_green_mask_points(im, color=color, tol=tol)) >= 64:
                    return False
        except OSError:
            return False
    return True


def _check_preserve_source(p, unit, themes: set[str]) -> list[dict]:
    """Fail present when still_preserve uses a misplaced/hand-drawn ID mask, a _hold source, or wrong plate."""
    from PIL import Image
    findings = []
    blocks = _preserve_blocks(unit)
    plate_required = "plate" in themes and not _plate_absent_in_id_passes(p, unit)
    need_plate = plate_required or bool(blocks)
    if not blocks:
        if plate_required:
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
                    f"shots/{unit.shot}/blocking/{unit.id}_start_id.png (omit source); verify on 1 seed"
                ),
            })
        return findings
    thr = metaprompts.review_thresholds(p, unit)
    min_iou = float(thr.get("preserve_id_min_iou", PRESERVE_ID_MIN_IOU))
    max_plate_mad = float(thr.get("plate_source_mad", PLATE_SOURCE_MAD))
    # Optional default canon plate declared in metaprompts/review.yaml themes or review.yaml root
    review_cfg = metaprompts.load_review_config(p)
    theme_plate_canon = None
    for spec in metaprompts.review_themes_spec(p).values():
        if isinstance(spec, dict) and spec.get("default_canon_plate"):
            theme_plate_canon = spec["default_canon_plate"]
            break
    for state, block in blocks.items():
        id_rel, src_rel = block.get("id"), block.get("source")
        if not id_rel:
            continue
        id_path = p.root / id_rel
        color, tol = metaprompts.preserve_color(p, block, unit)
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
                    f"shots/{unit.shot}/blocking/{unit.id}_{state}_id.png; verify on 1 seed"
                ),
            })
        blender_id = unit.folder / "blocking" / f"{unit.id}_{state}_id.png"
        if id_path.is_file() and blender_id.is_file() and id_path.resolve() != blender_id.resolve():
            try:
                id_im = Image.open(id_path).convert("RGB")
                ref_im = Image.open(blender_id).convert("RGB").resize(id_im.size, Image.NEAREST)
                iou = _mask_iou(
                    set(metaprompts.color_mask_points(id_im, color=color, tol=tol)),
                    set(metaprompts.color_mask_points(ref_im, color=color, tol=tol)),
                )
                if iou < min_iou:
                    findings.append({
                        "id": f"preserve_id_mismatch_{state}",
                        "status": "fail",
                        "objective": "still_preserve ID matte must match Blender's rendered id pass",
                        "evidence": [str(id_rel), p.rel(blender_id)],
                        "note": (
                            f"still_preserve.{state}.id diverges from Blender id pass (IoU={iou:.2f}<{min_iou}); "
                            "hand-drawn/misplaced mask causes floating double-frame artifacts"
                        ),
                        "blocks_present": True,
                        "fix_hint": (
                            f"set still_preserve.{state}.id to {p.rel(blender_id)} (and omit source to use board preview); "
                            "verify on 1 seed"
                        ),
                    })
            except OSError:
                pass
        if not src_rel:
            continue
        src_path = p.root / src_rel
        if not id_path.is_file() or not src_path.is_file():
            continue
        canon_rel = (
            block.get("canon")
            or p.config.get("default_plate_canon")
            or review_cfg.get("default_plate_canon")
            or theme_plate_canon
            or DEFAULT_PLATE_CANON
        )
        canon_path = (p.root / canon_rel) if canon_rel else None
        if not (need_plate and canon_path and canon_path.is_file()):
            continue
        try:
            id_im = Image.open(id_path).convert("RGB")
            src = Image.open(src_path).convert("RGB").resize(id_im.size, Image.LANCZOS)
            plate = Image.open(canon_path).convert("RGB")
            pts = metaprompts.color_mask_points(id_im, color=color, tol=tol)
            if len(pts) < 64:
                continue
            fitted = _fit_plate_into_mask(plate, id_im.size, pts)
            mad = _masked_mad(src, fitted, pts)
            if mad > max_plate_mad:
                findings.append({
                    "id": f"preserve_source_not_canon_{state}",
                    "status": "fail",
                    "objective": "still_preserve source must be the locked plate in frame",
                    "evidence": [str(src_rel), str(canon_rel)],
                    "note": (
                        f"preserve source drifts from locked plate (mad={mad:.1f}>{max_plate_mad}); "
                        "omit source to use Blender board preview (or use locked plate) and re-run cooker stills — "
                        "never PIL-patch generated candidates to force a present"
                    ),
                    "blocks_present": True,
                    "fix_hint": (
                        f"use Blender id pass ({p.rel(blender_id)}) and omit still_preserve.{state}.source "
                        "(board preview already carries the locked plate); verify on 1 seed"
                    ),
                })
        except OSError:
            continue
    return findings


def _check_taste_card(unit, themes: set[str], project=None) -> list[dict]:
    findings = []
    if "back" in themes and unit.data.get("face_visible", True) is not False:
        findings.append({
            "id": "taste_back_needs_face_visible_false",
            "status": "fail",
            "objective": "back-to-camera taste requires face_visible: false",
            "evidence": [],
            "note": "set face_visible false on the card before presenting",
            "blocks_present": True,
            "fix_hint": "set face_visible: false; strengthen still.start back-to-camera; verify on 1 seed",
        })
    if project is not None:
        still_txt = " ".join(str(v) for v in (unit.data.get("still") or {}).values()).lower()
        for name, spec in metaprompts.review_themes_spec(project).items():
            if not isinstance(spec, dict):
                continue
            theme_key = str(spec.get("theme") or name)
            if theme_key not in themes:
                continue
            if spec.get("require_still_refs_or_prompt_groups") and not unit.data.get("still_refs") and not unit.data.get("still_refine_from"):
                groups = spec.get("require_still_refs_or_prompt_groups") or []
                has_canon_rules = bool(groups) and all(
                    any(str(term).lower() in still_txt for term in grp)
                    for grp in groups if isinstance(grp, list) and grp
                )
                findings.append({
                    "id": f"taste_{name}_needs_refs",
                    "status": "unsure" if has_canon_rules else "fail",
                    "objective": str(spec.get("objective") or f"{name} taste check"),
                    "evidence": [],
                    "note": (
                        str(spec.get("advisory_note") or "still_refs omitted; relying on board + explicit rules in still text")
                        if has_canon_rules
                        else str(spec.get("fail_note") or f"add still_refs or explicit {name} rules in still text before presenting")
                    ),
                    "blocks_present": not has_canon_rules,
                    "fix_hint": str(spec.get("fix_hint") or f"add still_refs or explicit {name} rules in still text; verify on 1 seed"),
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


def _check_candidates_present(
    p,
    unit,
    themes: set[str] | None = None,
    only_files: list | None = None,
    *,
    require_vision: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Hard heuristics on stills before vision. Candidates start unverified when vision is required."""
    from PIL import Image
    themes = themes or set()
    findings: list[dict] = []
    per: list[dict] = []
    if only_files is not None:
        cands = [
            Path(f) for f in only_files
            if Path(f).is_file() and Path(f).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
            and unit.owns(str(p.rel(Path(f))))
        ]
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

    thr = metaprompts.review_thresholds(p, unit)
    board_like_mad = float(thr.get("board_like_mad", BOARD_LIKE_MAD))
    subject_proxy_mad = float(thr.get("subject_proxy_mad", SUBJECT_PROXY_MAD))
    layout_corr_min = float(thr.get("layout_corr_min", LAYOUT_CORR_MIN))
    preserve_match_mad = float(thr.get("preserve_match_mad", PRESERVE_MATCH_MAD))
    preserve_seam_excess = float(thr.get("preserve_seam_excess", PRESERVE_SEAM_EXCESS))
    preserve_seam_ratio = float(thr.get("preserve_seam_ratio", PRESERVE_SEAM_RATIO))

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
                color, tol = metaprompts.preserve_color(p, block, unit)
                preserve_map[st] = (
                    id_path,
                    Image.open(id_path).convert("RGB"),
                    Image.open(src_path).convert("RGB"),
                    color,
                    tol,
                )
            except OSError:
                pass

    initial_status = "unverified" if require_vision else "pass"
    for path in cands:
        st = _candidate_state(unit, path)
        entry = {"file": p.rel(path), "kind": "still", "state": st, "status": initial_status, "issues": []}
        prov_ok, prov_msg = guards.check_provenance(p, unit, path, kind="stills")
        if not prov_ok:
            entry["status"] = "fail"
            entry["issues"].append(prov_msg or "provenance check failed")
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
        except OSError as e:
            entry["status"] = "fail"
            entry["issues"].append(f"unreadable still image ({e})")
            mad, tile_mad, eff_mad, luma_r = 0.0, 0.0, 0.0, None
        entry["board_mad"] = round(mad, 2)
        entry["board_tile_mad"] = round(tile_mad, 2)
        if luma_r is not None:
            entry["layout_corr"] = round(luma_r, 3)
        if still_im is not None and (tile_mad < board_like_mad or mad < board_like_mad):
            entry["status"] = "fail"
            entry["issues"].append(
                f"still too similar to board (mad={mad:.1f}, tile_median={tile_mad:.1f}<{board_like_mad}); "
                "looks unphotorealized / denoise too low"
            )
        if still_im is not None:
            sbox = _subject_box_px(unit, cur_board_im.size, st)
            if sbox is not None and unit.cast:
                smad = _subject_region_mad(cur_board_im, still_im, sbox)
                entry["subject_mad"] = round(smad, 2)
                if smad < subject_proxy_mad:
                    entry["status"] = "fail"
                    entry["issues"].append(
                        f"cast subject too similar to 3D board proxy (subject_mad={smad:.1f}<{subject_proxy_mad}); "
                        "proxy silhouette/costume was not genuinely replaced — use cast reference or still_subject_pass"
                    )
            grey_path = unit.folder / "blocking" / f"{unit.id}_{st}_grey.png"
            if sbox is not None and grey_path.is_file():
                try:
                    grey_im = Image.open(grey_path).convert("RGB")
                    g_sat, g_corr, g_mad = _standin_grey_metrics(grey_im, still_im, sbox)
                    entry["standin_sat"] = round(g_sat, 1)
                    if g_corr is not None:
                        entry["standin_grey_corr"] = round(g_corr, 3)
                    entry["standin_grey_mad"] = round(g_mad, 1)
                    if g_sat < 18.0 and (g_mad < 18.0 or (g_corr is not None and g_corr >= 0.78 and g_mad < 28.0)):
                        entry["status"] = "fail"
                        corr_s = f"{g_corr:.2f}" if g_corr is not None else "flat"
                        entry["issues"].append(
                            f"blocking stand-in appears unchanged (grey clay survival: sat={g_sat:.1f}, "
                            f"corr={corr_s}, luma_mad={g_mad:.1f}); stand-in primitive was not replaced"
                        )
                except OSError:
                    pass
                else:
                    cg_bmad = float(thr.get("cg_proxy_trace_board_mad", 22.0))
                    cg_smad = float(thr.get("cg_proxy_trace_subject_mad", 30.0))
                    if luma_r is not None and luma_r >= 0.90 and mad < cg_bmad and smad < cg_smad:
                        entry["status"] = "fail"
                        entry["issues"].append(
                            f"still traced 3D board shading (board_mad={mad:.1f}<{cg_bmad}, subject_mad={smad:.1f}<{cg_smad}, "
                            f"layout_corr={luma_r:.2f}); ensure Picture 1 uses faceless_render and anchor live-action look with an approved still_ref"
                        )
        if luma_r is not None and luma_r < layout_corr_min and _unit_denoise(p, unit, st) < 1.0:
            entry["status"] = "fail"
            entry["issues"].append(
                f"layout drifted sharply from board (layout_corr={luma_r:.2f}<{layout_corr_min}); "
                "possible layout/structure hallucination from still_refs"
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
            _, id_raw, src_raw, p_color, p_tol = pres
            try:
                src_r = src_raw.resize(still_im.size, Image.LANCZOS)
                id_r = id_raw.resize(still_im.size, Image.NEAREST)
                pts = metaprompts.color_mask_points(id_r, color=p_color, tol=p_tol)
                if len(pts) >= 64:
                    ox, oy, pm = _best_preserve_shift(still_im, src_r, pts)
                    entry["preserve_mad"] = round(pm, 2)
                    if ox or oy:
                        entry["preserve_shift"] = [ox, oy]
                    if pm > preserve_match_mad:
                        entry["status"] = "fail"
                        entry["issues"].append(
                            f"still_preserve region does not match source (mad={pm:.1f}>{preserve_match_mad}); "
                            "print/frame unlocked — fix source or re-run stills through Cooker"
                        )
                    seam = _preserve_seam(still_im, cur_board_im, id_r, ox=ox, oy=oy, color=p_color, tol=p_tol)
                    if seam is not None:
                        entry["preserve_seam"] = seam
                        if seam["excess"] > preserve_seam_excess and seam["ratio"] > preserve_seam_ratio:
                            entry["status"] = "fail"
                            entry["issues"].append(
                                f"still_preserve perimeter shows floating/paste seam "
                                f"(excess={seam['excess']}>{preserve_seam_excess}, ratio={seam['ratio']}x>{preserve_seam_ratio}x vs board); "
                                "check still_preserve.id aligns with Blender id pass"
                            )
            except OSError:
                pass
        per.append(entry)

    survivors = [e for e in per if e["status"] != "fail"]
    if not survivors:
        findings.append({
            "id": "no_showable_stills",
            "status": "fail",
            "objective": "at least one still must clear hard present-gate checks",
            "evidence": [e["file"] for e in per],
            "note": "hold junk; diagnose root cause, apply fix_hint and verify on 1 seed — do not paste-patch candidates",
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


def _take_strip_frames(p, unit, video: Path) -> list[Path]:
    """Return the 5 strip frames (0..100%) for a take, extracting them via ffmpeg if missing."""
    from . import takes as takes_mod
    from .adapters import i2v, talk
    work = video.parent / "_frames"
    work.mkdir(parents=True, exist_ok=True)
    expected = [work / f"{video.stem}_{int(f * 100):03d}.png" for f in takes_mod.STRIP]
    if all(f.is_file() for f in expected):
        return expected
    t = unit.data.get("take") or {}
    fps = p.config.get("fps", 24)
    if unit.route == "talk" and t.get("audio") and (p.root / t["audio"]).is_file():
        frames = talk.frames_for(p.root / t["audio"], fps)
    else:
        frames = int(t.get("frames") or i2v.frames_for(unit.data.get("duration", 2.0), fps))
    return takes_mod.strip(video, work, frames, fps)


def _take_inspect_frames(p, unit, video: Path, fallback_frames: list[Path]) -> list[Path]:
    """Extract 9-frame dense inspection sequence (0..100% every 12.5%) for take QC, falling back to 5-frame strip."""
    from . import takes as takes_mod
    from .adapters import i2v, talk
    if not video.is_file() or video.stat().st_size < 1024:
        return fallback_frames
    work = video.parent / "_frames"
    work.mkdir(parents=True, exist_ok=True)
    expected = [work / f"{video.stem}_{int(round(f * 100)):03d}.png" for f in takes_mod.INSPECT_STRIP]
    if all(f.is_file() for f in expected):
        return expected
    t = unit.data.get("take") or {}
    fps = p.config.get("fps", 24)
    try:
        if unit.route == "talk" and t.get("audio") and (p.root / t["audio"]).is_file():
            frames = talk.frames_for(p.root / t["audio"], fps)
        else:
            frames = int(t.get("frames") or i2v.frames_for(unit.data.get("duration", 2.0), fps))
        return takes_mod.strip(video, work, frames, fps, points=takes_mod.INSPECT_STRIP)
    except Exception:
        return fallback_frames


def _make_take_strip_image(frame_paths: list[Path], cell_w: int = 384):
    """Compose labeled contact grid (3x3 at 640px for 9 dense frames, or horizontal strip for <=5 frames)."""
    from PIL import Image, ImageDraw
    n = len(frame_paths)
    cols = 3 if n > 5 else max(1, n)
    rows = (n + cols - 1) // cols
    eff_w = 640 if n > 5 else cell_w
    labels = (
        ("0%", "12%", "25%", "37%", "50%", "62%", "75%", "87%", "100%")
        if n == 9
        else ("0%", "25%", "50%", "75%", "100%")
    )
    cells = []
    for fp in frame_paths:
        im = Image.open(fp).convert("RGB")
        h = max(1, int(im.height * eff_w / max(1, im.width)))
        cells.append(im.resize((eff_w, h), Image.LANCZOS))
    ch = max(c.height for c in cells)
    gap = 6
    header = 26
    total_w = cols * eff_w + (cols - 1) * gap
    total_h = rows * (ch + header) + (rows - 1) * gap
    grid = Image.new("RGB", (total_w, total_h), (18, 18, 18))
    d = ImageDraw.Draw(grid)
    for i, c in enumerate(cells):
        r, col = divmod(i, cols)
        x = col * (eff_w + gap)
        y = r * (ch + header + gap)
        lbl = labels[i] if i < len(labels) else f"#{i}"
        d.text((x + 6, y + 5), lbl, fill=(255, 220, 120))
        grid.paste(c, (x, y + header))
    return grid


def _check_takes_present(
    p,
    unit,
    themes: set[str] | None = None,
    only_files: list | None = None,
    *,
    require_vision: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Deterministic checks on C7 takes via their 5 extracted strip frames before vision QC."""
    from PIL import Image
    themes = themes or set()
    findings: list[dict] = []
    per: list[dict] = []
    if only_files is not None:
        cands = [
            Path(f) for f in only_files
            if Path(f).is_file() and Path(f).suffix.lower() == ".mp4"
            and unit.owns(str(p.rel(Path(f))))
        ]
    else:
        cands = _take_candidates(unit, latest_only=True)
    if not cands:
        return findings, per

    face_ok = unit.data.get("face_visible", True)
    initial_status = "unverified" if require_vision else "pass"
    for video in cands:
        entry = {"file": p.rel(video), "kind": "take", "state": "take", "status": initial_status, "issues": []}
        prov_ok, prov_msg = guards.check_provenance(p, unit, video, kind="takes")
        if not prov_ok:
            entry["status"] = "fail"
            entry["issues"].append(prov_msg or "provenance check failed")
        try:
            frames = _take_strip_frames(p, unit, video)
            entry["_strip_frames"] = [str(f) for f in frames]
        except Exception as e:
            entry["status"] = "fail"
            entry["issues"].append(f"could not extract take frames for review ({e})")
            per.append(entry)
            continue

        # Check every extracted frame for black/flat corruption or washout/exposure collapse
        frame_stats = []
        for fp in frames:
            try:
                im = Image.open(fp)
                if guards.blank_image(im):
                    entry["status"] = "fail"
                    entry["issues"].append(f"take frame {fp.name} is black or flat")
                    break
                frame_stats.append((fp.name, _frame_exposure_stats(im)))
            except OSError as e:
                entry["status"] = "fail"
                entry["issues"].append(f"unreadable take frame {fp.name} ({e})")
                break
        if entry["status"] != "fail" and frame_stats:
            start_mean = frame_stats[0][1]["mean"]
            for fname, st_exp in frame_stats:
                mean_l, wf, bf = st_exp["mean"], st_exp["white_frac"], st_exp["black_frac"]
                if (mean_l >= 232.0 and wf >= 0.50) or (wf >= 0.60 and (mean_l - start_mean) >= 55.0):
                    entry["status"] = "fail"
                    entry["issues"].append(
                        f"take frame {fname} washed out to near-white "
                        f"(mean_luma={mean_l:.1f}, near_white={wf:.0%}, start_luma={start_mean:.1f})"
                    )
                    break
                if mean_l <= 15.0 and bf >= 0.70 and (start_mean - mean_l) >= 50.0:
                    entry["status"] = "fail"
                    entry["issues"].append(
                        f"take frame {fname} collapsed to near-black "
                        f"(mean_luma={mean_l:.1f}, near_black={bf:.0%}, start_luma={start_mean:.1f})"
                    )
                    break

        if not face_ok and entry["status"] != "fail":
            try:
                scores = faces.check(p, frames)
                for fp in frames:
                    r = scores.get(str(fp.resolve()), {})
                    if r.get("sim") is not None and r.get("bbox") and float(r["sim"]) >= 0.35:
                        entry["status"] = "fail"
                        entry["issues"].append(
                            f"face_visible false but take frame {fp.name} scored face likeness {r['sim']:.2f}"
                        )
                        break
            except Exception:
                pass
        per.append(entry)

    survivors = [e for e in per if e["status"] != "fail"]
    if not survivors:
        findings.append({
            "id": "no_showable_takes",
            "status": "fail",
            "objective": "at least one take must clear hard present-gate checks",
            "evidence": [e["file"] for e in per],
            "note": "hold broken takes; diagnose and re-run on 1 seed",
            "blocks_present": True,
            "fix_hint": _fix_hint_from_candidates(per, unit, themes),
        })
    return findings, per


def _fix_hint_from_candidates(per: list[dict], unit, themes: set[str] | None = None) -> str:
    """Build fix_hint from the CURRENT batch's actual failing reasons first (never stale keyword noise)."""
    themes = themes or set()
    issues = " ".join(i for e in per for i in e.get("issues") or []).lower()
    bits = []
    if "vision gate unavailable" in issues or "vision error" in issues or "vision unavailable" in issues:
        bits.append(
            "configure a working vision model (`cooker reviewer --provider ollama|openai|anthropic|gemini --model <name>`) "
            "or start Ollama; the present gate fails closed without a vision verdict"
        )
    if "provenance" in issues or "outside cooker" in issues or "untracked candidate" in issues:
        bits.append("re-run through Cooker (or record director manual handoff via `cooker resume`); never patch candidates outside Cooker")
    if "second person" in issues or "two people" in issues or "two real people" in issues or ("prop" in issues and ("person" in issues or "shirt" in issues)):
        bits.append(
            "visual-input reference leakage (cast photo bleeding onto a secondary prop/figure): add a dedicated prop reference in "
            "still_refs or isolate the subject via two-stage still_subject_pass; verify on 1 seed"
        )
    if "seam" in issues or "still_preserve" in issues or "preserve" in issues:
        bits.append(
            f"render Blender id pass (cooker block {unit.shot} --passes grey,preview,id), bind still_preserve.id to "
            f"blocking/{unit.id}_start_id.png and omit source; verify on 1 seed"
        )
    if "layout drifted" in issues:
        bits.append("remove conflicting cross-angle still_refs or tighten framing lock in still.start; verify on 1 seed")
    if "unphotorealized" in issues or "denoise" in issues or "3d" in issues or "photoreal" in issues:
        bits.append("raise still_denoise toward 0.90-1.0 or check lighting/route; stills must read photographic")
    if "subject_mad" in issues or "proxy silhouette" in issues or "vision likeness" in issues or "vision costume" in issues:
        bits.append(
            "character silhouette or costume drifted from locked cast ref / stayed stuck on 3D proxy: "
            "enable two-stage still_subject_pass (with cast ref + masked crop) or check cast ref / LoRA strength; verify on 1 seed"
        )
    if "facing camera" in issues or "face_visible" in issues or "orientation" in issues:
        bits.append("keep face_visible false with back-view reference only; verify on 1 seed")
    if "continuity" in issues or "motion" in issues or "take frame" in issues:
        bits.append("inspect take.start, take.prompt/negative, take.strength and cast video_lora; verify on 1 seed")
    if "anatomy" in issues or "defect" in issues or "fit_to_show" in issues or "vision check" in issues or "artefact" in issues or "artifact" in issues:
        bits.append(
            "inspect the failed candidate at full resolution, classify cause (visual input/board vs route/params vs wording), "
            "apply one targeted fix, and probe 1 seed"
        )
    if bits:
        return "; ".join(bits)
    return "inspect the failed candidate at full resolution, classify root cause, apply one change, and test 1 seed"


def _fix_hint_from_taste(memory: list[dict], project=None) -> str | None:
    texts = " ".join(m.get("text", "") for m in memory if m.get("verdict") in ("note", "rejected")).lower()
    if not texts:
        return None
    hints = []
    if project is not None:
        for spec in metaprompts.review_themes_spec(project).values():
            if not isinstance(spec, dict):
                continue
            kws = [str(k).lower() for k in (spec.get("keywords") or []) if str(k).strip()]
            if any(k in texts for k in kws) and spec.get("fix_hint"):
                hints.append(str(spec["fix_hint"]))
    if "photograph" in texts or "plate" in texts:
        hints.append("still_preserve source must be the locked canon plate; do not regenerate the print")
    if "back" in texts and "camera" in texts:
        hints.append("enforce back-to-camera (face_visible false + still text); hold front-facing seeds")
    if "3d" in texts or "board" in texts or "blender" in texts:
        hints.append("raise still_denoise; stills must read photographic, not Blender")
    return "; ".join(dict.fromkeys(hints)) if hints else None


def _vision_available(project) -> tuple[str, str] | None:
    cfg = vision.resolve_config(project)
    if not cfg:
        return None
    return cfg["url"], cfg["model"]


_DEFAULT_VISION_AVAILABLE = _vision_available


def _resolve_vision_cfg(
    project,
    *,
    provider: str | None = None,
    model: str | None = None,
    caller: str | None = None,
    agent_vision: bool | None = None,
) -> dict | None:
    if provider is not None or model is not None or agent_vision is not None:
        return vision.resolve_config(
            project, provider=provider, model=model, caller=caller, agent_vision=agent_vision
        )
    cfg = vision.resolve_config(project, caller=caller)
    if _vision_available is _DEFAULT_VISION_AVAILABLE:
        return cfg
    avail = _vision_available(project)
    if not avail:
        return None
    if isinstance(avail, dict):
        return avail
    url, mdl = avail
    if cfg:
        if url != "agent://steering" and cfg.get("provider") != "agent" and (
            cfg.get("url") != url or cfg.get("model") != mdl
        ):
            return {**cfg, "url": url, "model": mdl}
        return cfg
    if url == "agent://steering":
        return {
            "provider": "agent", "url": url, "model": mdl,
            "api_key_env": None, "think": None, "timeout": 0, "mode": "agent",
        }
    return {
        "provider": "ollama", "url": url, "model": mdl,
        "api_key_env": None, "think": None, "timeout": 150,
    }


_REPLACE_META_RE = re.compile(
    r"\breplace\s+(?:the\s+)?(?:grey|gray|3d|blocking|clay|placeholder|plain)\s+"
    r"(?:(?:grey|gray|3d|blocking|clay|placeholder|plain)\s+)*"
    r"(?:mannequin|stand-?in|proxy|placeholder|figure|primitive)[^.,;]*?\bwith\b\s*",
    re.I,
)
_PROXY_PHRASE_RE = re.compile(
    r"\b(?:the\s+)?(?:grey|gray|3d|blocking|clay)\s+"
    r"(?:mannequin|stand-?in|proxy|placeholder|primitive)\b",
    re.I,
)


def _sanitize_scene_text(text: str) -> str:
    """Strip prompt meta-instructions about replacing grey/3D stand-ins so Pass 2 VLMs do not hallucinate them."""
    s = _REPLACE_META_RE.sub("", text)
    s = _PROXY_PHRASE_RE.sub("subject", s)
    s = re.sub(r"\bPicture\s+\d+\b", "the scene", s, flags=re.I)
    return " ".join(s.split())


def _frame_exposure_stats(im) -> dict:
    """Mean luminance and near-white / near-black pixel fractions for take exposure/washout checks."""
    g = im.convert("L").resize((160, 90))
    px = list(g.getdata())
    n = max(1, len(px))
    return {
        "mean": sum(px) / n,
        "white_frac": sum(1 for v in px if v >= 245) / n,
        "black_frac": sum(1 for v in px if v <= 10) / n,
    }


def _standin_grey_metrics(grey_im, still_im, box: tuple[int, int, int, int]) -> tuple[float, float | None, float]:
    """Compare candidate against C4 grey clay pass inside the stand-in box: (mean_saturation, luma_corr, luma_mad)."""
    from PIL import Image
    st = still_im.resize(grey_im.size, Image.LANCZOS) if still_im.size != grey_im.size else still_im
    gc = grey_im.crop(box).resize((48, 72), Image.BILINEAR)
    sc = st.crop(box).resize((48, 72), Image.BILINEAR)
    hsv_s = list(sc.convert("HSV").split()[1].getdata())
    mean_sat = sum(hsv_s) / max(1, len(hsv_s))
    gl = list(gc.convert("L").getdata())
    sl = list(sc.convert("L").getdata())
    luma_mad = sum(abs(a - b) for a, b in zip(gl, sl)) / max(1, len(gl))
    corr, _ = _luma_corr(gc, sc, size=(24, 36))
    return mean_sat, corr, luma_mad


def _scene_context(unit, state: str = "start") -> str:
    """Concise 1-2 line summary of intentional scene/props so Pass 2 doesn't misflag canon props as AI artefacts."""
    bits = []
    framing = " ".join(str(unit.data.get("framing") or "").split())
    picture = " ".join(str(unit.data.get("picture") or unit.data.get("beat") or "").split())
    if framing:
        bits.append(f"Framing: {framing[:160]}")
    elif picture:
        bits.append(f"Shot: {picture[:160]}")
    still_txt = _sanitize_scene_text(str((unit.data.get("still") or {}).get(state) or ""))
    if still_txt:
        bits.append(f"Intended elements: {still_txt[:420]}")
    if _preserve_blocks(unit):
        bits.append("A locked canon framed photograph/artwork is intentionally placed on the wall/shelf.")
    return "\n".join(bits)


def _b64_image(im, max_side: int = 1024) -> str:
    return vision.b64_image(im, max_side=max_side)


def _make_preserve_crop(board_path: Path, cand_path: Path, id_path: Path, *, color: str = "#00FF00", tol: int = 48):
    """Side-by-side zoomed crop around the color-keyed preserve bbox (+80% margin) so seams/double frames are unmistakable."""
    from PIL import Image, ImageDraw
    board = Image.open(board_path).convert("RGB")
    cand = Image.open(cand_path).convert("RGB").resize(board.size, Image.LANCZOS)
    idi = Image.open(id_path).convert("RGB").resize(board.size, Image.NEAREST)
    pts = metaprompts.color_mask_points(idi, color=color, tol=tol)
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


def _subject_pass_spec(unit, state: str) -> dict | None:
    raw = unit.data.get("still_subject_pass")
    if not isinstance(raw, dict):
        return None
    if state in raw and isinstance(raw[state], dict):
        return raw[state]
    if "default" in raw and isinstance(raw["default"], dict):
        return raw["default"]
    if any(k in raw for k in ("box", "crop", "cast_ref", "denoise", "prompt", "matte", "mask_mode", "stage1", "use_plate", "enabled")):
        return raw
    return None


def _parse_box_px(box, size: tuple[int, int]) -> tuple[int, int, int, int] | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        vals = [float(v) for v in box]
    except (TypeError, ValueError):
        return None
    w, h = size
    if all(0.0 <= v <= 1.0 for v in vals):
        x0, y0, x1, y1 = int(round(vals[0] * w)), int(round(vals[1] * h)), int(round(vals[2] * w)), int(round(vals[3] * h))
    else:
        x0, y0, x1, y1 = int(round(vals[0])), int(round(vals[1])), int(round(vals[2])), int(round(vals[3]))
    x0, y0 = max(0, min(w - 1, x0)), max(0, min(h - 1, y0))
    x1, y1 = max(x0 + 1, min(w, x1)), max(y0 + 1, min(h, y1))
    if (x1 - x0) < 16 or (y1 - y0) < 16:
        return None
    return (x0, y0, x1, y1)


def _subject_box_px(unit, size: tuple[int, int], state: str = "start") -> tuple[int, int, int, int] | None:
    """Resolve pixel bounding box of the cast subject from explicit still_subject_pass/still_subject_box or Blender matte."""
    spec = _subject_pass_spec(unit, state)
    if spec and spec.get("box"):
        parsed = _parse_box_px(spec["box"], size)
        if parsed is not None:
            return parsed
    if unit.data.get("still_subject_box"):
        parsed = _parse_box_px(unit.data.get("still_subject_box"), size)
        if parsed is not None:
            return parsed
    matte = unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"
    if not matte.is_file():
        return None
    preview = unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    if preview.is_file():
        try:
            if matte.stat().st_mtime + 2.0 < preview.stat().st_mtime:
                return None
        except OSError:
            pass
    from PIL import Image
    try:
        m = Image.open(matte).convert("L").resize(size, Image.NEAREST)
    except OSError:
        return None
    w, h = size
    mp = m.load()
    x0, y0, x1, y1, hits = w, h, 0, 0, 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if mp[x, y] > 128:
                hits += 1
                if x < x0: x0 = x
                if y < y0: y0 = y
                if x > x1: x1 = x
                if y > y1: y1 = y
    if hits < 64 or x1 <= x0 + 8 or y1 <= y0 + 8:
        return None
    return (x0, y0, min(w, x1 + 2), min(h, y1 + 2))


def _subject_region_mad(board_im, still_im, box: tuple[int, int, int, int]) -> float:
    """Low-frequency RGB MAD inside the cast subject bbox to distinguish real replacement from thin 3D proxy repaint."""
    from PIL import Image
    st = still_im.resize(board_im.size, Image.LANCZOS) if still_im.size != board_im.size else still_im
    bc = board_im.crop(box).resize((48, 72), Image.BILINEAR)
    sc = st.crop(box).resize((48, 72), Image.BILINEAR)
    return _mad(bc, sc)


def _make_subject_compare_strip(board_path: Path, cand_path: Path, cast_ref_path: Path, box: tuple[int, int, int, int]):
    """Build a 1:1 side-by-side comparison strip: [LOCKED CAST REF | BOARD PROXY (3D) | CANDIDATE (1:1)]."""
    from PIL import Image, ImageDraw
    board = Image.open(board_path).convert("RGB")
    cand = Image.open(cand_path).convert("RGB").resize(board.size, Image.LANCZOS)
    ref = Image.open(cast_ref_path).convert("RGB")
    w, h = board.size
    x0, y0, x1, y1 = box
    mx = max(16, int((x1 - x0) * 0.10))
    my = max(12, int((y1 - y0) * 0.06))
    pbox = (max(0, x0 - mx), max(0, y0 - my), min(w, x1 + mx), min(h, y1 + my))
    cb = board.crop(pbox)
    cc = cand.crop(pbox)
    target_h = 512

    def _fit_h(im):
        nw = max(64, int(round(im.width * target_h / max(1, im.height))))
        return im.resize((nw, target_h), Image.LANCZOS)

    panels = [
        ("LOCKED CAST REF", _fit_h(ref)),
        ("BOARD PROXY (3D)", _fit_h(cb)),
        ("CANDIDATE (1:1)", _fit_h(cc)),
    ]
    gap = 12
    total_w = sum(im.width for _, im in panels) + gap * (len(panels) - 1)
    strip = Image.new("RGB", (total_w, target_h + 32), (18, 18, 18))
    d = ImageDraw.Draw(strip)
    x = 0
    for label, im in panels:
        d.text((x + 8, 8), label, fill=(255, 225, 130))
        strip.paste(im, (x, 32))
        x += im.width + gap
    return strip


def _make_face_compare_strip(board_path: Path, cand_path: Path, cast_ref_path: Path, box: tuple[int, int, int, int]):
    """Build a 1:1 close-up face/head strip: [LOCKED CAST REF | CANDIDATE FACE (1:1)] from the upper subject bbox."""
    from PIL import Image, ImageDraw
    board = Image.open(board_path).convert("RGB")
    cand = Image.open(cand_path).convert("RGB").resize(board.size, Image.LANCZOS)
    ref = Image.open(cast_ref_path).convert("RGB")
    w, h = board.size
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    # Upper 42% of the subject matte covers head, hair, face/profile, and neckline.
    fy1 = min(h, y0 + max(64, int(round(bh * 0.42))))
    mx = max(16, int(round(bw * 0.14)))
    my = max(12, int(round((fy1 - y0) * 0.12)))
    fbox = (max(0, x0 - mx), max(0, y0 - my), min(w, x1 + mx), min(h, fy1 + my))
    fc = cand.crop(fbox)
    target_h = 512

    def _fit_h(im):
        nw = max(64, int(round(im.width * target_h / max(1, im.height))))
        return im.resize((nw, target_h), Image.LANCZOS)

    panels = [
        ("LOCKED CAST REF", _fit_h(ref)),
        ("CANDIDATE FACE (1:1)", _fit_h(fc)),
    ]
    gap = 12
    total_w = sum(im.width for _, im in panels) + gap * (len(panels) - 1)
    strip = Image.new("RGB", (total_w, target_h + 32), (18, 18, 18))
    d = ImageDraw.Draw(strip)
    x = 0
    for label, im in panels:
        d.text((x + 8, 8), label, fill=(255, 225, 130))
        strip.paste(im, (x, 32))
        x += im.width + gap
    return strip


def _has_cast_ref_check(p, unit) -> bool:
    """True when the shot has cast members and at least one locked cast reference on disk."""
    return bool(unit.cast) and bool(_cast_look_ref_paths(p, unit))


def _vision_standin_check(vcfg: dict, grey_board: Path, candidate: Path, keep_alive) -> tuple[bool | None, str]:
    """Focused 2-image check: is the grey 3D blocking stand-in from Image 1 still visible in Image 2?"""
    from PIL import Image
    prompt = (
        "IMAGE 1 is a 3D grey clay blocking render containing a grey placeholder stand-in figure "
        "(such as a grey mannequin, sphere-on-cylinder, or untextured clay proxy).\n"
        "IMAGE 2 is the AI-generated photographic film still.\n"
        "Question: Is that grey 3D placeholder stand-in still visibly present ANYWHERE in IMAGE 2 "
        "(either instead of the real person, or left behind in the room as a grey object/prop)?\n"
        'Return ONLY JSON: {"standin_present": true/false, "note": "one short sentence"}.'
    )
    try:
        parsed = vision.chat_json(
            vcfg, prompt,
            [_b64_image(Image.open(grey_board), max_side=768), _b64_image(Image.open(candidate), max_side=1024)],
            keep_alive=keep_alive, urlopen=urllib.request.urlopen,
        )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError, RuntimeError) as e:
        return None, str(e)
    ans = parsed.get("standin_present") if isinstance(parsed, dict) else None
    return (ans if isinstance(ans, bool) else None), str((parsed or {}).get("note") or "")[:200]


def _vision_yes_no(vcfg: dict, candidate: Path, question: str, keep_alive) -> tuple[bool | None, str]:
    """One literal yes/no question about the candidate alone."""
    from PIL import Image
    prompt = (
        "Look at the image and answer literally from what you see. Return ONLY JSON: "
        '{"note": "describe what you see that decides the answer", "answer": true/false}\n'
        f"Question: {question}"
    )
    try:
        parsed = vision.chat_json(
            vcfg, prompt, [_b64_image(Image.open(candidate), max_side=1280)],
            keep_alive=keep_alive, urlopen=urllib.request.urlopen,
        )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError, RuntimeError) as e:
        return None, f"vision error: {e}"
    answer = parsed.get("answer") if isinstance(parsed, dict) else None
    return (answer if isinstance(answer, bool) else None), str((parsed or {}).get("note") or "")[:200]


def _vision_quality_audit(
    vcfg: dict,
    candidate: Path,
    face_visible: bool,
    keep_alive,
    *,
    scene_context: str = "",
    rubric_notes: list[str] | None = None,
) -> tuple[dict | None, str | None]:
    """Standalone general-defect & anatomy audit on the candidate alone (no 3D board anchor)."""
    from PIL import Image
    ctx_block = (
        "Intended scene context (do NOT flag intentional scripted props or set pieces as defects merely for existing; "
        "DO flag them if they look plastic/CG-rendered, malformed, mutated into an unintended person, disconnected/broken, "
        "or badly composited):\n"
        f"{scene_context}\n"
        if scene_context else ""
    )
    rubric_block = (
        "Project rubric notes:\n" + "\n".join(f"- {n}" for n in (rubric_notes or [])) + "\n"
        if rubric_notes else ""
    )
    prompt = (
        "You are a strict film quality-control supervisor inspecting ONE AI-generated film still for defects.\n"
        "Inspect the ENTIRE image carefully before setting any boolean. Be strict: if a film director would reject "
        "this frame because something looks off, malformed, plastic/CG, or AI-artifacted, fail it.\n"
        + ctx_block
        + rubric_block
        + ("The main subject should have their back to camera (no readable face).\n" if not face_visible else "")
        + "Check:\n"
        "1. Anatomy & figures: hands, fingers, wrists, arms, legs, feet, posture, proportions, extra/missing limbs, duplicated or fused people.\n"
        "2. Faces & surfaces: melted, warped, cross-eyed, or uncanny faces (if visible); plastic/CG skin, hair, room surfaces, or cloth; props or figures mutating into unintended people.\n"
        "3. Objects & artefacts: garbled or melted props, broken perspective or architecture, floating/disconnected parts, double frames, unintended text/watermarks, seams, smudges, or anything visibly off.\n"
        "Return ONLY JSON with these exact keys:\n"
        '{"anatomy_note": "describe hands, fingers, limbs, legs, feet, proportions, and figure count", '
        '"anatomy_ok": true/false, '
        '"face_subject_note": "describe faces (if visible), skin/hair/cloth photographic realism, and any prop/figure anomalies", '
        '"face_subject_ok": true/false, '
        '"objects_artifacts_note": "describe props, architecture, frames, and any glitches or things that look off", '
        '"objects_artifacts_ok": true/false, '
        '"general_defects": ["concise list of real visible defects; [] ONLY if genuinely clean"], '
        '"fit_to_show": true/false}'
    )
    try:
        parsed = vision.chat_json(
            vcfg, prompt, [_b64_image(Image.open(candidate), max_side=1280)],
            keep_alive=keep_alive, urlopen=urllib.request.urlopen,
        )
        return parsed, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError, RuntimeError) as e:
        return None, str(e)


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
    vcfg: dict | None = None,
    open_notes: list[dict] | None = None,
) -> tuple[bool | None, list[str], dict]:
    """Multi-pass vision QC on one still candidate:
    1) Board/continuity checklist + open director flags + defects
    2) Standalone anatomy/face/objects/artefacts audit on the candidate alone
    3) Shot-card literal yes/no `still_checks`
    Any listed defect or failed/unanswered check blocks the candidate (fail closed).
    """
    from PIL import Image
    cfg = vcfg or _resolve_vision_cfg(project)
    if not cfg:
        return None, [], {"error": "no vision model configured"}
    face_visible = unit.data.get("face_visible", True) is not False
    notes_list = open_notes if open_notes is not None else preflight.open_director_notes(project, unit, checkpoint="C5")
    has_open_notes = bool(notes_list)
    still_checks = unit.data.get("still_checks") or []
    cast_refs = _cast_look_ref_paths(project, unit)
    has_cast_ref = bool(unit.cast) and bool(cast_refs)
    call1_ka: str | int = "30s"
    call2_ka: str | int = "30s" if still_checks else keep_alive

    try:
        board_im = Image.open(board)
        imgs = [_b64_image(board_im), _b64_image(Image.open(candidate))]
        img_desc = [
            "IMAGE 1 = raw 3D Blender blocking board (rough stand-in props/costumes are intentionally replaced per Shot Rules).",
            "IMAGE 2 = AI-generated photographic still candidate.",
        ]
        has_crop = False
        if preserve_id and preserve_id.is_file():
            p_block = _preserve_blocks(unit).get(entry.get("state") or "start")
            p_color, p_tol = metaprompts.preserve_color(project, p_block, unit)
            crop = _make_preserve_crop(board, candidate, preserve_id, color=p_color, tol=p_tol)
            if crop is not None:
                imgs.append(_b64_image(crop, max_side=1024))
                img_desc.append(
                    f"IMAGE {len(imgs)} = zoomed side-by-side crop around the preserved print/frame region "
                    "(left=BOARD, right=CANDIDATE)."
                )
                has_crop = True
        if has_cast_ref:
            sbox = _subject_box_px(unit, board_im.size, entry.get("state") or "start")
            if sbox is not None:
                sstrip = _make_subject_compare_strip(board, candidate, cast_refs[0], sbox)
                imgs.append(_b64_image(sstrip, max_side=1400))
                img_desc.append(
                    f"IMAGE {len(imgs)} = 1:1 side-by-side character comparison strip: "
                    "left=LOCKED CAST REF, middle=3D BOARD PROXY, right=CANDIDATE 1:1 crop."
                )
            else:
                imgs.append(_b64_image(Image.open(cast_refs[0]), max_side=768))
                img_desc.append(f"IMAGE {len(imgs)} = LOCKED CAST REF (target character likeness and exact costume).")
        if ref_path and ref_path.is_file():
            imgs.append(_b64_image(Image.open(ref_path), max_side=768))
            img_desc.append(f"IMAGE {len(imgs)} = locked reference look for key props/set.")
        rule_txt = "\n".join(f"- {r}" for r in rules[:10]) or "- follow board camera/framing and shot card"
        notes_txt = ""
        if has_open_notes:
            notes_txt = (
                "Director's open flags (EVERY flag must be resolved in IMAGE 2, or set director_notes_ok=false):\n"
                + "\n".join(f"- [{n.get('verdict')}] {n['note']}" for n in notes_list[-5:])
                + "\n"
            )
        cast_schema_extra = (
            '"character_likeness_note": "compare CANDIDATE 1:1 directly against LOCKED CAST REF (and check it did NOT keep the 3D BOARD PROXY silhouette): head shape, hair crop/texture, neck/shoulder build, skin tone, face/profile", '
            '"character_likeness_ok": true/false, '
            '"costume_match_note": "compare CANDIDATE garment directly against LOCKED CAST REF: neckline, sleeve length and roll, fabric weave/drape, back yoke/pleats, hem cut, and trousers", '
            '"costume_match_ok": true/false, '
            if has_cast_ref else ""
        )
        cast_guidance = (
            "CRITICAL CAST CHECK: Compare the character directly against LOCKED CAST REF. "
            "Fail character_likeness_ok if head/hair silhouette, neck, shoulder build, or profile still resembles the 3D BOARD PROXY or a different person instead of LOCKED CAST REF. "
            "Fail costume_match_ok if sleeve length/roll, shirt cut/drape/hem, fabric weave, or garment details do not match LOCKED CAST REF.\n"
            if has_cast_ref else ""
        )
        rubric_notes = metaprompts.vision_rubric_notes(project, unit)
        rubric_txt = (
            "Project rubric notes:\n" + "\n".join(f"- {n}" for n in rubric_notes) + "\n"
            if rubric_notes else ""
        )
        prompt = (
            "You are Cooker's strict film continuity QC inspector. Describe what you literally see before setting each boolean.\n"
            + "\n".join(img_desc) + "\n"
            + "Shot Rules:\n" + rule_txt + "\n"
            + rubric_txt
            + notes_txt
            + ("CRITICAL: The subject must have their BACK to the camera — face NOT visible.\n" if not face_visible else "")
            + cast_guidance
            + "Fail costume_props_ok if IMAGE 2 violates the Shot Rules or invents defects (e.g. prop/figure mutated into "
              "an unintended person or wearing the wrong clothes, extra people, duplicated set pieces, wrong prop shape).\n"
            + "List ONLY genuine defects that would make a director reject IMAGE 2 in `defects` (empty list [] if clean).\n"
            + "Return ONLY JSON with these exact keys:\n"
            '{"orientation_note": "describe which way the subject faces in IMAGE 2", '
            '"orientation_ok": true/false, '
            + cast_schema_extra
            + '"costume_props_note": "describe subject clothes, props/set dressing, and background architecture vs Shot Rules", '
            '"costume_props_ok": true/false, '
            '"preserve_seam_note": "inspect the preserved graphic/framed print crop. A slightly warmer grade of the SAME print is correct. Fail for a second/ghost frame, floating box, cut-out border, or different artwork.", '
            '"preserve_seam_ok": true/false, '
            '"photoreal_note": "Compared to IMAGE 1, has IMAGE 2 clearly converted the person, cloth, and room into a photographic 35mm film still (true), or does it still look like a 3D render or plastic surfaces (false)?", '
            '"photoreal_ok": true/false, '
            '"director_notes_note": "check IMAGE 2 against the director open flags above (or n/a if none)", '
            '"director_notes_ok": true/false, '
            '"defects": ["concise list of any real defects observed; [] if none"]}'
        )
        parsed = vision.chat_json(cfg, prompt, imgs, keep_alive=call1_ka, urlopen=urllib.request.urlopen)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError, RuntimeError) as e:
        return None, [], {"error": str(e), "provider": cfg["provider"], "model": cfg["model"]}

    reasons: list[str] = []
    check_orientation = (not face_visible) or ("back" in themes) or bool(unit.cast)
    check_preserve = has_crop or ("plate" in themes and not _plate_absent_in_id_passes(p, unit, state)) or bool(_preserve_blocks(unit))

    if check_orientation and parsed.get("orientation_ok") is not True:
        reasons.append(f"vision orientation: {parsed.get('orientation_note') or 'wrong or unverified orientation'}")
    if has_cast_ref and parsed.get("character_likeness_ok") is not True:
        reasons.append(
            f"vision likeness: {parsed.get('character_likeness_note') or 'character silhouette/profile does not match locked cast ref'}"
        )
    if has_cast_ref and parsed.get("costume_match_ok") is not True:
        reasons.append(
            f"vision costume: {parsed.get('costume_match_note') or 'costume cut/sleeves/fabric do not match locked cast ref'}"
        )
    if parsed.get("costume_props_ok") is not True:
        reasons.append(f"vision costume/props: {parsed.get('costume_props_note') or 'prop/costume defect'}")
    if check_preserve and parsed.get("preserve_seam_ok") is not True:
        reasons.append(f"vision preserve/seam: {parsed.get('preserve_seam_note') or 'floating/corrupted print'}")
    # Photorealism is ALWAYS checked (never bypassed on board_mad >= 24)
    if parsed.get("photoreal_ok") is not True:
        reasons.append(f"vision photoreal: {parsed.get('photoreal_note') or 'still reads as 3D/plastic'}")
    if has_open_notes and parsed.get("director_notes_ok") is False:
        reasons.append(f"vision director flag: {parsed.get('director_notes_note') or 'open director objection unresolved'}")

    defects = _clean_defects(parsed.get("defects"))
    for d in defects:
        reasons.append(f"vision defect: {d}")

    # Pass 2: standalone general quality, anatomy & artefact audit on candidate alone (with brief scene context)
    quality, q_err = _vision_quality_audit(
        cfg, candidate, face_visible, call2_ka,
        scene_context=_scene_context(unit, entry.get("state") or "start"),
        rubric_notes=rubric_notes,
    )
    general_defects: list[str] = []
    if quality is None:
        return None, [], {"error": f"quality audit failed: {q_err}", "provider": cfg["provider"], "model": cfg["model"]}
    if quality.get("anatomy_ok") is not True:
        reasons.append(f"vision anatomy: {quality.get('anatomy_note') or 'anatomy/limb/proportion defect'}")
    if quality.get("face_subject_ok") is not True:
        reasons.append(f"vision face/subject: {quality.get('face_subject_note') or 'face/skin/subject defect'}")
    if quality.get("objects_artifacts_ok") is not True:
        reasons.append(f"vision artefacts: {quality.get('objects_artifacts_note') or 'garbled object or visual artefact'}")
    if quality.get("fit_to_show") is not True:
        reasons.append("vision general QC: marked not fit_to_show")
    general_defects = _clean_defects(quality.get("general_defects"))
    for d in general_defects:
        reasons.append(f"vision defect: {d}")

    # Pass 2b: focused 2-image stand-in check against C4 grey clay blocking render (when present)
    standin_present: bool | None = None
    standin_note = ""
    grey_board = unit.folder / "blocking" / f"{unit.id}_{entry.get('state') or 'start'}_grey.png"
    if grey_board.is_file():
        standin_present, standin_note = _vision_standin_check(cfg, grey_board, candidate, "30s" if still_checks else keep_alive)
        if standin_present is True:
            reasons.append(f"vision stand-in: {standin_note or 'grey 3D blocking stand-in still present in candidate'}")
        elif standin_present is None:
            reasons.append(f"vision stand-in check unanswered (fail closed): {standin_note}")

    # Pass 3: per-shot literal yes/no checks (fail closed on unanswered/None)
    answers = []
    for idx, check in enumerate(still_checks):
        ka = keep_alive if idx == len(still_checks) - 1 else "30s"
        answer, note = _vision_yes_no(cfg, candidate, check["ask"], ka)
        answers.append({"ask": check["ask"], "answer": answer, "note": note})
        if answer is None:
            reasons.append(f"vision check unanswered (fail closed): {check['ask']} ({note})")
        elif answer != bool(check.get("expect", True)):
            reasons.append(f"vision check: {check['ask']} -> {answer} ({note})")

    passed = len(reasons) == 0
    details = {
        "status": "pass" if passed else "fail",
        "provider": cfg["provider"],
        "model": cfg["model"],
        "orientation_ok": parsed.get("orientation_ok"),
        "character_likeness_ok": parsed.get("character_likeness_ok") if has_cast_ref else None,
        "costume_match_ok": parsed.get("costume_match_ok") if has_cast_ref else None,
        "costume_props_ok": parsed.get("costume_props_ok"),
        "preserve_seam_ok": parsed.get("preserve_seam_ok"),
        "photoreal_ok": parsed.get("photoreal_ok"),
        "director_notes_ok": parsed.get("director_notes_ok") if has_open_notes else None,
        "anatomy_ok": quality.get("anatomy_ok"),
        "face_subject_ok": quality.get("face_subject_ok"),
        "objects_artifacts_ok": quality.get("objects_artifacts_ok"),
        "fit_to_show": quality.get("fit_to_show"),
        "standin_present": standin_present,
        "checks": answers,
        "defects": defects + [d for d in general_defects if d not in defects],
    }
    return passed, reasons, details


def _vision_check_take(
    project,
    unit,
    entry: dict,
    *,
    keep_alive: str | int = "30s",
    vcfg: dict | None = None,
    open_notes: list[dict] | None = None,
) -> tuple[bool | None, list[str], dict]:
    """Vision QC on a C7 video take via its 5-frame strip (0..100%) compared to take.start."""
    from PIL import Image
    cfg = vcfg or _resolve_vision_cfg(project)
    if not cfg:
        return None, [], {"error": "no vision model configured"}
    frame_paths = [Path(f) for f in (entry.get("_strip_frames") or []) if Path(f).is_file()]
    if not frame_paths:
        return False, ["no strip frames available for take vision QC"], {"status": "fail"}

    t = unit.data.get("take") or {}
    start_rel = t.get("start")
    start_path = (project.root / start_rel) if start_rel else None
    face_visible = unit.data.get("face_visible", True) is not False
    notes_list = open_notes if open_notes is not None else preflight.open_director_notes(project, unit, checkpoint="C7")

    try:
        strip_im = _make_take_strip_image(frame_paths)
        imgs = []
        desc = []
        if start_path and start_path.is_file():
            imgs.append(_b64_image(Image.open(start_path), max_side=1024))
            desc.append("IMAGE 1 = approved C5 start still (reference for identity, costume, props, and lighting).")
        imgs.append(_b64_image(strip_im, max_side=1600))
        desc.append(f"IMAGE {len(imgs)} = 5 frames sampled across the video take at 0%, 25%, 50%, 75%, and 100%.")
        notes_txt = ""
        if notes_list:
            notes_txt = (
                "Director's open flags (MUST be resolved):\n"
                + "\n".join(f"- [{n.get('verdict')}] {n['note']}" for n in notes_list[-5:])
                + "\n"
            )
        prompt = (
            "You are Cooker's strict video take QC supervisor. Inspect all 5 frames in the strip carefully.\n"
            + "\n".join(desc) + "\n"
            + f"Take prompt: {' '.join(str(t.get('prompt') or '').split())[:500]}\n"
            + (f"Forbidden (negative): {' '.join(str(t.get('negative') or '').split())[:300]}\n" if t.get("negative") else "")
            + notes_txt
            + ("CRITICAL: Subject must stay BACK to camera — never turning to show a face.\n" if not face_visible else "")
            + "Fail if ANY frame has morphing/melting, warped/extra limbs or hands, broken props/set pieces, "
              "identity/costume drift from start still, forbidden camera movement (e.g. push-in/zoom/pan when static), "
              "or anything visibly off.\n"
            + "Return ONLY JSON with these exact keys:\n"
            '{"continuity_note": "compare 0%..100% to start still for identity, wardrobe, props, and lighting continuity", '
            '"continuity_ok": true/false, '
            '"motion_camera_note": "describe motion/focus/camera across 0%..100% vs prompt and negative", '
            '"motion_camera_ok": true/false, '
            '"anatomy_quality_note": "describe hands, limbs, legs, faces, and objects across all 5 frames", '
            '"anatomy_quality_ok": true/false, '
            '"defects": ["concise list of real visible defects; [] ONLY if genuinely clean"], '
            '"fit_to_show": true/false}'
        )
        parsed = vision.chat_json(cfg, prompt, imgs, keep_alive=keep_alive, urlopen=urllib.request.urlopen)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError, RuntimeError) as e:
        return None, [], {"error": str(e), "provider": cfg["provider"], "model": cfg["model"]}

    reasons: list[str] = []
    if parsed.get("continuity_ok") is not True:
        reasons.append(f"take continuity: {parsed.get('continuity_note') or 'drift/morph from start frame'}")
    if parsed.get("motion_camera_ok") is not True:
        reasons.append(f"take motion/camera: {parsed.get('motion_camera_note') or 'unwanted motion or missed beat'}")
    if parsed.get("anatomy_quality_ok") is not True:
        reasons.append(f"take anatomy/quality: {parsed.get('anatomy_quality_note') or 'anatomy or artefact defect'}")
    if parsed.get("fit_to_show") is not True:
        reasons.append("take general QC: marked not fit_to_show")
    defects = _clean_defects(parsed.get("defects"))
    for d in defects:
        reasons.append(f"take defect: {d}")

    passed = len(reasons) == 0
    details = {
        "status": "pass" if passed else "fail",
        "provider": cfg["provider"],
        "model": cfg["model"],
        "continuity_ok": parsed.get("continuity_ok"),
        "motion_camera_ok": parsed.get("motion_camera_ok"),
        "anatomy_quality_ok": parsed.get("anatomy_quality_ok"),
        "fit_to_show": parsed.get("fit_to_show"),
        "defects": defects,
    }
    return passed, reasons, details


def _vision_check(project, board: Path, candidate: Path, rules: list[str]) -> dict | None:
    """Backward-compatible single-image vision wrapper (fail closed)."""
    from .shots import Unit
    dummy = Unit(id=candidate.stem.split("_")[0], shot=candidate.stem.split("_")[0], scene="0",
                 route="i2v", folder=board.parent.parent, data={})
    passed, reasons, details = _vision_check_candidate(
        project, dummy, board, candidate, {"board_mad": 30.0}, rules, set()
    )
    if passed is None:
        return {
            "id": "vision_unavailable",
            "status": "fail",
            "objective": "vision present-gate vs board + taste rules",
            "evidence": [],
            "note": f"vision unavailable ({details.get('error', 'unavailable')}); failing closed",
            "blocks_present": True,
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


def _cast_look_ref_paths(p, unit) -> list[Path]:
    """Return cast reference plates for visual inspection (even when cast_ref: false omitted Picture 2)."""
    out: list[Path] = []
    face_visible = unit.data.get("face_visible", True) is not False
    costume = unit.data.get("costume", unit.parent.get("costume"))
    cast_cfg = p.config.get("cast") or {}
    for who in unit.cast:
        c = cast_cfg.get(who) or {}
        refs = c.get("references") or []
        picked = []
        if isinstance(refs, dict):
            if face_visible:
                key = unit.data.get("cast_ref") if isinstance(unit.data.get("cast_ref"), str) else costume
                val = refs.get(key) or refs.get(costume) or refs.get("default")
            else:
                key = unit.data.get("cast_ref") if isinstance(unit.data.get("cast_ref"), str) else "back"
                val = refs.get(key) or refs.get("back")
            if val:
                picked = [val] if isinstance(val, str) else list(val)
        elif refs:
            picked = [refs] if isinstance(refs, str) else list(refs)
        for r in picked:
            fp = p.root / r
            if fp.is_file() and fp not in out:
                out.append(fp)
    return out


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verdict_store_path(p, shot: str) -> Path:
    return p.root / ".media-cooker" / "reviews" / f"{shot}_agent_verdicts.json"


def _load_agent_verdicts(p, shot: str) -> dict:
    path = _verdict_store_path(p, shot)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_agent_verdicts(p, shot: str, data: dict) -> Path:
    path = _verdict_store_path(p, shot)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _inspect_dir(p, shot: str) -> Path:
    d = p.root / ".media-cooker" / "reviews" / "_inspect" / shot
    d.mkdir(parents=True, exist_ok=True)
    return d


def _build_still_inspection_packet(
    p,
    unit,
    board: Path,
    candidate: Path,
    *,
    state: str,
    preserve_id: Path | None,
    ref_path: Path | None,
    rules: list[str],
    open_notes: list[dict],
) -> dict:
    images = [
        {"role": "board", "path": p.rel(board), "abs_path": str(board.resolve())},
        {"role": "candidate", "path": p.rel(candidate), "abs_path": str(candidate.resolve())},
    ]
    has_preserve = False
    if preserve_id and preserve_id.is_file():
        p_block = _preserve_blocks(unit).get(state)
        p_color, p_tol = metaprompts.preserve_color(p, p_block, unit)
        crop = _make_preserve_crop(board, candidate, preserve_id, color=p_color, tol=p_tol)
        if crop is not None:
            crop_path = _inspect_dir(p, unit.shot) / f"{candidate.stem}_preserve_crop.png"
            crop.save(crop_path)
            images.append({"role": "preserve_crop", "path": p.rel(crop_path), "abs_path": str(crop_path.resolve())})
            has_preserve = True
    if ref_path and ref_path.is_file():
        images.append({"role": "still_ref", "path": p.rel(ref_path), "abs_path": str(ref_path.resolve())})
    cast_refs = _cast_look_ref_paths(p, unit)
    has_cast_ref = bool(unit.cast) and bool(cast_refs)
    if has_cast_ref:
        from PIL import Image
        try:
            with Image.open(board) as _bim:
                b_size = _bim.size
        except OSError:
            b_size = None
        sbox = _subject_box_px(unit, b_size, state) if b_size else None
        if sbox is not None:
            sstrip = _make_subject_compare_strip(board, candidate, cast_refs[0], sbox)
            strip_path = _inspect_dir(p, unit.shot) / f"{candidate.stem}_subject_compare.png"
            sstrip.save(strip_path)
            images.append({
                "role": "subject_compare",
                "path": p.rel(strip_path),
                "abs_path": str(strip_path.resolve()),
            })
            if unit.data.get("face_visible", True) is not False:
                fstrip = _make_face_compare_strip(board, candidate, cast_refs[0], sbox)
                fstrip_path = _inspect_dir(p, unit.shot) / f"{candidate.stem}_face_compare.png"
                fstrip.save(fstrip_path)
                images.append({
                    "role": "face_compare",
                    "path": p.rel(fstrip_path),
                    "abs_path": str(fstrip_path.resolve()),
                })
    for cref in cast_refs:
        if all(im["abs_path"] != str(cref.resolve()) for im in images):
            images.append({"role": "cast_ref_look", "path": p.rel(cref), "abs_path": str(cref.resolve())})

    still_checks = unit.data.get("still_checks") or []
    schema: dict = {
        "file": p.rel(candidate),
        "orientation_note": "<describe which way the subject faces>",
        "orientation_ok": True,
    }
    if has_cast_ref:
        schema["character_likeness_note"] = (
            "<MANDATORY 1:1 FACE CHECK: inspect face_compare (and subject_compare) side-by-side against LOCKED CAST REF; "
            "verify exact face/profile geometry, eyes/nose/lips, hair crop/length/texture (no unscripted curls/bangs), "
            "skin tone, and that it did NOT keep the 3D BOARD PROXY silhouette — FAIL if likeness drifts>"
        )
        schema["character_likeness_ok"] = True
        schema["costume_match_note"] = (
            "<compare CANDIDATE garment directly against LOCKED CAST REF: neckline, sleeve length/roll, fabric weave/drape, "
            "back yoke/pleats, hem cut, and trousers>"
        )
        schema["costume_match_ok"] = True
    schema.update({
        "costume_props_note": "<describe props/set dressing and background architecture vs shot rules>",
        "costume_props_ok": True,
        "photoreal_note": "<does it read as a live-action 35mm film still vs CG/plastic render?>",
        "photoreal_ok": True,
        "anatomy_note": "<describe hands, fingers, limbs, legs, feet, posture, and figure count>",
        "anatomy_ok": True,
        "face_subject_note": "<describe faces (if visible), skin/hair/cloth realism, and any prop anomalies>",
        "face_subject_ok": True,
        "artifacts_note": "<describe props, perspective, frames, seams, or any defects/artefacts>",
        "objects_artifacts_ok": True,
        "defects": [],
        "fit_to_show": True,
    })
    if has_preserve or bool(_preserve_blocks(unit)):
        schema["preserve_seam_note"] = "<inspect framed wall print/crop for seams, double frame, or corruption>"
        schema["preserve_seam_ok"] = True
    if open_notes:
        schema["director_notes_note"] = "<verify every open director flag is resolved>"
        schema["director_notes_ok"] = True
    if still_checks:
        schema["checks"] = [
            {"ask": c["ask"], "answer": bool(c.get("expect", True)), "note": "<literal observation>"}
            for c in still_checks
        ]

    return {
        "file": p.rel(candidate),
        "abs_path": str(candidate.resolve()),
        "sha256": _file_sha256(candidate),
        "stage": "C5",
        "unit": unit.id,
        "state": state,
        "face_visible": unit.data.get("face_visible", True) is not False,
        "scene_context": _scene_context(unit, state),
        "project_rubric_notes": metaprompts.vision_rubric_notes(p, unit),
        "shot_rules": rules[:10],
        "open_director_notes": open_notes[-5:],
        "still_checks": still_checks,
        "images": images,
        "required_schema": schema,
    }


def _build_take_inspection_packet(p, unit, entry: dict, *, open_notes: list[dict]) -> dict:
    cand = p.root / entry["file"]
    t = unit.data.get("take") or {}
    start_rel = t.get("start")
    start_path = (p.root / start_rel) if start_rel else None
    images = []
    if start_path and start_path.is_file():
        images.append({"role": "take_start", "path": p.rel(start_path), "abs_path": str(start_path.resolve())})
    base_frames = [Path(f) for f in (entry.get("_strip_frames") or []) if Path(f).is_file()]
    frame_paths = _take_inspect_frames(p, unit, cand, base_frames)
    if frame_paths:
        strip_im = _make_take_strip_image(frame_paths)
        strip_path = _inspect_dir(p, unit.shot) / f"{cand.stem}_strip.png"
        strip_im.save(strip_path)
        images.append({"role": "take_strip", "path": p.rel(strip_path), "abs_path": str(strip_path.resolve())})
        mid_fp = frame_paths[len(frame_paths) // 2]
        end_fp = frame_paths[-1]
        for role, fp in (("take_frame_mid", mid_fp), ("take_frame_end", end_fp)):
            if fp.is_file() and all(im["abs_path"] != str(fp.resolve()) for im in images):
                images.append({"role": role, "path": p.rel(fp), "abs_path": str(fp.resolve())})
    for cref in _cast_look_ref_paths(p, unit):
        if all(im["abs_path"] != str(cref.resolve()) for im in images):
            images.append({"role": "cast_ref_look", "path": p.rel(cref), "abs_path": str(cref.resolve())})
    return {
        "file": entry["file"],
        "abs_path": str(cand.resolve()),
        "sha256": _file_sha256(cand),
        "stage": "C7",
        "unit": unit.id,
        "face_visible": unit.data.get("face_visible", True) is not False,
        "take_prompt": " ".join(str(t.get("prompt") or "").split())[:500],
        "take_negative": " ".join(str(t.get("negative") or "").split())[:300],
        "open_director_notes": open_notes[-5:],
        "images": images,
        "required_schema": {
            "file": entry["file"],
            "continuity_note": "<compare 0%..100% strip to start still for identity, wardrobe, props, lighting>",
            "continuity_ok": True,
            "motion_camera_note": "<describe motion, focus, and camera stability vs prompt and negative>",
            "motion_camera_ok": True,
            "anatomy_quality_note": "<describe hands, limbs, faces, and objects across all 5 frames>",
            "anatomy_quality_ok": True,
            "defects": [],
            "fit_to_show": True,
        },
    }


def _evaluate_agent_still_verdict(
    verdict: dict,
    unit,
    *,
    has_preserve: bool,
    has_open_notes: bool,
    has_cast_ref: bool = False,
    themes: set[str],
    by: str,
    model: str,
    p=None,
    state: str | None = None,
) -> tuple[bool, list[str], dict]:
    """Apply the EXACT same fail-closed rubric to an agent-submitted still verdict."""
    face_visible = unit.data.get("face_visible", True) is not False
    check_orientation = (not face_visible) or ("back" in themes) or bool(unit.cast)
    check_preserve = has_preserve or ("plate" in themes and not (p is not None and _plate_absent_in_id_passes(p, unit, state))) or bool(_preserve_blocks(unit))
    reasons: list[str] = []

    if check_orientation and verdict.get("orientation_ok") is not True:
        reasons.append(f"vision orientation: {verdict.get('orientation_note') or 'wrong or unverified orientation'}")
    if has_cast_ref and verdict.get("character_likeness_ok") is not True:
        reasons.append(
            f"vision likeness: {verdict.get('character_likeness_note') or 'character silhouette/profile does not match locked cast ref'}"
        )
    if has_cast_ref and verdict.get("costume_match_ok") is not True:
        reasons.append(
            f"vision costume: {verdict.get('costume_match_note') or 'costume cut/sleeves/fabric do not match locked cast ref'}"
        )
    if verdict.get("costume_props_ok") is not True:
        reasons.append(f"vision costume/props: {verdict.get('costume_props_note') or 'prop/costume defect'}")
    if check_preserve and verdict.get("preserve_seam_ok") is not True:
        reasons.append(f"vision preserve/seam: {verdict.get('preserve_seam_note') or 'floating/corrupted print'}")
    if verdict.get("photoreal_ok") is not True:
        reasons.append(f"vision photoreal: {verdict.get('photoreal_note') or 'still reads as 3D/plastic'}")
    if has_open_notes and verdict.get("director_notes_ok") is not True:
        reasons.append(f"vision director flag: {verdict.get('director_notes_note') or 'open director objection unresolved'}")
    if verdict.get("anatomy_ok") is not True:
        reasons.append(f"vision anatomy: {verdict.get('anatomy_note') or 'anatomy/limb/proportion defect'}")
    if verdict.get("face_subject_ok") is not True:
        reasons.append(f"vision face/subject: {verdict.get('face_subject_note') or 'face/skin/subject defect'}")
    if verdict.get("objects_artifacts_ok") is not True:
        reasons.append(f"vision artefacts: {verdict.get('artifacts_note') or verdict.get('objects_artifacts_note') or 'garbled object or visual artefact'}")
    if verdict.get("fit_to_show") is not True:
        reasons.append("vision general QC: marked not fit_to_show")

    defects = _clean_defects(verdict.get("defects")) + _clean_defects(verdict.get("general_defects"))
    seen_d = []
    for d in defects:
        if d not in seen_d:
            seen_d.append(d)
            reasons.append(f"vision defect: {d}")

    still_checks = unit.data.get("still_checks") or []
    submitted_checks = verdict.get("checks") or []
    by_ask = {
        str(c.get("ask") or "").strip(): c
        for c in submitted_checks
        if isinstance(c, dict) and c.get("ask")
    }
    answers = []
    for idx, check in enumerate(still_checks):
        ask = str(check["ask"]).strip()
        sub = by_ask.get(ask)
        if sub is None and idx < len(submitted_checks) and isinstance(submitted_checks[idx], dict):
            sub = submitted_checks[idx]
        ans = sub.get("answer") if isinstance(sub, dict) else None
        note = str((sub or {}).get("note") or "")[:200]
        answers.append({"ask": ask, "answer": ans if isinstance(ans, bool) else None, "note": note})
        if not isinstance(ans, bool):
            reasons.append(f"vision check unanswered (fail closed): {ask}")
        elif ans != bool(check.get("expect", True)):
            reasons.append(f"vision check: {ask} -> {ans} ({note})")

    passed = len(reasons) == 0
    details = {
        "status": "pass" if passed else "fail",
        "provider": "agent",
        "model": model,
        "by": by,
        "orientation_ok": verdict.get("orientation_ok"),
        "character_likeness_ok": verdict.get("character_likeness_ok") if has_cast_ref else None,
        "costume_match_ok": verdict.get("costume_match_ok") if has_cast_ref else None,
        "costume_props_ok": verdict.get("costume_props_ok"),
        "preserve_seam_ok": verdict.get("preserve_seam_ok") if check_preserve else None,
        "photoreal_ok": verdict.get("photoreal_ok"),
        "director_notes_ok": verdict.get("director_notes_ok") if has_open_notes else None,
        "anatomy_ok": verdict.get("anatomy_ok"),
        "face_subject_ok": verdict.get("face_subject_ok"),
        "objects_artifacts_ok": verdict.get("objects_artifacts_ok"),
        "fit_to_show": verdict.get("fit_to_show"),
        "prescription": str(verdict.get("prescription") or "").strip()[:300] or None,
        "checks": answers,
        "defects": seen_d,
        "notes": {
            k: str(verdict.get(k) or "")[:300]
            for k in ("orientation_note", "character_likeness_note", "costume_match_note", "costume_props_note",
                      "preserve_seam_note", "photoreal_note", "director_notes_note", "anatomy_note",
                      "face_subject_note", "artifacts_note")
            if verdict.get(k)
        },
    }
    return passed, reasons, details


def _evaluate_agent_take_verdict(verdict: dict, *, by: str, model: str) -> tuple[bool, list[str], dict]:
    reasons: list[str] = []
    if verdict.get("continuity_ok") is not True:
        reasons.append(f"take continuity: {verdict.get('continuity_note') or 'drift/morph from start frame'}")
    if verdict.get("motion_camera_ok") is not True:
        reasons.append(f"take motion/camera: {verdict.get('motion_camera_note') or 'unwanted motion or missed beat'}")
    if verdict.get("anatomy_quality_ok") is not True:
        reasons.append(f"take anatomy/quality: {verdict.get('anatomy_quality_note') or 'anatomy or artefact defect'}")
    if verdict.get("fit_to_show") is not True:
        reasons.append("take general QC: marked not fit_to_show")
    defects = _clean_defects(verdict.get("defects"))
    for d in defects:
        reasons.append(f"take defect: {d}")
    passed = len(reasons) == 0
    details = {
        "status": "pass" if passed else "fail",
        "provider": "agent",
        "model": model,
        "by": by,
        "continuity_ok": verdict.get("continuity_ok"),
        "motion_camera_ok": verdict.get("motion_camera_ok"),
        "anatomy_quality_ok": verdict.get("anatomy_quality_ok"),
        "fit_to_show": verdict.get("fit_to_show"),
        "prescription": str(verdict.get("prescription") or "").strip()[:300] or None,
        "defects": defects,
        "notes": {
            k: str(verdict.get(k) or "")[:300]
            for k in ("continuity_note", "motion_camera_note", "anatomy_quality_note")
            if verdict.get(k)
        },
    }
    return passed, reasons, details


def _validate_agent_verdict_payload(
    verdict: dict, unit, stage: str, *, has_preserve: bool, has_open_notes: bool, has_cast_ref: bool = False
) -> None:
    """Reject incomplete or rubber-stamped agent verdicts before recording."""
    if not isinstance(verdict, dict):
        raise ValueError("each verdict must be a JSON object")
    if stage == "C7":
        req_bools = ("continuity_ok", "motion_camera_ok", "anatomy_quality_ok", "fit_to_show")
        req_notes = ("continuity_note", "motion_camera_note", "anatomy_quality_note")
    else:
        req_bools = [
            "orientation_ok", "costume_props_ok", "photoreal_ok",
            "anatomy_ok", "face_subject_ok", "objects_artifacts_ok", "fit_to_show",
        ]
        req_notes = ["orientation_note", "costume_props_note", "anatomy_note", "artifacts_note"]
        if has_cast_ref:
            req_bools.extend(["character_likeness_ok", "costume_match_ok"])
            req_notes.extend(["character_likeness_note", "costume_match_note"])
        if has_preserve:
            req_bools.append("preserve_seam_ok")
        if has_open_notes:
            req_bools.append("director_notes_ok")

    for k in req_bools:
        if not isinstance(verdict.get(k), bool):
            raise ValueError(f"verdict for {verdict.get('file')} missing boolean field {k!r}")
    for k in req_notes:
        val = str(verdict.get(k) or (verdict.get("objects_artifacts_note") if k == "artifacts_note" else "") or "").strip()
        if len(val) < 10:
            raise ValueError(
                f"verdict for {verdict.get('file')} requires a literal observation (>=10 chars) in {k!r}; "
                "empty/rubber-stamp verdicts are rejected"
            )
    if "defects" in verdict and not isinstance(verdict["defects"], list):
        raise ValueError(f"verdict for {verdict.get('file')}: 'defects' must be a list of strings")
    if stage != "C7":
        still_checks = unit.data.get("still_checks") or []
        if still_checks:
            subs = verdict.get("checks")
            if not isinstance(subs, list) or len(subs) < len(still_checks):
                raise ValueError(
                    f"verdict for {verdict.get('file')} must answer all {len(still_checks)} still_checks items"
                )
            for idx, item in enumerate(subs[:len(still_checks)]):
                if not isinstance(item, dict) or not isinstance(item.get("answer"), bool):
                    raise ValueError(f"verdict checks[{idx}] must include boolean 'answer'")
                if len(str(item.get("note") or "").strip()) < 5:
                    raise ValueError(f"verdict checks[{idx}] must include a non-empty 'note' describing what you saw")


def _present_findings(
    p,
    units,
    memory: list[dict],
    *,
    stage: str,
    require_vision: bool,
    only_files: list | None = None,
    provider: str | None = None,
    model: str | None = None,
    caller: str | None = None,
    agent_vision: bool | None = None,
) -> tuple[list[dict], list[dict], str | None, list[dict]]:
    findings: list[dict] = []
    candidates: list[dict] = []
    agent_requests: list[dict] = []
    themes = _taste_themes(memory, project=p, shot=(units[0].shot if units else None))
    taste_hint = _fix_hint_from_taste(memory, project=p)
    hint = None
    card_rules = [m["text"] for m in memory if m.get("source") == "card" and m.get("field", "").startswith(("still.", "face_visible"))]
    dir_rules = [m["text"] for m in memory if m.get("source") == "decisions" and m.get("verdict") in ("note", "rejected")][-6:]
    rules = (card_rules + dir_rules)[:10]

    vcfg = None
    vcfg_err = None
    if require_vision:
        try:
            vcfg = _resolve_vision_cfg(p, provider=provider, model=model, caller=caller, agent_vision=agent_vision)
        except Exception as e:
            vcfg_err = str(e)

    has_mp4 = bool(only_files and any(Path(f).suffix.lower() == ".mp4" for f in only_files))
    is_takes = (stage == "C7") or has_mp4
    stored_verdicts = _load_agent_verdicts(p, units[0].shot) if (vcfg and vcfg.get("provider") == "agent") else {}

    for u in units:
        if not is_takes:
            findings.extend(_check_locked_refs(p, u))
            findings.extend(_check_taste_card(u, themes, project=p))
            findings.extend(_check_preserve_source(p, u, themes))
        mine = None
        if only_files is not None:
            mine = [f for f in only_files if u.owns(str(p.rel(Path(f))))]
        if is_takes:
            f, per = _check_takes_present(p, u, themes, only_files=mine, require_vision=require_vision)
        else:
            f, per = _check_candidates_present(p, u, themes, only_files=mine, require_vision=require_vision)
        findings.extend(f)
        for e in per:
            e["unit"] = u.id

        survivors = [c for c in per if c.get("status") != "fail"]
        if require_vision and survivors:
            if vcfg is None:
                err_msg = vcfg_err or "no reviewer/ollama vision model configured"
                for entry in survivors:
                    entry["status"] = "fail"
                    entry["issues"].append(f"vision gate unavailable ({err_msg}); failing closed")
                findings.append({
                    "id": "vision_unavailable",
                    "status": "fail",
                    "objective": "vision present-gate is required (fail closed)",
                    "evidence": [e["file"] for e in survivors],
                    "note": f"vision unavailable ({err_msg}); holding batch rather than passing unverified media",
                    "blocks_present": True,
                    "fix_hint": _fix_hint_from_candidates(per, u, themes),
                })
            elif vcfg.get("provider") == "agent":
                pres_blocks = _preserve_blocks(u)
                open_notes = preflight.open_director_notes(p, u, checkpoint="C7" if is_takes else "C5")
                v_passed, v_failed, v_awaiting = [], [], []
                for entry in survivors:
                    rel = entry["file"]
                    path = p.root / rel
                    if not path.is_file():
                        entry["status"] = "fail"
                        entry["issues"].append("missing candidate file for vision QC")
                        v_failed.append((rel, "missing candidate file"))
                        continue
                    sha = _file_sha256(path)
                    rec = stored_verdicts.get(rel)
                    st = entry.get("state") or "start"
                    pb = pres_blocks.get(st) or (next(iter(pres_blocks.values()), None) if len(pres_blocks) == 1 else None)
                    pres_id = (p.root / pb["id"]) if (pb and pb.get("id")) else None
                    if isinstance(rec, dict) and rec.get("sha256") == sha and isinstance(rec.get("verdict"), dict):
                        v_by = str(rec.get("by") or caller or "agent")
                        v_model = str(rec.get("model") or vcfg.get("model") or "steering-agent")
                        if is_takes:
                            passed, reasons, details = _evaluate_agent_take_verdict(
                                rec["verdict"], by=v_by, model=v_model
                            )
                        else:
                            passed, reasons, details = _evaluate_agent_still_verdict(
                                rec["verdict"], u,
                                has_preserve=bool(pres_id and pres_id.is_file()),
                                has_open_notes=bool(open_notes),
                                has_cast_ref=_has_cast_ref_check(p, u),
                                themes=themes,
                                by=v_by,
                                model=v_model,
                                p=p,
                                state=entry.get("state"),
                            )
                        entry["vision"] = details
                        if passed:
                            entry["status"] = "pass"
                            v_passed.append(rel)
                        else:
                            entry["status"] = "fail"
                            entry["issues"].extend(reasons)
                            v_failed.append((rel, "; ".join(reasons)))
                    else:
                        entry["status"] = "awaiting_agent_review"
                        v_awaiting.append(rel)
                        if is_takes:
                            pkt = _build_take_inspection_packet(p, u, entry, open_notes=open_notes)
                        else:
                            board = u.folder / "blocking" / f"{u.id}_{st}_preview.png"
                            if not board.is_file():
                                board = u.folder / "blocking" / f"{u.id}_start_preview.png"
                            if not board.is_file():
                                entry["status"] = "fail"
                                entry["issues"].append("missing board preview for agent vision QC")
                                v_awaiting.pop()
                                v_failed.append((rel, "missing board preview"))
                                continue
                            ref_path = _first_ref_path(p, u, st)
                            pkt = _build_still_inspection_packet(
                                p, u, board, path,
                                state=st,
                                preserve_id=pres_id,
                                ref_path=ref_path,
                                rules=rules,
                                open_notes=open_notes,
                            )
                        agent_requests.append(pkt)

                if v_awaiting:
                    findings.append({
                        "id": "agent_review_required",
                        "status": "unsure",
                        "objective": "steering vision-capable agent must inspect candidates at full resolution and submit structured verdict",
                        "evidence": v_awaiting,
                        "note": (
                            f"{len(v_awaiting)} candidate(s) awaiting steering-agent vision review "
                            f"({vcfg['model']}); inspect images in agent_review_requests and run "
                            f"`cooker review {u.shot} --verdict <json|file>` (or MCP `review_inspect` -> `review_verdict`)"
                        ),
                        "blocks_present": True,
                        "vision_raw": "awaiting_agent_review",
                    })
                elif v_passed:
                    findings.append({
                        "id": "vision_present",
                        "status": "unsure",
                        "objective": "vision QC checklist + general defect audit",
                        "evidence": v_passed,
                        "note": (
                            f"{len(v_passed)} candidate(s) cleared steering-agent vision ({vcfg['model']})"
                            + (f"; {len(v_failed)} failed" if v_failed else "")
                        ),
                        "blocks_present": False,
                        "vision_raw": "pass",
                    })
                elif v_failed:
                    summary = "; ".join(f"{Path(fn).name}: {why}" for fn, why in v_failed)[:500]
                    findings.append({
                        "id": "vision_present",
                        "status": "fail",
                        "objective": "vision QC checklist + general defect audit",
                        "evidence": [fn for fn, _ in v_failed],
                        "note": summary,
                        "blocks_present": True,
                        "vision_raw": "fail",
                        "fix_hint": _fix_hint_from_candidates(per, u, themes),
                    })
                    hint = _fix_hint_from_candidates(per, u, themes) or summary
            else:
                pres_blocks = _preserve_blocks(u)
                open_notes = preflight.open_director_notes(p, u, checkpoint="C7" if is_takes else "C5")
                v_passed, v_failed, v_errors = [], [], []
                backend_down_err = None
                for idx, entry in enumerate(survivors):
                    if backend_down_err is not None:
                        entry["status"] = "fail"
                        entry["issues"].append(f"vision error ({backend_down_err}); failing closed")
                        v_errors.append(backend_down_err)
                        continue
                    ka: str | int = 0 if idx == len(survivors) - 1 else "30s"
                    if is_takes:
                        passed, reasons, details = _vision_check_take(
                            p, u, entry, keep_alive=ka, vcfg=vcfg, open_notes=open_notes
                        )
                    else:
                        st = entry.get("state") or "start"
                        board = u.folder / "blocking" / f"{u.id}_{st}_preview.png"
                        if not board.is_file():
                            board = u.folder / "blocking" / f"{u.id}_start_preview.png"
                        path = p.root / entry["file"]
                        if not (board.is_file() and path.is_file()):
                            entry["status"] = "fail"
                            entry["issues"].append("missing board or candidate file for vision QC")
                            v_failed.append((entry["file"], "missing board or candidate file"))
                            continue
                        pb = pres_blocks.get(st) or (next(iter(pres_blocks.values()), None) if len(pres_blocks) == 1 else None)
                        pres_id = (p.root / pb["id"]) if (pb and pb.get("id")) else None
                        ref_path = _first_ref_path(p, u, st)
                        passed, reasons, details = _vision_check_candidate(
                            p, u, board, path, entry, rules, themes,
                            preserve_id=pres_id, ref_path=ref_path, keep_alive=ka, vcfg=vcfg, open_notes=open_notes,
                        )
                    if passed is None:
                        err = details.get("error", "unavailable")
                        v_errors.append(err)
                        entry["status"] = "fail"
                        entry["issues"].append(f"vision error ({err}); failing closed")
                        entry["vision"] = {"status": "error", "error": err,
                                           "provider": vcfg["provider"], "model": vcfg["model"]}
                        if any(tok in err.lower() for tok in ("missing api key", "connection refused", "nodename", "name or service")):
                            backend_down_err = err
                        continue
                    entry["vision"] = details
                    if passed:
                        entry["status"] = "pass"
                        v_passed.append(entry["file"])
                    else:
                        entry["status"] = "fail"
                        entry["issues"].extend(reasons)
                        v_failed.append((entry["file"], "; ".join(reasons)))

                # Safety invariant: no candidate may ever remain "unverified"
                for entry in per:
                    if entry.get("status") == "unverified":
                        entry["status"] = "fail"
                        entry["issues"].append("unverified by vision gate; failing closed")

                if v_errors and not v_passed and not v_failed:
                    findings.append({
                        "id": "vision_unavailable",
                        "status": "fail",
                        "objective": "vision present-gate is required (fail closed)",
                        "evidence": [e["file"] for e in survivors],
                        "note": f"vision failed ({v_errors[0]}); holding batch rather than passing unverified media",
                        "blocks_present": True,
                        "fix_hint": _fix_hint_from_candidates(per, u, themes),
                    })
                elif v_passed:
                    findings.append({
                        "id": "vision_present",
                        "status": "unsure",  # vision never hard-approves taste
                        "objective": "vision QC checklist + general defect audit",
                        "evidence": v_passed,
                        "note": (
                            f"{len(v_passed)} candidate(s) cleared vision ({vcfg['provider']}/{vcfg['model']})"
                            + (f"; {len(v_failed)} failed" if v_failed else "")
                            + (f"; {len(v_errors)} errored" if v_errors else "")
                        ),
                        "blocks_present": False,
                        "vision_raw": "pass",
                    })
                else:
                    parts = [f"{Path(fn).name}: {why}" for fn, why in v_failed]
                    if v_errors:
                        parts.append(f"vision errors: {v_errors[0]}")
                    summary = "; ".join(parts)[:500]
                    findings.append({
                        "id": "vision_present",
                        "status": "fail",
                        "objective": "vision QC checklist + general defect audit",
                        "evidence": [fn for fn, _ in v_failed] or [e["file"] for e in survivors],
                        "note": summary,
                        "blocks_present": True,
                        "vision_raw": "fail",
                        "fix_hint": _fix_hint_from_candidates(per, u, themes),
                    })
                    hint = _fix_hint_from_candidates(per, u, themes) or summary

        # Strip internal keys before returning report
        for e in per:
            e.pop("_strip_frames", None)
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
    return findings, candidates, hint or taste_hint, agent_requests


def quarantine_failed(project, report: dict) -> list[str]:
    """Move failing candidates from stills/ or takes/ into _failed_gate/ beside them."""
    moved = []
    for cand in report.get("candidates") or []:
        if cand.get("status") != "fail" or not cand.get("file"):
            continue
        src = project.root / cand["file"]
        if src.is_file() and src.parent.name in ("stills", "takes"):
            dst_dir = src.parent / "_failed_gate"
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / src.name
            src.replace(dst)
            moved.append(project.rel(dst))
    return moved


def run(
    p,
    shot: str,
    *,
    present: bool = False,
    vision: bool | None = None,
    only_files: list | None = None,
    provider: str | None = None,
    model: str | None = None,
    quarantine: bool = False,
    caller: str | None = None,
    agent_vision: bool | None = None,
) -> dict:
    """Check one shot. status is pass | fail | unsure. Never writes decisions.log approvals.

    present=True runs the fail-closed pre-present gate (provenance + heuristics + vision) and sets may_present.
    vision=None (default) or True REQUIRES vision and fails closed if unavailable/errored.
    vision=False is an explicit heuristics-only override (stamped vision_bypassed=True).
    """
    units = [u for u in shots.load(p) if shot in (u.id, u.shot)]
    if not units:
        raise LookupError(f"no shot or unit {shot}")
    records = decisions.read(p)
    stage = (
        "C5"
        if any(_unit_state_map(p, u, records).get("C5", gates.state(p, "C5", u, records=records)).status != "approved"
               for u in units)
        else "C7"
    )
    if only_files and any(Path(f).suffix.lower() == ".mp4" for f in only_files):
        stage = "C7"
    elif only_files and any(Path(f).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} for f in only_files):
        stage = "C5"
    memory = taste_memory(p, units[0].shot)
    themes = _taste_themes(memory, project=p, shot=(units[0].shot if units else None))
    findings: list[dict] = []
    objectives = []
    for u in units:
        objs = objectives_for(u)
        for n in preflight.open_director_notes(p, u)[-8:]:
            objs.append(f"[taste] {n['note'][:200]}")
        objectives.append({"unit": u.id, "objectives": objs})
        findings.extend(_check_void(p, u, only_files=only_files, stage=stage))
        findings.extend(_check_files(p, u, records))
        findings.extend(_check_stated(p, u, objs))

    candidates: list[dict] = []
    agent_requests: list[dict] = []
    fix_hint = _fix_hint_from_taste(memory, project=p)
    require_vision = (vision is not False)
    if present:
        pf, candidates, hint, agent_requests = _present_findings(
            p, units, memory,
            stage=stage,
            require_vision=require_vision,
            only_files=only_files,
            provider=provider,
            model=model,
            caller=caller,
            agent_vision=agent_vision,
        )
        findings.extend(pf)
        fix_hint = hint or fix_hint

    statuses = {f["status"] for f in findings}
    if "fail" in statuses:
        overall = "fail"
    elif "unsure" in statuses:
        overall = "unsure"
    else:
        overall = "pass"

    awaiting_agent = any(c.get("status") == "awaiting_agent_review" for c in candidates)
    blocks = any(f.get("blocks_present") for f in findings if f.get("status") == "fail") or awaiting_agent
    may_present = not blocks
    if present and candidates and not any(c.get("status") == "pass" for c in candidates):
        may_present = False

    if present and awaiting_agent:
        action = "inspect_required"
        fix_hint = None
    elif present and may_present:
        action = "present"
        fix_hint = None
    elif present:
        action = "hold"
    else:
        action = "review"

    note = (
        "Reviewer never records approved/rejected. "
        + ("Steering-agent vision review required: inspect every image in agent_review_requests at full resolution "
           "and submit a structured verdict via `cooker review <shot> --verdict <json|file>` (or MCP `review_verdict`). "
           if awaiting_agent else "")
        + ("Present gate fails closed: do not show the sheet when may_present is false; diagnose root cause, "
           "apply fix_hint, and verify on 1 seed via cooker stills/takes — never paste-patch candidates. "
           if (present and not awaiting_agent) else "")
        + "On may_present true, still inspect every passing candidate at full resolution yourself before showing "
          "the director — pass is a floor, not approval."
    )

    vcfg_active = None
    try:
        vcfg_active = _resolve_vision_cfg(p, provider=provider, model=model, caller=caller, agent_vision=agent_vision)
    except Exception:
        vcfg_active = None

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
        "vision_config": ({"provider": vcfg_active["provider"], "model": vcfg_active["model"]} if vcfg_active else None),
    }
    if present:
        out["candidates"] = candidates
        out["present"] = True
        out["vision_bypassed"] = not require_vision
        out["show"] = [c["file"] for c in candidates if c.get("status") == "pass"] if may_present else []
        if agent_requests:
            out["agent_review_requests"] = agent_requests
        if quarantine:
            moved = quarantine_failed(p, out)
            if moved:
                out["quarantined"] = moved
    return out


def _resolve_verdict_candidate(p, units, spec: str) -> Path | None:
    s = str(spec or "").strip()
    if not s:
        return None
    raw = Path(s)
    cand = raw if raw.is_absolute() else (p.root / raw)
    if cand.is_file():
        return cand
    m = re.fullmatch(r"s?(\d+)", s, re.I)
    for u in units:
        for sub, ext in (("stills", ".png"), ("takes", ".mp4")):
            d = u.folder / sub
            if not d.is_dir():
                continue
            direct = d / s
            if direct.is_file():
                return direct
            if m:
                seed = m.group(1)
                hits = sorted(d.glob(f"{u.id}_*_s{seed}{ext}")) + sorted(d.glob(f"{u.id}_s{seed}{ext}"))
                if hits:
                    return hits[-1]
    return None


def _expand_compact_hold_verdict(
    item: dict,
    unit,
    stage: str,
    *,
    has_preserve: bool,
    has_open_notes: bool,
    has_cast_ref: bool,
) -> dict:
    """Expand a compact fail-closed hold (`{file, hold: true, defects: [...]}`) without forcing 90-line JSON."""
    raw_defects = item.get("defects")
    if isinstance(raw_defects, str):
        defects = [raw_defects.strip()] if raw_defects.strip() else []
    elif isinstance(raw_defects, list):
        defects = [str(d).strip() for d in raw_defects if str(d).strip()]
    else:
        defects = []
    if not defects and item.get("defect"):
        defects = [str(item["defect"]).strip()]
    note = str(item.get("note") or "; ".join(defects)).strip()
    if not defects and note:
        defects = [note]
    if not defects or len(note) < 10:
        raise ValueError(
            f"compact hold verdict for {item.get('file')} requires at least one concrete defect (>=10 chars)"
        )
    summary_note = f"Held fail-closed: {note}"
    out = dict(item)
    out["defects"] = defects
    out["fit_to_show"] = False
    if stage == "C7":
        for b in ("continuity_ok", "motion_camera_ok", "anatomy_quality_ok"):
            out.setdefault(b, False)
        for n in ("continuity_note", "motion_camera_note", "anatomy_quality_note"):
            if len(str(out.get(n) or "").strip()) < 10:
                out[n] = summary_note
        return out
    for b in ("orientation_ok", "photoreal_ok", "anatomy_ok", "face_subject_ok"):
        out.setdefault(b, True)
    out.setdefault("costume_props_ok", False)
    out.setdefault("objects_artifacts_ok", False)
    for n in ("orientation_note", "costume_props_note", "anatomy_note", "artifacts_note"):
        if len(str(out.get(n) or "").strip()) < 10:
            out[n] = summary_note
    if has_cast_ref:
        out.setdefault("character_likeness_ok", True)
        out.setdefault("costume_match_ok", True)
        for n in ("character_likeness_note", "costume_match_note"):
            if len(str(out.get(n) or "").strip()) < 10:
                out[n] = summary_note
    if has_preserve:
        out.setdefault("preserve_seam_ok", True)
        if len(str(out.get("preserve_seam_note") or "").strip()) < 10:
            out["preserve_seam_note"] = summary_note
    if has_open_notes:
        out.setdefault("director_notes_ok", False)
        if len(str(out.get("director_notes_note") or "").strip()) < 10:
            out["director_notes_note"] = summary_note
    still_checks = unit.data.get("still_checks") or []
    if still_checks and not isinstance(out.get("checks"), list):
        out["checks"] = [
            {
                "ask": str(chk.get("ask") or ""),
                "answer": bool(chk.get("expect", True)),
                "note": summary_note[:160],
            }
            for chk in still_checks
        ]
    return out


def _is_independent_critic_actor(by: str) -> bool:
    """Return True if actor is an independent critic/reviewer or direct human director."""
    low = (by or "").strip().lower()
    return (
        low.startswith("agent:critic")
        or low.startswith("agent:reviewer")
        or low.startswith("critic")
        or low.startswith("reviewer")
        or low.startswith("director")
    )


def _enforce_independent_critic(p, rel: str, by: str, item: dict) -> None:
    """Hard-block self-review bias: passing verdicts (fit_to_show=True) MUST come from an independent Critic.

    Compact holds (`hold=True`) and explicit fails (`fit_to_show=False`) remain allowed by any actor
    because quarantining a bad candidate is fail-closed.
    """
    if item.get("hold") is True or item.get("fit_to_show") is not True:
        return
    actor = (by or "").strip()
    producer = guards.producer_of(p, rel)
    if not _is_independent_critic_actor(actor):
        raise ValueError(
            f"Self-review forbidden: passing verdict (fit_to_show=true) for {rel} cannot be submitted by "
            f"steering/producer actor {actor!r}. Spawn an independent read-only Critic subagent "
            f"(see skills/cooker-critic/SKILL.md) and submit with by='agent:critic:<id>', or route vision "
            f"to an independent API/local reviewer. Compact holds (hold=true) remain allowed by any actor."
        )
    if producer and not actor.lower().startswith("director") and actor.lower() == producer.strip().lower():
        raise ValueError(
            f"Self-review forbidden: verdict actor {actor!r} matches candidate producer {producer!r} for {rel}. "
            f"Use a distinct independent Critic (by='agent:critic:<id>')."
        )


def submit_verdict(
    p,
    shot: str,
    payload,
    *,
    by: str = "agent",
    model: str | None = None,
    finalize: bool = True,
) -> dict:
    """Record a steering vision-capable agent's structured verdict(s) and re-run the present gate.

    Rejects missing booleans or rubber-stamped empty observation notes. Binds each verdict to the
    candidate's SHA-256 hash so any later modification invalidates it.
    """
    units = [u for u in shots.load(p) if shot in (u.id, u.shot)]
    if not units:
        raise LookupError(f"no shot or unit {shot}")
    shot_id = units[0].shot
    if isinstance(payload, dict) and "candidates" in payload and isinstance(payload["candidates"], list):
        items = payload["candidates"]
    elif isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = [payload]
    else:
        raise ValueError("verdict payload must be a JSON object or list of objects")
    if not items:
        raise ValueError("verdict payload contains no candidates")

    store = _load_agent_verdicts(p, shot_id)
    vcfg = _resolve_vision_cfg(p, provider="agent", model=model, caller=by, agent_vision=True)
    eff_model = model or (vcfg.get("model") if vcfg else None) or "steering-agent"
    submitted_files: list[Path] = []
    stage_seen: str | None = None

    for raw_item in items:
        if not isinstance(raw_item, dict) or not raw_item.get("file"):
            raise ValueError("each verdict must specify 'file' (seed shorthand like 's105' or candidate path)")
        item = dict(raw_item)
        cand = _resolve_verdict_candidate(p, units, str(item["file"]))
        if cand is None or not cand.is_file():
            raise FileNotFoundError(f"verdict candidate not found on disk: {item['file']}")
        rel = p.rel(cand)
        item["file"] = rel
        owner = next((u for u in units if u.owns(rel)), None)
        if owner is None:
            raise ValueError(f"candidate {rel} does not belong to shot {shot_id}")
        item_stage = "C7" if cand.suffix.lower() == ".mp4" else "C5"
        stage_seen = stage_seen or item_stage
        open_notes = preflight.open_director_notes(p, owner, checkpoint=item_stage)
        has_preserve = bool(_preserve_blocks(owner)) if item_stage == "C5" else False
        has_cast_ref = _has_cast_ref_check(p, owner) if item_stage == "C5" else False
        if item.get("hold") is True:
            item = _expand_compact_hold_verdict(
                item, owner, item_stage,
                has_preserve=has_preserve, has_open_notes=bool(open_notes), has_cast_ref=has_cast_ref,
            )
        _enforce_independent_critic(p, rel, by, item)
        _validate_agent_verdict_payload(
            item, owner, item_stage,
            has_preserve=has_preserve, has_open_notes=bool(open_notes), has_cast_ref=has_cast_ref,
        )
        store[rel] = {
            "file": rel,
            "sha256": _file_sha256(cand),
            "stage": item_stage,
            "by": by,
            "model": eff_model,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "verdict": item,
        }
        submitted_files.append(cand)

    _save_agent_verdicts(p, shot_id, store)

    # Preserve full batch if a prior inspect_required report exists
    batch_files = list(submitted_files)
    prev_path = p.root / ".media-cooker" / "reviews" / f"{shot_id}.json"
    if prev_path.is_file():
        try:
            prev = json.loads(prev_path.read_text(encoding="utf-8"))
            if prev.get("action") == "inspect_required":
                for c in prev.get("candidates") or []:
                    fp = p.root / c["file"]
                    if fp.is_file() and fp not in batch_files:
                        batch_files.append(fp)
        except (OSError, json.JSONDecodeError):
            pass

    report = run(
        p, shot_id,
        present=True,
        only_files=batch_files,
        provider="agent",
        model=eff_model,
        caller=by,
        agent_vision=True,
        quarantine=False,
    )

    if finalize:
        quarantined = quarantine_failed(p, report)
        if quarantined:
            report["quarantined"] = quarantined
        if report.get("action") != "inspect_required":
            eff_stage = stage_seen or report.get("stage")
            kind = "takes" if eff_stage == "C7" else ("block" if eff_stage == "C4" else "stills")
            held = not bool(report.get("may_present"))
            guards.record_run(p, units, kind, held=held)
            ar = guards.reroll_status(p, units[0], kind)
            report["auto_reroll"] = ar
            if held:
                report["action"] = "hold"
                if ar["should_reroll"]:
                    attempt = ar["used"] + 1
                    report["fix_hint"] = (
                        f"Auto-reroll {attempt}/{ar['max_rerolls']}: diagnose the flagged defect(s), apply the best "
                        f"targeted fix strategy (blocking/camera, recipe/refs, or prompt), and re-run without "
                        f"presenting this intermediate failure to the director."
                    )
                else:
                    reason = (
                        f"all {ar['max_rerolls']} autonomous re-rolls exhausted"
                        if ar["enabled"] else "auto-reroll is off"
                    )
                    report["fix_hint"] = (
                        f"Present failure to the director ({reason}): summarize the flagged defects and proposed "
                        f"next step, and wait for director input."
                    )
            if kind == "stills":
                from . import stills as stills_mod
                out_dir = units[0].folder / "stills"
                sheet = out_dir / f"{shot_id}_stills.png"
                if held:
                    hold_dir = out_dir / "_hold"
                    held_moved = []
                    for cand_p in batch_files:
                        if cand_p.is_file() and cand_p.parent.resolve() == out_dir.resolve():
                            hold_dir.mkdir(parents=True, exist_ok=True)
                            dst = hold_dir / cand_p.name
                            cand_p.replace(dst)
                            held_moved.append(p.rel(dst))
                    if held_moved:
                        report["held_files"] = held_moved
                    if sheet.is_file():
                        hold_dir.mkdir(parents=True, exist_ok=True)
                        sheet.replace(hold_dir / f"held_{sheet.name}")
                    (out_dir / f"{shot_id}_stills.json").write_text("{}\n", encoding="utf-8", newline="\n")
                    report["sheet"] = None
                else:
                    show_set = set(report.get("show") or [])
                    sheet_out, index = stills_mod._build_sheet(
                        p, units, out_dir, show_only=show_set or None, cell_w=640, max_cols=2
                    )
                    report["sheet"] = p.rel(sheet_out) if sheet_out and sheet_out.is_file() else None
                    report["sheet_index"] = {str(k): v for k, v in index.items()}
            elif kind == "takes":
                from . import takes as takes_mod
                out_dir = units[0].folder / "takes"
                label = shot_id if len(units) > 1 else f"{units[0].id}_{units[0].data['take'].get('name', 's')}"
                sheet = out_dir / f"{label}_takes.png"
                if held:
                    hold_dir = out_dir / "_hold"
                    held_moved = []
                    for cand_p in batch_files:
                        if cand_p.is_file() and cand_p.parent.resolve() == out_dir.resolve():
                            hold_dir.mkdir(parents=True, exist_ok=True)
                            dst = hold_dir / cand_p.name
                            cand_p.replace(dst)
                            held_moved.append(p.rel(dst))
                    if held_moved:
                        report["held_files"] = held_moved
                    if sheet.is_file():
                        hold_dir.mkdir(parents=True, exist_ok=True)
                        sheet.replace(hold_dir / f"held_{sheet.name}")
                    report["sheet"] = None
                else:
                    sheet_out = takes_mod.rebuild_sheet(p, units, show_only=set(report.get("show") or []))
                    report["sheet"] = p.rel(sheet_out) if sheet_out and sheet_out.is_file() else None

    write_report(p, report)
    Runtime(p).emit(
        "agent_verdict", by, shot=shot_id, model=eff_model,
        may_present=report.get("may_present"), action=report.get("action"),
        files=[p.rel(f) for f in submitted_files],
    )
    return report


def write_report(project, report: dict) -> Path:
    """Persist the latest review under .media-cooker/reviews/<shot>.json for agents and the Studio."""
    shot = report["shot"]
    dest = project.root / ".media-cooker" / "reviews" / f"{shot}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return dest


def after_generation(
    project,
    shot: str,
    candidates: list | None = None,
    *,
    caller: str | None = None,
    agent_vision: bool | None = None,
) -> dict | None:
    """If reviewer is on (default), run fail-closed present-gate review and print COOKER REVIEW / HOLD / SHOW."""
    if not Runtime(project).reviewer():
        return None
    eff_caller = caller if caller is not None else os.environ.get("COOKER_ACTOR")
    report = run(
        project, shot,
        present=True,
        only_files=candidates,
        caller=eff_caller,
        agent_vision=agent_vision,
    )
    if report.get("action") != "inspect_required":
        from . import shots as shots_mod
        r_units = [u for u in shots_mod.load(project) if u.shot == shot or u.id == shot]
        eff_stage = report.get("stage")
        r_kind = "takes" if eff_stage == "C7" else ("block" if eff_stage == "C4" else "stills")
        if r_units:
            ar = guards.reroll_status(project, r_units[0], r_kind)
            report["auto_reroll"] = ar
    path = write_report(project, report)
    print(
        f"COOKER REVIEW {report['shot']} {report['status']} may_present={report['may_present']} "
        f"action={report.get('action')} may_approve={report['may_approve']} report={project.rel(path)}"
        + (f" fix_hint={report['fix_hint']!r}" if report.get("fix_hint") else ""),
        flush=True,
    )
    if report.get("action") == "inspect_required":
        reqs = report.get("agent_review_requests") or []
        print(
            f"COOKER AGENT REVIEW REQUIRED {report['shot']}: inspect {len(reqs)} candidate(s) at full resolution "
            f"and submit structured verdict via `cooker review {report['shot']} --verdict <json|file>` "
            f"(or MCP `review_inspect` -> `review_verdict`).",
            flush=True,
        )
        for req in reqs:
            imgs = ", ".join(f"{im['role']}={im['abs_path']}" for im in req.get("images") or [])
            print(f"  INSPECT {req['file']}: {imgs}", flush=True)
    elif not report.get("may_present"):
        print(
            f"COOKER HOLD {report['shot']}: do not present the sheet; "
            f"diagnose root cause, apply fix_hint, and verify on 1 seed through Cooker. "
            f"Do not paste-patch candidates.",
            flush=True,
        )
    elif report.get("show"):
        print(
            f"COOKER SHOW {report['shot']}: may_present; inspect full-res then show only {', '.join(report['show'])}",
            flush=True,
        )
    return report
