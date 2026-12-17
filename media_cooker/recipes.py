"""Frozen, versioned ComfyUI workflow recipes (ADR 0003).

Resolves `<project>/recipes/<name>.json` before built-in `media_cooker/recipes/<name>.json`,
validates image slot limits and typed parameters, and builds ComfyUI API graphs deterministically.
Projects can also provide custom `graph_template` JSON recipes using `{{slot}}` placeholders
without modifying media_cooker engine code.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

BUILTIN_DIR = Path(__file__).resolve().parent / "recipes"

DEFAULT_MODELS: dict[str, str] = {
    "unet": "qwen_image_edit_2511_fp8mixed.safetensors",
    "lightning": "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
    "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
    "vae": "qwen_image_vae.safetensors",
}



def resolve_models(project, section: str, defaults: dict[str, str], override: dict | None = None) -> dict[str, str]:
    """Merge default adapter models with project.yaml `models.<section>` and any explicit override."""
    out = dict(defaults or {})
    if project is not None:
        cfg_models = (project.config.get("models") or {}).get(section)
        if isinstance(cfg_models, dict):
            out.update({k: v for k, v in cfg_models.items() if v})
    if isinstance(override, dict):
        out.update({k: v for k, v in override.items() if v})
    return out


def unet_loader_node(unet_name: str) -> dict:
    """Select `UnetLoaderGGUF` for `.gguf` weights, otherwise standard `UNETLoader`."""
    if str(unet_name).lower().endswith(".gguf"):
        return {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet_name}}
    return {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}}


def clip_loader_node(clip_name: str, clip_type: str) -> dict:
    """Select `CLIPLoaderGGUF` for `.gguf` text encoders, otherwise standard `CLIPLoader`."""
    if str(clip_name).lower().endswith(".gguf"):
        return {"class_type": "CLIPLoaderGGUF", "inputs": {"clip_name": clip_name, "type": clip_type}}
    return {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": clip_type, "device": "default"}}


def list_recipes(project=None) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if BUILTIN_DIR.is_dir():
        for p in sorted(BUILTIN_DIR.glob("*.json")):
            found[p.stem] = p
    if project is not None:
        proj_dir = project.root / "recipes"
        if proj_dir.is_dir():
            for p in sorted(proj_dir.glob("*.json")):
                found[p.stem] = p
    return found


def load(name: str, project=None) -> dict:
    """Load a named recipe JSON, preferring `<project>/recipes/<name>.json` over built-in."""
    stem = name[:-5] if name.endswith(".json") else name
    candidates = []
    if project is not None:
        candidates.append(project.root / "recipes" / f"{stem}.json")
    candidates.append(BUILTIN_DIR / f"{stem}.json")
    for path in candidates:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"recipe {path} must be a JSON object")
            data.setdefault("name", stem)
            data["_path"] = str(path)
            return data
    raise FileNotFoundError(f"workflow recipe {name!r} not found in project/recipes or built-in recipes")


def _build_qwen_edit(spec: dict, *, images, prompt: str, seed: int, prefix: str, size: tuple[int, int],
                     loras=(), params: dict | None = None, models: dict | None = None) -> dict:
    max_images = int(spec.get("max_images", 3))
    if len(images) > max_images:
        raise ValueError(
            f"recipe {spec.get('name')} accepts at most {max_images} images (Picture 1 + {max_images - 1} refs), "
            f"got {len(images)}"
        )
    p = {**(spec.get("defaults") or {}), **(params or {})}
    m = {**(spec.get("models") or {}), **(models or {})}
    w, h = int(size[0]), int(size[1])
    denoise = float(p.get("denoise", 1.0))
    steps = int(p.get("steps", 4))
    cfg = float(p.get("cfg", 1.0))
    lightning = bool(p.get("lightning", True))

    g = {
        "1": unet_loader_node(m["unet"]),
        "5": clip_loader_node(m["clip"], "qwen_image"),
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]}},
        "13": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["6", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": prefix}},
    }
    model = ["1", 0]
    if lightning:
        g["2"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["1", 0], "lora_name": m["lightning"], "strength_model": 1,
        }}
        model = ["2", 0]
    for i, (name, strength) in enumerate(loras):
        g[f"7{i}"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": model, "lora_name": name, "strength_model": float(strength),
        }}
        model = [f"7{i}", 0]
    g["3"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model, "shift": float(p.get("shift", 3.1))}}
    g["4"] = {"class_type": "CFGNorm", "inputs": {"model": ["3", 0], "strength": float(p.get("cfg_norm_strength", 1.0))}}
    pos = {"clip": ["5", 0], "vae": ["6", 0], "prompt": prompt}
    neg = {"clip": ["5", 0], "vae": ["6", 0], "prompt": str(p.get("negative_prompt", ""))}
    for i, name in enumerate(images):
        g[f"2{i}"] = {"class_type": "LoadImage", "inputs": {"image": name}}
        pos[f"image{i + 1}"] = neg[f"image{i + 1}"] = [f"2{i}", 0]
    g["9"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": pos}
    g["10"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": neg}
    ref_method = str(p.get("reference_latents_method", "index_timestep_zero"))
    for n, src in (("11", "9"), ("12", "10")):
        g[n] = {"class_type": "FluxKontextMultiReferenceLatentMethod",
                "inputs": {"conditioning": [src, 0], "reference_latents_method": ref_method}}
    g["14"] = {"class_type": "KSampler", "inputs": {
        "model": ["4", 0], "positive": ["11", 0], "negative": ["12", 0],
        "latent_image": ["13", 0], "seed": int(seed), "steps": steps, "cfg": cfg,
        "sampler_name": str(p.get("sampler_name", "euler")),
        "scheduler": str(p.get("scheduler", "simple")), "denoise": denoise,
    }}
    if denoise < 1.0:
        g["17"] = {"class_type": "ImageScale", "inputs": {
            "image": ["20", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center",
        }}
        g["18"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["17", 0], "vae": ["6", 0]}}
        g["14"]["inputs"]["latent_image"] = ["18", 0]
        del g["13"]
    return g


def _build_qwen_masked_inpaint(spec: dict, *, images, prompt: str, seed: int, prefix: str, size: tuple[int, int],
                               loras=(), mask: str | None = None, params: dict | None = None,
                               models: dict | None = None) -> dict:
    if not mask:
        raise ValueError(f"recipe {spec.get('name')} requires a mask image name")
    p = {**(spec.get("defaults") or {}), **(params or {})}
    g = _build_qwen_edit(
        spec, images=images, prompt=prompt, seed=seed, prefix=prefix,
        size=size, loras=loras, params=p, models=models,
    )
    w, h = int(size[0]), int(size[1])
    if "18" not in g:
        g["17"] = {"class_type": "ImageScale", "inputs": {
            "image": ["20", 0], "upscale_method": "lanczos", "width": w, "height": h, "crop": "center",
        }}
        g["18"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["17", 0], "vae": ["6", 0]}}
        g.pop("13", None)
    g["33"] = {"class_type": "LoadImageMask", "inputs": {"image": mask, "channel": "red"}}
    g["34"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["18", 0], "mask": ["33", 0]}}
    g["35"] = {"class_type": "DifferentialDiffusion", "inputs": {
        "model": ["4", 0], "strength": float(p.get("diff_strength", 1.0)),
    }}
    g["14"]["inputs"].update({"latent_image": ["34", 0], "model": ["35", 0]})
    return g


def _substitute_template(obj, slots: dict):
    if isinstance(obj, str):
        if obj.startswith("{{") and obj.endswith("}}") and obj[2:-2].strip() in slots:
            return slots[obj[2:-2].strip()]
        out = obj
        for k, v in slots.items():
            tok = "{{" + k + "}}"
            if tok in out:
                out = out.replace(tok, str(v))
        return out
    if isinstance(obj, list):
        return [_substitute_template(x, slots) for x in obj]
    if isinstance(obj, dict):
        return {k: _substitute_template(v, slots) for k, v in obj.items()}
    return obj


def build(name: str, *, project=None, images=(), prompt: str = "", seed: int = 1, prefix: str = "cooker/out",
          size: tuple[int, int] = (1280, 720), loras=(), mask: str | None = None,
          mask_image: str | None = None, params: dict | None = None, models: dict | None = None,
          **extra_params) -> dict:
    """Build a ComfyUI API graph from a versioned recipe JSON."""
    spec = load(name, project=project)
    merged_params = {**(params or {}), **{k: v for k, v in extra_params.items() if v is not None}}
    merged_models = resolve_models(project, "still", spec.get("models") or DEFAULT_MODELS, models)
    resolved_mask = mask or mask_image
    builder = spec.get("builder")
    if builder == "qwen_edit_v1":
        return _build_qwen_edit(
            spec, images=images, prompt=prompt, seed=seed, prefix=prefix,
            size=size, loras=loras, params=merged_params, models=merged_models,
        )
    if builder == "qwen_masked_inpaint_v1":
        return _build_qwen_masked_inpaint(
            spec, images=images, prompt=prompt, seed=seed, prefix=prefix,
            size=size, loras=loras, mask=resolved_mask, params=merged_params, models=merged_models,
        )
    if isinstance(spec.get("graph_template"), dict):
        max_images = int(spec.get("max_images", 8))
        if len(images) > max_images:
            raise ValueError(f"recipe {name} accepts at most {max_images} images, got {len(images)}")
        p = {**(spec.get("defaults") or {}), **merged_params}
        slots = {
            **p,
            "prompt": prompt,
            "seed": int(seed),
            "prefix": prefix,
            "width": int(size[0]),
            "height": int(size[1]),
            "mask": resolved_mask or "",
        }
        for i, img in enumerate(images, 1):
            slots[f"image{i}"] = img
        return _substitute_template(copy.deepcopy(spec["graph_template"]), slots)
    raise ValueError(f"recipe {name} has unknown builder {builder!r} and no graph_template")
