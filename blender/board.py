"""Board and blocking frames, run inside Blender:

  blender -b <set.blend> -P pipeline/blender/board.py -- --manifest <manifest.json>

The manifest (written by cooker block) names the project hook, the output folder, the frame size and the units.
For every unit and blocking state the hook places the camera and the scene; this script renders the generic grey
blocking pass plus any passes the hook adds. Output: <out>/<unit>_<state>_<pass>.png. The blend is never saved.
"""
import importlib.util
import json
import sys
from pathlib import Path

import bpy

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
manifest = json.loads(Path(argv[argv.index("--manifest") + 1]).read_text())

spec = importlib.util.spec_from_file_location("cooker_hook", manifest["hook"])
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

scene = bpy.context.scene


def setup_grey():
    """Clay: one neutral grey, studio light, no textures, so the frame shows only layout, scale and eyelines."""
    scene.render.engine = "BLENDER_WORKBENCH"
    sh = scene.display.shading
    sh.light = "STUDIO"
    sh.color_type = "SINGLE"
    sh.single_color = (0.6, 0.6, 0.6)
    sh.show_cavity = True
    sh.show_shadows = True
    sh.show_object_outline = False
    if hasattr(sh, "use_dof"):
        sh.use_dof = False
    scene.display.render_aa = "8"
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.world.color = (0.05, 0.05, 0.05)


PASSES = {"grey": setup_grey, **getattr(hook, "PASSES", {})}

out = Path(manifest["out"])
out.mkdir(parents=True, exist_ok=True)
scene.render.resolution_x, scene.render.resolution_y = manifest["size"]
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
for unit in manifest["units"]:
    for state in unit["states"]:
        for p in manifest["passes"]:
            hook.setup(unit, state)
            restore = PASSES[p]()
            path = out / f"{unit['id']}_{state}_{p}.png"
            scene.render.filepath = str(path)
            bpy.ops.render.render(write_still=True)
            if restore:
                restore()
            print(f"COOKER RENDERED {path}", flush=True)
