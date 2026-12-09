#!/usr/bin/env python3
"""Retime a phrase of reference footage so its movement accents land on the song's beats.

Accents are local minima of optical-flow motion (the hit or stop at the end of a move). Starting at the first accent
at or after --start, each next accent is pinned to the beat count (1-3 beats) that keeps the speed change closest to
1x; frames between anchors are sampled linearly. Output t=0 is a beat. Needs cv2, numpy, scipy (Cooker runs it with
video.fx_python). From Big Man's Trouble's video/beatwarp.py.

  beatwarp.py --ref dance.mp4 --start 6.0 --beat 0.5769 --frames 81 --fps 16 --out pose.mp4
"""
import argparse
import json
import subprocess
from pathlib import Path

import cv2
import numpy as np
from scipy.signal import find_peaks


def motion(ref: Path):
    cache = ref.with_name(ref.stem + "_motion.npy")
    if cache.exists():
        t, ms = np.load(cache)
        return t, ms
    cap = cv2.VideoCapture(str(ref))
    fps = cap.get(cv2.CAP_PROP_FPS)
    prev, mag = None, []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(cv2.resize(f, (320, 180)), cv2.COLOR_BGR2GRAY)
        mag.append(0.0 if prev is None else
                   np.linalg.norm(cv2.calcOpticalFlowFarneback(prev, g, None, 0.5, 3, 15, 3, 5, 1.2, 0),
                                  axis=2).mean())
        prev = g
    m = np.array(mag)
    k = int(fps * 0.1) | 1
    ms = np.convolve(m, np.ones(k) / k, "same")
    t = np.arange(len(m)) / fps
    np.save(cache, np.vstack([t, ms]))
    return t, ms


def accents(t, ms):
    fps = 1 / (t[1] - t[0])
    idx, _ = find_peaks(-ms, prominence=0.45 * ms.std(), distance=int(fps * 0.25))
    return t[idx]


def anchors(acc, start, beat, out_len):
    a = acc[acc >= start - 0.05]
    if not len(a):
        raise SystemExit(f"no movement accent at or after {start} s")
    pairs = [(0.0, a[0])]
    i = 1
    while pairs[-1][0] < out_len + beat and i < len(a):
        src_gap = a[i] - pairs[-1][1]
        n = min((1, 2, 3), key=lambda n: abs(np.log(src_gap / (n * beat))))
        if 0.7 <= src_gap / (n * beat) <= 1.45:
            pairs.append((pairs[-1][0] + n * beat, a[i]))
        i += 1
    return pairs


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ref", required=True)
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--beat", type=float, required=True)
    p.add_argument("--frames", type=int, default=81)
    p.add_argument("--fps", type=int, default=16)
    p.add_argument("--mirror", action="store_true")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    ref = Path(a.ref)
    t, ms = motion(ref)
    out_len = (a.frames - 1) / a.fps
    pairs = anchors(accents(t, ms), a.start, a.beat, out_len)
    po, ps = np.array(pairs).T
    t_out = np.arange(a.frames) / a.fps
    t_src = np.interp(t_out, po, ps)
    if t_out[-1] > po[-1]:
        tail = t_out > po[-1]
        t_src[tail] = ps[-1] + (t_out[tail] - po[-1])
    cap = cv2.VideoCapture(str(ref))
    fps = cap.get(cv2.CAP_PROP_FPS)
    lo, hi = int(t_src.min() * fps), int(t_src.max() * fps) + 1
    cap.set(cv2.CAP_PROP_POS_FRAMES, lo)
    frames = []
    for _ in range(hi - lo + 1):
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    h, w = frames[0].shape[:2]
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", f"{w}x{h}", "-r", str(a.fps), "-i", "-", "-c:v", "libx264", "-crf", "16",
                            "-pix_fmt", "yuv420p", a.out], stdin=subprocess.PIPE)
    for ts in t_src:
        f = frames[min(len(frames) - 1, max(0, round(ts * fps) - lo))]
        enc.stdin.write((cv2.flip(f, 1) if a.mirror else f).tobytes())
    enc.stdin.close()
    enc.wait()
    speeds = np.diff(ps) / np.diff(po) if len(po) > 1 else np.array([1.0])
    print(json.dumps({"anchors": [[round(x, 3), round(y, 3)] for x, y in pairs],
                      "speed_min": round(float(speeds.min()), 3), "speed_max": round(float(speeds.max()), 3)}))


if __name__ == "__main__":
    main()
