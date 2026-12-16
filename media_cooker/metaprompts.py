"""Project-owned metaprompting, opt-in recipes, and declarative review rubrics (ADR 0002, ADR 0003, ADR 0004).

Media Cooker stays project-agnostic. Projects supply their own prompt templates, specialized
still recipes, and review rules under `<project>/metaprompts/` (`stills.yaml`, `takes.yaml`,
`review.yaml`) or inline under `project.yaml`. Absent declarations default strictly to off /
generic behavior.
"""
from __future__ import annotations

from pathlib import Path
import re
import yaml

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

DEFAULT_BACK_CANON = (
    "The person in Picture 1 is a 3D stand-in seen from behind: keep their exact pose, position and back-to-camera "
    "orientation, with their face not visible; replace the 3D stand-in's skin, hair and clothes with real photographic "
    "human skin, hair and woven fabric. Do not turn them toward the camera."
)

DEFAULT_SUBJECT_PROMPT_FRONT = (
    "Picture 1 is a cropped film frame; replace the stand-in figure inside the foreground region completely with the "
    "exact real photographic person from Picture 2, keeping Picture 1's lighting, background, and framing unchanged."
)

DEFAULT_SUBJECT_PROMPT_BACK = (
    "Picture 1 is a cropped film frame; replace the stand-in figure inside the foreground region completely with the "
    "exact real photographic person from Picture 2 seen strictly from behind (never turn their head toward the camera, "
    "no face, no profile): match Picture 2's exact silhouette, head proportions, hair, skin tone, and garment cut, "
    "sleeve length, drape, and fabric weave. Keep Picture 1's lighting, background, film grain, and all pixels outside "
    "the subject completely unchanged."
)

DEFAULT_STAGE1_PLATE_PROMPT = (
    "Picture 1 is a 3D previsualisation render of the empty room and set without any people. "
    "Convert Picture 1 into a live-action 35mm film still of this exact environment, preserving the exact camera "
    "framing, lighting, architecture, furniture, and props exactly as positioned. "
    "Photorealistic surface textures, natural film grain, and shallow depth of field. Strictly empty scene: no people."
)

DEFAULT_REVIEW_THRESHOLDS = {
    "board_like_mad": 10.0,
    "subject_proxy_mad": 14.0,
    "layout_corr_min": 0.50,
    "preserve_match_mad": 12.0,
    "plate_source_mad": 45.0,
    "preserve_id_min_iou": 0.70,
    "preserve_seam_excess": 15.0,
    "preserve_seam_ratio": 1.8,
    "preserve_color": "#00FF00",
    "preserve_color_tol": 48,
}


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def parse_hex_color(value: str | tuple[int, int, int] | list[int] | None,
                    default: tuple[int, int, int] = (0, 255, 0)) -> tuple[int, int, int]:
    """Parse '#RRGGBB' or [R, G, B] into an RGB tuple."""
    if value is None:
        return default
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return (int(value[0]), int(value[1]), int(value[2]))
    m = _HEX_RE.match(str(value).strip())
    if not m:
        raise ValueError(f"invalid RGB color {value!r}; expected '#RRGGBB' or [R, G, B]")
    h = m.group(1)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def color_matches(rgb: tuple[int, int, int], target: tuple[int, int, int], tol: int = 48) -> bool:
    return (
        abs(rgb[0] - target[0]) <= tol
        and abs(rgb[1] - target[1]) <= tol
        and abs(rgb[2] - target[2]) <= tol
    )


def color_mask_points(id_im, color: str | tuple[int, int, int] = "#00FF00", tol: int = 48) -> list[tuple[int, int]]:
    """Return pixel coordinates in `id_im` matching `color` within per-channel tolerance `tol`."""
    target = parse_hex_color(color)
    pix = id_im.load()
    w, h = id_im.size
    pts = []
    for y in range(h):
        for x in range(w):
            if color_matches(pix[x, y], target, tol=tol):
                pts.append((x, y))
    return pts


def load_stills_config(project) -> dict:
    """Load `<project>/metaprompts/stills.yaml` merged with inline `project.yaml` `metaprompts.stills`."""
    if project is None:
        return {}
    root = getattr(project, "root", None)
    file_cfg = _read_yaml(root / "metaprompts" / "stills.yaml") if root else {}
    p_cfg = getattr(project, "config", None) or {}
    inline_cfg = ((p_cfg.get("metaprompts") or {}).get("stills") or {})
    if not isinstance(inline_cfg, dict):
        inline_cfg = {}
    return _deep_merge(file_cfg, inline_cfg)


def load_review_config(project) -> dict:
    """Load `<project>/metaprompts/review.yaml` merged with `project.yaml` `review` / `metaprompts.review`."""
    if project is None:
        return {}
    root = getattr(project, "root", None)
    file_cfg = _read_yaml(root / "metaprompts" / "review.yaml") if root else {}
    p_cfg = getattr(project, "config", None) or {}
    inline_a = ((p_cfg.get("metaprompts") or {}).get("review") or {})
    inline_b = p_cfg.get("review") or {}
    merged = _deep_merge(file_cfg, inline_a if isinstance(inline_a, dict) else {})
    merged = _deep_merge(merged, inline_b if isinstance(inline_b, dict) else {})
    return merged


def review_thresholds(project, unit=None) -> dict:
    """Resolve deterministic review thresholds: built-in defaults -> project review config -> shot overrides."""
    cfg = load_review_config(project)
    out = dict(DEFAULT_REVIEW_THRESHOLDS)
    if isinstance(cfg.get("thresholds"), dict):
        out.update(cfg["thresholds"])
    u_data = getattr(unit, "data", None) or {}
    if isinstance(u_data.get("review"), dict):
        u_thr = u_data["review"].get("thresholds")
        if isinstance(u_thr, dict):
            out.update(u_thr)
    return out


def preserve_color(project, spec: dict | None = None, unit=None) -> tuple[str, int]:
    """Return (hex_color, tolerance) for a color-keyed ID matte."""
    thr = review_thresholds(project, unit)
    color = (spec or {}).get("color") or thr.get("preserve_color") or "#00FF00"
    tol = int((spec or {}).get("color_tol", thr.get("preserve_color_tol", 48)))
    # Validate format early
    parse_hex_color(color)
    return (str(color), tol)


def _matches_when(when: dict, unit, state: str) -> bool:
    if not isinstance(when, dict) or not when:
        return False
    if "cast_empty" in when and bool(not unit.cast) != bool(when["cast_empty"]):
        return False
    if "face_visible" in when:
        fv = unit.data.get("face_visible", True) is not False
        if fv != bool(when["face_visible"]):
            return False
    if "not_unit_flag" in when and bool(unit.data.get(when["not_unit_flag"])):
        return False
    if "unit_flag" in when and not bool(unit.data.get(when["unit_flag"])):
        return False
    if "state" in when and str(when["state"]) != str(state):
        return False
    if "route" in when and str(when["route"]) != str(unit.route):
        return False
    return True


def resolve_still_recipe(project, unit, state: str) -> tuple[str, dict] | None:
    """Resolve an explicit or project-declared still recipe from `<project>/metaprompts/stills.yaml`.

    Returns `(recipe_name, recipe_spec)` or `None` for the standard authored still pipeline.
    Without a project recipe declaration, this always returns `None` (ADR 0002 explicit opt-in).
    """
    cfg = load_stills_config(project)
    recipes = cfg.get("recipes") or {}
    if not isinstance(recipes, dict) or not recipes:
        return None
    explicit = unit.data.get("still_recipe")
    if isinstance(explicit, dict):
        explicit = explicit.get(state) or explicit.get("default")
    if explicit is False or str(explicit or "").lower() in ("authored", "none"):
        return None
    if isinstance(explicit, str) and explicit.strip():
        name = explicit.strip()
        if name not in recipes or not isinstance(recipes[name], dict):
            raise KeyError(f"{unit.id}: still_recipe {name!r} is not declared in metaprompts/stills.yaml")
        return (name, dict(recipes[name]))
    # Optional project-owned matchers (`when:` inside the project's own metaprompts/stills.yaml)
    for name, spec in recipes.items():
        if isinstance(spec, dict) and spec.get("when") and _matches_when(spec["when"], unit, state):
            return (name, dict(spec))
    return None


class _SafeFormatDict(dict):
    def __missing__(self, key):
        return ""


def render_template(template: str, slots: dict) -> str:
    """Deterministic `{slot}` renderer; collapses redundant whitespace cleanly."""
    rendered = str(template).format_map(_SafeFormatDict(slots))
    return " ".join(rendered.split())


def resolve_still_template(project, unit, state: str) -> str | None:
    """Resolve an optional named prompt template for authored stills from `metaprompts/stills.yaml`."""
    cfg = load_stills_config(project)
    templates = cfg.get("templates") or {}
    if not isinstance(templates, dict) or not templates:
        return None
    name = unit.data.get("still_template")
    if isinstance(name, dict):
        name = name.get(state) or name.get("default")
    if not name:
        name = "default" if "default" in templates else None
    if not name:
        return None
    if name not in templates:
        raise KeyError(f"{unit.id}: still_template {name!r} is not declared in metaprompts/stills.yaml")
    return str(templates[name])


def review_themes_spec(project) -> dict[str, dict]:
    """Project-declared taste-theme matchers from `metaprompts/review.yaml` (supports map or list YAML)."""
    cfg = load_review_config(project)
    themes = cfg.get("themes")
    if isinstance(themes, dict):
        return {str(k): dict(v) for k, v in themes.items() if isinstance(v, dict)}
    if isinstance(themes, list):
        out: dict[str, dict] = {}
        for item in themes:
            if isinstance(item, dict) and item.get("name"):
                out[str(item["name"])] = dict(item)
        return out
    return {}


def vision_rubric_notes(project, unit=None) -> list[str]:
    """Project- and shot-declared vision QC rubric notes appended to generic reviewer prompts."""
    notes: list[str] = []
    cfg = load_review_config(project)
    raw = cfg.get("vision_rubric_notes")
    if isinstance(raw, str) and raw.strip():
        notes.append(raw.strip())
    elif isinstance(raw, list):
        notes.extend(str(x).strip() for x in raw if str(x).strip())
    if unit is not None and isinstance(unit.data.get("review"), dict):
        u_notes = unit.data["review"].get("vision_rubric_notes")
        if isinstance(u_notes, str) and u_notes.strip():
            notes.append(u_notes.strip())
        elif isinstance(u_notes, list):
            notes.extend(str(x).strip() for x in u_notes if str(x).strip())
    return notes
