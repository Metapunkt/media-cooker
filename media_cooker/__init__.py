"""Media Cooker — The Generative Media Kit: a gated, local-first pipeline for AI film, video, and music made with Blender and ComfyUI."""

__version__ = "0.1.0"

from .compat import add_tool_dirs as _add_tool_dirs

_add_tool_dirs()
del _add_tool_dirs
