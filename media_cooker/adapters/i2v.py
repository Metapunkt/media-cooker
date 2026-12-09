"""i2v: a take from an approved start still with LTX-2.5 22B distilled (Comfy int8), two stages (half size, then x2
latent upscale to full size), with generated audio. Mirrors ComfyUI's video_ltx2_5_i2v template. Frame counts must
be 8n+1.
"""
from PIL import Image

MODELS = {
    "unet": "ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors",
    "text": "gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors",
    "vae": "ltx-2.5-video-vae-bf16.safetensors",
    "audio_vae": "ltx-2.5-audio-vae-bf16.safetensors",
    "upscaler": "ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors",
}
NEG = "pc game, console game, video game, cartoon, childish, ugly, morphing, warping, extra limbs, flicker"
SIZE = (1280, 704)


def frames_for(seconds, fps):
    n = round(seconds * fps)
    return n + (-(n - 1) % 8)


def stage(comfy, still, name, size=SIZE):
    """Cover-crop the still to the model's size (1280x720 loses 8 px top and bottom)."""
    im = Image.open(still).convert("RGB")
    tw, th = size
    s = max(tw / im.width, th / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    l, t = (im.width - tw) // 2, (im.height - th) // 2
    tmp = still.parent / f".{name}"
    im.crop((l, t, l + tw, t + th)).save(tmp)
    try:
        return comfy.stage(tmp, name)
    finally:
        tmp.unlink(missing_ok=True)


def graph(image, prompt, negative, seed, prefix, frames, fps=24, size=SIZE, strength=0.7, models=None, loras=()):
    """loras: [(file, strength), ...] stacked on the UNET after load (character video LoRA, etc.)."""
    m = {**MODELS, **(models or {})}
    w, h = size
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": m["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": m["text"], "type": "ltxv", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": m["audio_vae"]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative}},
        "7": {"class_type": "LTXVConditioning", "inputs": {"positive": ["5", 0], "negative": ["6", 0], "frame_rate": fps}},
        "8": {"class_type": "LoadImage", "inputs": {"image": image}},
        "9": {"class_type": "LTXVPreprocess", "inputs": {"image": ["8", 0], "img_compression": 18}},
        "10": {"class_type": "EmptyLTXVLatentVideo", "inputs": {"width": w // 2, "height": h // 2, "length": frames, "batch_size": 1}},
        "11": {"class_type": "LTXVImgToVideoInplace", "inputs": {"vae": ["3", 0], "image": ["9", 0], "latent": ["10", 0], "strength": strength, "bypass": False}},
        "12": {"class_type": "LTXVEmptyLatentAudio", "inputs": {"frames_number": frames, "frame_rate": fps, "batch_size": 1, "audio_vae": ["4", 0]}},
        "13": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["11", 0], "audio_latent": ["12", 0]}},
        "14": {"class_type": "LTXVDualCFGGuider", "inputs": {"model": ["1", 0], "positive": ["7", 0], "negative": ["7", 1], "video_cfg": 1, "audio_cfg": 1}},
        "15": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "16": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler_ancestral"}},
        "17": {"class_type": "ManualSigmas", "inputs": {"sigmas": "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0"}},
        "18": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["15", 0], "guider": ["14", 0], "sampler": ["16", 0], "sigmas": ["17", 0], "latent_image": ["13", 0]}},
        "19": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["18", 0]}},
        "20": {"class_type": "LTXVCropGuides", "inputs": {"positive": ["7", 0], "negative": ["7", 1], "latent": ["19", 0]}},
        "21": {"class_type": "LatentUpscaleModelLoader", "inputs": {"model_name": m["upscaler"]}},
        # 24 GB cards: evict the 22B transformer before the x2 upsampler or it runs out of memory
        "34": {"class_type": "FreeMemoryLatent", "inputs": {"latent": ["19", 0], "aggressive": True}},
        "22": {"class_type": "LTXVLatentUpsampler", "inputs": {"samples": ["34", 0], "upscale_model": ["21", 0], "vae": ["3", 0]}},
        "23": {"class_type": "LTXVImgToVideoInplace", "inputs": {"vae": ["3", 0], "image": ["9", 0], "latent": ["22", 0], "strength": 1.0, "bypass": False}},
        "24": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["23", 0], "audio_latent": ["19", 1]}},
        "25": {"class_type": "LTXVDualCFGGuider", "inputs": {"model": ["1", 0], "positive": ["20", 0], "negative": ["20", 1], "video_cfg": 1, "audio_cfg": 1}},
        "26": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
        "27": {"class_type": "ManualSigmas", "inputs": {"sigmas": "0.85, 0.7250, 0.4219, 0.0"}},
        "28": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["26", 0], "guider": ["25", 0], "sampler": ["16", 0], "sigmas": ["27", 0], "latent_image": ["24", 0]}},
        "29": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["28", 0]}},
        "30": {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["29", 0], "vae": ["3", 0], "tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 16}},
        "31": {"class_type": "LTXVAudioVAEDecode", "inputs": {"samples": ["29", 1], "audio_vae": ["4", 0]}},
        "32": {"class_type": "CreateVideo", "inputs": {"images": ["30", 0], "audio": ["31", 0], "fps": fps}},
        "33": {"class_type": "SaveVideo", "inputs": {"video": ["32", 0], "filename_prefix": prefix, "format": "auto", "codec": "auto"}},
    }
    model = ["1", 0]
    for i, (name, strength_model) in enumerate(loras):
        nid = f"70{i}"
        g[nid] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": model, "lora_name": name, "strength_model": float(strength_model)}}
        model = [nid, 0]
    g["14"]["inputs"]["model"] = model
    g["25"]["inputs"]["model"] = model
    return g


def guided_graph(image, guides, prompt, negative, seed, prefix, frames, fps=24, size=SIZE, strength=0.7,
                 models=None, loras=()):
    """Start frame plus more guide frames: guides = [(image name, frame index, strength), ...], frame index -1 = last.
    The start frame becomes a guide too, in both stages (in the second stage every guide is at full strength except
    the weak ones, which keep their strength)."""
    g = graph(image, prompt, negative, seed, prefix, frames, fps, size, strength, models, loras)
    for k in ("11", "20", "23", "30"):
        del g[k]
    loads = {}
    for i, (name, _, _) in enumerate(guides):
        if name not in loads:
            n = 60 + 2 * len(loads)
            g[str(n)] = {"class_type": "LoadImage", "inputs": {"image": name}}
            g[str(n + 1)] = {"class_type": "LTXVPreprocess", "inputs": {"image": [str(n), 0], "img_compression": 18}}
            loads[name] = [str(n + 1), 0]
    all_guides = [(["9", 0], 0, strength)] + [(loads[n], idx, s) for n, idx, s in guides]

    def chain(first_id, cond, latent, second_stage):
        prev_pos, prev_neg, prev_lat = [cond[0], cond[1]], [cond[0], cond[2]], latent
        node = None
        for i, (img, idx, s) in enumerate(all_guides):
            node = str(first_id + i)
            if second_stage and s >= 0.5:
                s = 1.0
            g[node] = {"class_type": "LTXVAddGuide", "inputs": {
                "positive": prev_pos, "negative": prev_neg, "vae": ["3", 0], "latent": prev_lat,
                "image": img, "frame_idx": idx, "strength": s}}
            prev_pos, prev_neg, prev_lat = [node, 0], [node, 1], [node, 2]
        return node

    last = chain(80, ("7", 0, 1), ["10", 0], False)
    g["13"]["inputs"]["video_latent"] = [last, 2]
    g["14"]["inputs"].update(positive=[last, 0], negative=[last, 1])
    g["44"] = {"class_type": "LTXVCropGuides", "inputs": {"positive": [last, 0], "negative": [last, 1], "latent": ["19", 0]}}
    g["34"]["inputs"]["latent"] = ["44", 2]
    last2 = chain(90, ("44", 0, 1), ["22", 0], True)
    g["24"]["inputs"]["video_latent"] = [last2, 2]
    g["25"]["inputs"].update(positive=[last2, 0], negative=[last2, 1])
    g["47"] = {"class_type": "LTXVCropGuides", "inputs": {"positive": [last2, 0], "negative": [last2, 1], "latent": ["29", 0]}}
    g["30"] = {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["47", 2], "vae": ["3", 0], "tile_size": 512,
                                                           "overlap": 64, "temporal_size": 64, "temporal_overlap": 16}}
    return g
