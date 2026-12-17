"""Pack a cast member's voice references for reuse in later projects (BMT Atanda lesson).

Not a trained clone — audio refs + optional style line. Source: casting/<cast>/voice/ files listed in
cast.<name>.voice in project.yaml, or every audio file already under casting/<cast>/voice/.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path


AUDIO = {".wav", ".flac", ".ogg", ".mp3", ".m4a"}


def pack(p, cast_name: str, out=None) -> dict:
    cast = (p.config.get("cast") or {}).get(cast_name)
    if cast is None and not (p.root / "casting" / cast_name).is_dir():
        raise LookupError(f"no cast member {cast_name} in project.yaml cast: or casting/{cast_name}/")

    src_dir = p.root / "casting" / cast_name / "voice"
    listed = []
    if isinstance(cast, dict):
        voice = cast.get("voice") or []
        if isinstance(voice, str):
            voice = [voice]
        listed = [Path(v) for v in voice]
        style = cast.get("voice_style") or cast.get("style")
    else:
        style = None

    dest = Path(out).expanduser() if out else (p.root / "casting" / cast_name / "voice_pack")
    if not dest.is_absolute():
        dest = p.root / dest
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "refs").mkdir(exist_ok=True)

    copied = []
    sources = list(listed)
    if src_dir.is_dir():
        sources += sorted(f for f in src_dir.iterdir() if f.suffix.lower() in AUDIO)

    seen = set()
    for src in sources:
        path = src if src.is_absolute() else p.root / src
        if not path.is_file() or path.resolve() in seen:
            continue
        seen.add(path.resolve())
        target = dest / "refs" / path.name
        shutil.copy2(path, target)
        try:
            copied.append(p.rel(target))
        except ValueError:
            copied.append(str(target))

    meta = {
        "character": cast_name,
        "project": p.name,
        "style": style,
        "files": copied,
        "usage": [
            "YuE2 / similar: put style in the song style line; attach short refs as rap_refs if needed.",
            "Voice conversion: use refs/ as speaker references.",
            "This is a reference kit, not a locked speaker model.",
        ],
    }
    (dest / "voice.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
    readme = (
        f"# Voice kit: {cast_name}\n\n"
        f"From project **{p.name}**. Reference audio only — not a trained clone.\n\n"
        f"Style: {style or '(none set; add cast.{cast_name}.voice_style in project.yaml)'}\n"
    )
    (dest / "README.md").write_text(readme, encoding="utf-8", newline="\n")
    try:
        rel_dest = p.rel(dest)
    except ValueError:
        rel_dest = str(dest)
    return {"cast": cast_name, "out": rel_dest, "files": copied, "style": style}
