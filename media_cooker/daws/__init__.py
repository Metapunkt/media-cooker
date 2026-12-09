"""DAWs that open and render a song's session. One module per DAW, each with:

    NAME, SUFFIX
    binary(project) -> str | None          # where the DAW is, or None if it is not installed
    build(project, session, path) -> Path  # write the DAW's project file for a session
    render(project, path, out) -> Path     # render that file to a WAV, headless

A session is plain data (session.json, always written beside the DAW file):
    {"title", "bpm", "meter", "sample_rate", "duration_s",
     "tracks": [{"name", "file" (absolute), "gain_db", "muted"}],
     "markers": [{"name", "time_s"}]}
Adding a DAW is adding a module here and its name to DAWS.
"""
import importlib

DAWS = ("blender", "lmms")


def get(name):
    if name not in DAWS:
        raise ValueError(f"unknown DAW {name!r}; one of {', '.join(DAWS)}")
    return importlib.import_module(f".{name}", __name__)


def default(project):
    return ((project.config.get("music") or {}).get("daw") or "blender")
