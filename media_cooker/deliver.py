"""cooker deliver: master a rendered C8 cut with optional grain, upscale, and EBU R128 loudness normalization + check."""
import re
import subprocess
from pathlib import Path

from . import cut as cut_mod

_I_RE = re.compile(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS")
_LRA_RE = re.compile(r"\bLRA:\s*(-?\d+(?:\.\d+)?)\s*LU")
_TP_RE = re.compile(r"\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS")


def measure_loudness(media_path: Path) -> dict | None:
    """Measure integrated loudness (LUFS), LRA (LU), and true peak (dBFS) via ffmpeg ebur128."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(media_path),
         "-filter_complex", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    txt = proc.stderr or ""
    m_i = list(_I_RE.finditer(txt))
    m_lra = list(_LRA_RE.finditer(txt))
    m_tp = list(_TP_RE.finditer(txt))
    if not m_i:
        return None
    return {
        "integrated_lufs": float(m_i[-1].group(1)),
        "lra_lu": float(m_lra[-1].group(1)) if m_lra else None,
        "true_peak_dbfs": float(m_tp[-1].group(1)) if m_tp else None,
    }


def _has_audio_stream(media_path: Path) -> bool:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(media_path)],
        capture_output=True, text=True,
    )
    return bool(proc.stdout.strip())


def master(
    project,
    *,
    input_path: str | Path | None = None,
    audio_path: str | Path | None = None,
    out_path: str | Path | None = None,
    grain: int = 6,
    upscale: float = 1.0,
    target_lufs: float = -16.0,
    true_peak: float = -1.0,
    crf: int = 17,
) -> dict:
    """Master a cut MP4 with optional Lanczos upscale, subtle film grain, and linear EBU R128 loudness normalization."""
    blend = cut_mod.edit_blend_path(project)
    if input_path:
        p = Path(input_path)
        src = p if p.is_absolute() else (project.root / p)
    else:
        src = blend.parent / f"{blend.stem}_cut.mp4"
    if not src.is_file():
        raise FileNotFoundError(f"input cut not found: {src}; run `cooker cut --render` first")

    ext_audio = None
    if audio_path:
        ap = Path(audio_path)
        ext_audio = ap if ap.is_absolute() else (project.root / ap)
        if not ext_audio.is_file():
            raise FileNotFoundError(f"audio file not found: {ext_audio}")

    if out_path:
        op = Path(out_path)
        dst = op if op.is_absolute() else (project.root / op)
    else:
        tag = f"_x{int(round(upscale))}" if upscale and upscale > 1.01 else ""
        dst = src.parent / f"{src.stem}_master{tag}.mp4"
    dst.parent.mkdir(parents=True, exist_ok=True)

    vfilters = []
    if upscale and float(upscale) > 1.01:
        f = float(upscale)
        vfilters.append(f"scale=trunc(iw*{f}/2)*2:trunc(ih*{f}/2)*2:flags=lanczos")
    if grain and int(grain) > 0:
        vfilters.append(f"noise=alls={int(grain)}:allf=t")

    has_audio = ext_audio is not None or _has_audio_stream(src)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
    if ext_audio is not None:
        cmd += ["-i", str(ext_audio), "-map", "0:v:0", "-map", "1:a:0", "-shortest"]
    if vfilters:
        cmd += ["-vf", ",".join(vfilters)]
    cmd += ["-c:v", "libx264", "-crf", str(int(crf)), "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    if has_audio:
        af = f"alimiter=limit=-4dB,loudnorm=I={float(target_lufs):.1f}:TP={float(true_peak):.1f}:LRA=20:linear=true"
        cmd += ["-af", af, "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-an"]
    cmd.append(str(dst))

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"ffmpeg deliver failed (exit {proc.returncode}): {proc.stderr.strip()}")

    loudness = measure_loudness(dst) if has_audio else None
    return {
        "input": project.rel(src) if str(src.resolve()).startswith(str(project.root)) else str(src),
        "output": project.rel(dst) if str(dst.resolve()).startswith(str(project.root)) else str(dst),
        "grain": int(grain or 0),
        "upscale": float(upscale or 1.0),
        "loudness": loudness,
    }
