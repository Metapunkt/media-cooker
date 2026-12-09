"""The route every model is given, whether it sits in the Ollama chat or connects over MCP."""
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SKILL = SKILLS / "film-pipeline" / "SKILL.md"
MUSIC = SKILLS / "music-pipeline" / "SKILL.md"


def route(kind="film"):
    parts = {"film": [SKILL], "song": [MUSIC], "music_video": [MUSIC, SKILL]}.get(kind, [SKILL])
    return "\n\n".join(p.read_text(encoding="utf-8").strip() for p in parts)
