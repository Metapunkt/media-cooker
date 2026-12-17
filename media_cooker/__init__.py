"""Media Cooker — The Generative Media Kit: a gated, local-first pipeline for AI film, video, and music made with Blender and ComfyUI."""

__version__ = "0.1.0"

from . import compat as _compat

_compat.add_tool_dirs()
_compat.utf8_stdio()
