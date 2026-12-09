"""YuE2 ABC scores: meter, tempo, sections and bars. Plain text in, plain data out.

A YuE2 score has a header (M: meter, L: unit, Q:1/4=bpm), then sections that each start with a "% name" comment
and hold alternating "V: Vocal" and "V: Ins" lines of bars. Bars are counted on the vocal line, from 0, the way
YuE2 Edit Track counts them.
"""
import re
from fractions import Fraction

SPLIT = re.compile(r"^=== (\d+) \| seed (\d+) ===$", re.M)


def split_plan(text):
    """YuE2 Plan Batch's scores text -> {index: score}."""
    parts = SPLIT.split(text)
    return {int(parts[i]): parts[i + 2].strip() + "\n" for i in range(1, len(parts), 3)}


def meter(abc):
    """(beats per bar, beat unit, bpm), e.g. (4, 4, 104.0)."""
    m = re.search(r"^M:\s*(\d+)/(\d+)", abc, re.M)
    q = re.search(r"^Q:\s*1/4=(\d+(?:\.\d+)?)", abc, re.M)
    if not (m and q):
        raise ValueError("score has no M: meter or Q:1/4= tempo line")
    return int(m.group(1)), int(m.group(2)), float(q.group(1))


def set_tempo(abc, bpm):
    if not re.search(r"^Q:\s*1/4=", abc, re.M):
        raise ValueError("score has no Q:1/4= tempo line")
    return re.sub(r"^Q:\s*1/4=\d+(?:\.\d+)?", f"Q:1/4={bpm:g}", abc, count=1, flags=re.M)


def sections(abc):
    """[(name, bar count)] in order, counting the vocal line's bars ("Z8" counts as eight)."""
    out, voice = [], None
    for line in abc.splitlines():
        if line.startswith("% "):
            out.append([line[2:].strip(), 0])
        elif line.startswith("V:"):
            voice = "vocal" if "Vocal" in line else "other"
        elif out and voice == "vocal" and line.strip():
            for bar in line.split("|"):
                bar = bar.strip()
                if not bar:
                    continue
                rest = re.fullmatch(r"Z(\d*)", bar)
                out[-1][1] += int(rest.group(1) or 1) if rest else 1
    return [(n, b) for n, b in out]


def bar_seconds(abc):
    beats, unit, bpm = meter(abc)
    return float(Fraction(beats, unit) * 4) * 60.0 / bpm


def barmap(abc, duration_s, offset_s=0.0):
    """Bar start times and numbered sections (verse 1, verse 2, ...) for a song of this length."""
    beats, unit, bpm = meter(abc)
    bar_s = bar_seconds(abc)
    count = {}
    secs, lo = [], 0
    for name, n in sections(abc):
        count[name] = count.get(name, 0) + 1
        secs.append({"name": f"{name} {count[name]}", "bars": [lo, lo + n],
                     "start_s": round(offset_s + lo * bar_s, 3), "end_s": round(offset_s + (lo + n) * bar_s, 3)})
        lo += n
    bars, t = [], offset_s
    while t < duration_s:
        bars.append(round(t, 3))
        t += bar_s
    return {"bpm": bpm, "meter": f"{beats}/{unit}", "bar_s": round(bar_s, 4), "bar0_s": round(offset_s, 3),
            "bars": bars, "sections": secs}
