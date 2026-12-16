#!/usr/bin/env python3
"""Pulse the bright line work of a region on the song's beats, in post, on one approved take.

The region is the chest from body keypoints (--kps, DWPose JSON made by Cooker through ComfyUI), a fixed mask
(--mask), or the whole frame. Inside it, pixels brighter than --threshold get a white bloom whose strength flares on
each beat (full on bar downbeats) and decays. Needs cv2 and numpy (Cooker runs it with video.fx_python). From Big
Man's Trouble's video/glow.py, where it pulsed Àtàndá's chest emblem.

  glow.py --take T1.mp4 --song-start 46.30 --bpm 104 --bar0 0.145 --kps T1_kps.json --out T1_glow.mp4
"""
import argparse
import json
import subprocess

import cv2
import numpy as np

NECK, RSH, LSH, RHIP, LHIP = 1, 2, 5, 8, 11


def keypoints(path):
    out = []
    for fr in json.loads(open(path, encoding="utf-8").read()):
        w, h = fr["canvas_width"], fr["canvas_height"]
        people = fr.get("people") or []
        if not people or not people[0].get("pose_keypoints_2d"):
            out.append(None)
            continue
        k = np.array(people[0]["pose_keypoints_2d"], dtype=float).reshape(-1, 3)
        if k[:, :2].max() <= 1.5:
            k[:, 0] *= w
            k[:, 1] *= h
        out.append((k, w, h))
    return out


def chest_quad(k):
    """From the neck down about two-thirds of the torso, the inner part of the shoulders."""
    def ok(i):
        return k[i, 2] > 0.3
    if not (ok(NECK) and ok(RSH) and ok(LSH)):
        return None
    neck, rs, ls = k[NECK, :2], k[RSH, :2], k[LSH, :2]
    width = np.linalg.norm(ls - rs)
    if ok(RHIP) and ok(LHIP):
        hip = (k[RHIP, :2] + k[LHIP, :2]) / 2
    else:
        down = np.array([-(ls - rs)[1], (ls - rs)[0]])
        down = down / (np.linalg.norm(down) + 1e-6) * width * 1.5
        hip = neck + (down if down[1] > 0 else -down)
    bottom = neck + (hip - neck) * 0.72
    inner_r = neck + (rs - neck) * 0.62
    inner_l = neck + (ls - neck) * 0.62
    side = (inner_l - inner_r) * 0.5
    return np.array([inner_r, inner_l, bottom + side * 0.35, bottom - side * 0.35])


def envelope(t_song, bar0, bpm, beats_per_bar=4, floor=0.10, decay=0.30):
    """A flash on every beat (full on downbeats), decaying over `decay` s to `floor` between beats."""
    beat = 60.0 / bpm
    n = np.floor((t_song - bar0) / beat)
    phase = (t_song - bar0) - n * beat
    amp = np.where((n % beats_per_bar) == 0, 1.0, 0.65)
    return floor + (1 - floor) * amp * np.exp(-phase / decay)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--take", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--song-start", type=float, required=True)
    p.add_argument("--bpm", type=float, required=True)
    p.add_argument("--bar0", type=float, default=0.0)
    p.add_argument("--beats-per-bar", type=int, default=4)
    p.add_argument("--gain", type=float, default=1.2)
    p.add_argument("--threshold", type=int, default=120)
    p.add_argument("--kps")
    p.add_argument("--mask")
    a = p.parse_args()
    kps = keypoints(a.kps) if a.kps else None
    cap = cv2.VideoCapture(a.take)
    fps = cap.get(cv2.CAP_PROP_FPS)
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fixed = None
    if a.mask:
        fixed = cv2.resize(cv2.imread(a.mask, cv2.IMREAD_GRAYSCALE), (W, H))
    elif kps is None:
        fixed = np.full((H, W), 255, np.uint8)
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", f"{W}x{H}", "-r", f"{fps}", "-i", "-", "-c:v", "libx264", "-crf", "16",
                            "-pix_fmt", "yuv420p", a.out], stdin=subprocess.PIPE)
    quad_s, i, lost = None, 0, 0
    r = W / 848  # bloom radii were tuned on 848-wide frames
    while True:
        ok, f = cap.read()
        if not ok:
            break
        region = fixed
        if kps is not None:
            q = None
            if i < len(kps) and kps[i] is not None:
                k, w, h = kps[i]
                k = k.copy()
                k[:, 0] *= W / w
                k[:, 1] *= H / h
                q = chest_quad(k)
            if q is not None:
                quad_s = q if quad_s is None else 0.6 * quad_s + 0.4 * q
            else:
                lost += 1
            if quad_s is not None:
                region = np.zeros((H, W), np.uint8)
                cv2.fillConvexPoly(region, quad_s.astype(np.int32), 255)
                region = cv2.dilate(region, np.ones((9, 9), np.uint8))
        if region is not None:
            lum = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            lines = ((lum > a.threshold) & (region > 127)).astype(np.float32)
            e = float(envelope(np.array([a.song_start + i / fps]), a.bar0, a.bpm, a.beats_per_bar)[0]) * a.gain
            # the lines are already near white, so the visible pulse lives in the halo around them
            bloom = (lines * 0.5 + cv2.GaussianBlur(lines, (0, 0), 2 * r) * 0.6
                     + cv2.GaussianBlur(lines, (0, 0), 6 * r) * 0.6
                     + cv2.GaussianBlur(lines, (0, 0), 16 * r) * 0.5) * e
            img = f.astype(np.float32) / 255
            img = 1 - (1 - img) * (1 - np.clip(bloom, 0, 1)[..., None])
            f = (np.clip(img, 0, 1) * 255).astype(np.uint8)
        enc.stdin.write(f.tobytes())
        i += 1
    enc.stdin.close()
    enc.wait()
    print(json.dumps({"frames": i, "frames_without_body": lost}))


if __name__ == "__main__":
    main()
