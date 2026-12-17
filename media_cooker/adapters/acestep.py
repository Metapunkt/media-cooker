"""ACE-Step 1.5 turbo adapter for instrumental film scoring via ComfyUI core nodes (MIT-licensed)."""
from ..recipes import unet_loader_node

MODELS = {
    "unet": "acestep_v1.5_turbo.safetensors",
    "clip1": "qwen_0.6b_ace15.safetensors",
    "clip2": "qwen_1.7b_ace15.safetensors",
    "vae": "ace_1.5_vae.safetensors",
}


def resolve_models(project) -> dict:
    from .. import recipes
    return recipes.resolve_models(project, "score", MODELS)


def graph(
    tags: str,
    duration: float,
    seed: int,
    prefix: str,
    *,
    lyrics: str = "[instrumental]",
    bpm: int | None = None,
    keyscale: str = "",
    steps: int = 8,
    cfg: float = 1.0,
    models: dict | None = None,
) -> dict:
    """Build a ComfyUI API graph for ACE-Step 1.5 turbo film score generation."""
    m = {**MODELS, **(models or {})}
    enc_inputs = {
        "clip": ["2", 0],
        "tags": str(tags).strip(),
        "lyrics": str(lyrics or "[instrumental]"),
        "seed": int(seed),
        "duration": float(duration),
    }
    if bpm is not None:
        enc_inputs["bpm"] = int(bpm)
    if keyscale:
        enc_inputs["keyscale"] = str(keyscale)

    return {
        "1": unet_loader_node(m["unet"]),
        "2": {
            "class_type": "DualCLIPLoader",
            "inputs": {
                "clip_name1": m["clip1"],
                "clip_name2": m["clip2"],
                "type": "ace",
            },
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]}},
        "4": {"class_type": "TextEncodeAceStepAudio1.5", "inputs": enc_inputs},
        "5": {
            "class_type": "ConditioningZeroOut",
            "inputs": {"conditioning": ["4", 0]},
        },
        "6": {
            "class_type": "EmptyAceStep1.5LatentAudio",
            "inputs": {"seconds": float(duration), "batch_size": 1},
        },
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "8": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveAudio", "inputs": {"audio": ["8", 0], "filename_prefix": prefix}},
    }
