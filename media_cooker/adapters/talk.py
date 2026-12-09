"""talk: a lip-synced take from an approved start still and the shot's dialogue, with InfiniteTalk (Wan 2.1 I2V 14B
480p, GGUF, lightx2v 6 steps) from ComfyUI-WanVideoWrapper. 848x480 (ADR-013). Proven on Seam Allowance 1.08, 2.05,
2.07 and 3.05; the graph is production/ai/run_shot.py's talk_graph, unchanged.

The model hears the line plus 0.5 s of silence (it rounds down to 4n+1 frames inside the audio), and the take is cut back
to the line's length and muxed with the film's own audio, never the model's.
"""
import math
import shutil
import subprocess
from pathlib import Path

MODELS = {
    "talk": "Wan2_1-InfiniteTalk_Single_Q8.gguf",
    "base": "wan2.1-i2v-14b-480p-Q5_K_M.gguf",
    "lora": "lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors",
    "vae": "Wan2_1_VAE_bf16.safetensors",
    "clip_vision": "clip_vision_h.safetensors",
    "wav2vec": "wav2vec2-chinese-base_fp16.safetensors",
    "text": "umt5-xxl-enc-bf16.safetensors",
}
SIZE = (848, 480)
PAD_SECONDS = 0.5
PAD_FRAMES = 12
NEG = ("bright tones, overexposed, static, blurred details, subtitles, worst quality, low quality, JPEG artefacts, "
       "ugly, extra fingers, poorly drawn hands, poorly drawn face, deformed, disfigured, fused fingers, still "
       "picture, messy background, many people in the background, camera movement")


def duration(audio):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(audio)],
                         capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def frames_for(audio, fps):
    return math.ceil(duration(audio) * fps)


def graph(image, audio, prompt, negative, frames, seed, prefix, fps=24, size=SIZE, audio_scale=1.0, models=None):
    m = {**MODELS, **(models or {})}
    w, h = size
    # fp16_fast went black from a window boundary in 1.08 (357 frames, window 4) and 3.08 s3 (214 frames, window 2)
    precision = "bf16"
    return {
        "1": {"class_type": "MultiTalkModelLoader", "inputs": {"model": m["talk"]}},
        "2": {"class_type": "WanVideoBlockSwap", "inputs": {"blocks_to_swap": 20 if h <= 480 else 30,
                                                             "offload_img_emb": False, "offload_txt_emb": False,
                                                             "use_non_blocking": False}},
        "3": {"class_type": "WanVideoLoraSelect", "inputs": {"lora": m["lora"], "strength": 1.0, "low_mem_load": False,
                                                              "merge_loras": False}},
        "4": {"class_type": "WanVideoModelLoader", "inputs": {
            "model": m["base"], "base_precision": precision, "quantization": "disabled", "load_device": "offload_device",
            "attention_mode": "sdpa", "block_swap_args": ["2", 0], "lora": ["3", 0], "multitalk_model": ["1", 0]}},
        "5": {"class_type": "WanVideoVAELoader", "inputs": {"model_name": m["vae"], "precision": "bf16"}},
        "6": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": m["clip_vision"]}},
        "7": {"class_type": "LoadImage", "inputs": {"image": image}},
        "8": {"class_type": "ImageResizeKJv2", "inputs": {"image": ["7", 0], "width": w, "height": h,
                                                          "upscale_method": "lanczos", "keep_proportion": "crop",
                                                          "pad_color": "0, 0, 0", "crop_position": "center",
                                                          "divisible_by": 16}},
        "9": {"class_type": "WanVideoClipVisionEncode", "inputs": {
            "clip_vision": ["6", 0], "image_1": ["8", 0], "strength_1": 1.0, "strength_2": 1.0, "crop": "center",
            "combine_embeds": "average", "force_offload": True, "tiles": 0, "ratio": 0.5}},
        "10": {"class_type": "WanVideoImageToVideoMultiTalk", "inputs": {
            "vae": ["5", 0], "start_image": ["8", 0], "clip_embeds": ["9", 0], "width": w, "height": h,
            "frame_window_size": 81, "motion_frame": 9, "force_offload": False, "colormatch": "disabled",
            "tiled_vae": False, "mode": "infinitetalk", "output_path": ""}},
        "11": {"class_type": "Wav2VecModelLoader", "inputs": {"model": m["wav2vec"], "base_precision": "fp16",
                                                              "load_device": "main_device"}},
        "12": {"class_type": "LoadAudio", "inputs": {"audio": audio}},
        "13": {"class_type": "MultiTalkWav2VecEmbeds", "inputs": {
            "wav2vec_model": ["11", 0], "audio_1": ["12", 0], "normalize_loudness": True, "num_frames": frames,
            "fps": float(fps), "audio_scale": audio_scale, "audio_cfg_scale": 1.0, "multi_audio_type": "para"}},
        "14": {"class_type": "WanVideoTextEncodeCached", "inputs": {
            "model_name": m["text"], "precision": "bf16", "positive_prompt": prompt, "negative_prompt": negative,
            "quantization": "disabled", "use_disk_cache": False, "device": "gpu"}},
        "15": {"class_type": "WanVideoSampler", "inputs": {
            "model": ["4", 0], "image_embeds": ["10", 0], "text_embeds": ["14", 0], "multitalk_embeds": ["13", 0],
            "steps": 6, "cfg": 1.0, "shift": 11.0, "seed": seed, "force_offload": True, "scheduler": "dpm++_sde",
            "riflex_freq_index": 0, "denoise_strength": 1.0, "batched_cfg": False, "rope_function": "comfy",
            "start_step": 0, "end_step": -1, "add_noise_to_samples": False}},
        "16": {"class_type": "WanVideoPassImagesFromSamples", "inputs": {"samples": ["15", 0]}},
        "17": {"class_type": "VHS_VideoCombine", "inputs": {
            "images": ["16", 0], "audio": ["12", 0], "frame_rate": fps, "loop_count": 0, "filename_prefix": prefix,
            "format": "video/h264-mp4", "pix_fmt": "yuv420p", "crf": 16, "save_metadata": False,
            "trim_to_audio": True, "pingpong": False, "save_output": True}},
    }


def stage_audio(comfy, audio, name):
    """The line plus PAD_SECONDS of silence, staged into ComfyUI's input folder."""
    tmp = Path(audio).parent / f".{name}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(audio), "-af", f"apad=pad_dur={PAD_SECONDS}",
                    str(tmp)], check=True)
    try:
        return comfy.stage(tmp, name)
    finally:
        tmp.unlink(missing_ok=True)


def mux(video, audio, frames, fps, dst):
    """Exactly `frames` frames of picture (re-encoded; a stream copy drops the tail) under the film's own audio."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(audio), "-map", "0:v", "-map", "1:a",
                    "-frames:v", str(frames), "-c:v", "libx264", "-crf", "14", "-preset", "slow", "-pix_fmt", "yuv420p",
                    "-r", str(fps), "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000", str(dst)], check=True)


def bad_frames(video):
    """(frames decoded, first black frame, first grey frame). A failed InfiniteTalk window decodes as black or as a
    near-uniform mid-grey, so every frame is checked at 32x18."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", "scale=32:18", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    size = 32 * 18 * 3
    black = grey = None
    n = len(raw) // size
    for i in range(n):
        px = raw[i * size:(i + 1) * size]
        mean = sum(px) / size
        std = (sum((v - mean) ** 2 for v in px) / size) ** 0.5
        if black is None and mean < 1.0:
            black = i
        if grey is None and std < 12.0:
            grey = i
    return n, black, grey


def take(comfy, still, audio, prompt, negative, seed, prefix, dst, fps=24, audio_scale=1.0, models=None, mux_audio=None):
    """One validated take at dst. Raises if any frame is black or grey, or frames are missing."""
    frames = frames_for(audio, fps)
    stem = Path(dst).stem
    image = stage_image(comfy, still, f"fk_{stem}_still.png")
    padded = stage_audio(comfy, audio, f"fk_{stem}_pad.wav")
    g = graph(image, padded, prompt, negative, frames + PAD_FRAMES, seed, prefix, fps, audio_scale=audio_scale,
              models=models)
    result = comfy.run(g, timeout=7200)
    videos = [f for f in result["outputs"]["17"]["gifs"] if f["filename"].endswith(".mp4")]
    src = next((f for f in videos if not Path(f["filename"]).stem.endswith("-audio")), videos[0])
    raw = comfy.root / "output" / src["subfolder"] / src["filename"]
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    mux(raw, mux_audio or audio, frames, fps, dst)
    n, black, grey = bad_frames(dst)
    if n != frames or black is not None or grey is not None:
        bad = Path(dst).with_name(stem + "_failed.mp4")
        shutil.move(dst, bad)
        detail = (f"first black frame {black}" if black is not None else
                  f"first grey frame {grey}" if grey is not None else f"decoded {n} of {frames} frames")
        raise RuntimeError(f"{stem}: take failed the full-frame check ({detail}); kept as {bad.name}")
    return Path(dst)


def stage_image(comfy, still, name):
    return comfy.stage(still, name)
