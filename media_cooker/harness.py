"""The route every model is given, whether it sits in the Ollama chat or connects over MCP."""
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SKILL = SKILLS / "film-pipeline" / "SKILL.md"
MUSIC = SKILLS / "music-pipeline" / "SKILL.md"


def route(kind="film"):
    parts = {"film": [SKILL], "song": [MUSIC], "music_video": [MUSIC, SKILL]}.get(kind, [SKILL])
    return "\n\n".join(p.read_text(encoding="utf-8").strip() for p in parts)


def list_skills() -> list[dict]:
    """List all built-in Media Cooker procedural skills available to agents."""
    if not SKILLS.is_dir():
        return []
    out = []
    for d in sorted(p for p in SKILLS.iterdir() if p.is_dir()):
        f = d / "SKILL.md"
        if not f.is_file():
            continue
        first = next((ln.lstrip("# ").strip() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()), d.name)
        out.append({"name": d.name, "title": first})
    return out


def get_skill(name: str) -> dict:
    """Return the full markdown content of a named built-in skill without exposing filesystem paths."""
    clean = str(name or "").strip().strip("/").split("/")[-1]
    if clean.endswith(".md"):
        clean = clean[:-3]
    f = SKILLS / clean / "SKILL.md"
    if not f.is_file():
        available = ", ".join(s["name"] for s in list_skills())
        raise LookupError(f"unknown skill {name!r}; available skills: {available}")
    return {"name": clean, "content": f.read_text(encoding="utf-8")}
