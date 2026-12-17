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


def setup_grey(target_scene=None):
    """Clay: one neutral grey, studio light, no textures, so the frame shows only layout, scale and eyelines."""
    scn = target_scene if target_scene is not None else bpy.context.scene
    old_engine = scn.render.engine
    old_vt = scn.view_settings.view_transform
    old_look = scn.view_settings.look
    old_exp = scn.view_settings.exposure
    old_world_color = tuple(scn.world.color) if scn.world else None
    scn.render.engine = "BLENDER_WORKBENCH"
    sh = scn.display.shading
    sh.light = "STUDIO"
    sh.color_type = "SINGLE"
    sh.single_color = (0.6, 0.6, 0.6)
    sh.show_cavity = True
    sh.show_shadows = True
    sh.show_object_outline = False
    if hasattr(sh, "use_dof"):
        sh.use_dof = False
    scn.display.render_aa = "8"
    scn.view_settings.view_transform = "Standard"
    scn.view_settings.look = "None"
    scn.view_settings.exposure = 0.0
    if scn.world:
        scn.world.color = (0.05, 0.05, 0.05)

    def restore():
        scn.render.engine = old_engine
        scn.view_settings.view_transform = old_vt
        scn.view_settings.look = old_look
        scn.view_settings.exposure = old_exp
        if scn.world and old_world_color is not None:
            scn.world.color = old_world_color

    return restore


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    manifest = json.loads(Path(argv[argv.index("--manifest") + 1]).read_text(encoding="utf-8"))

    spec = importlib.util.spec_from_file_location("cooker_hook", manifest["hook"])
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)

    scene = bpy.context.scene
    passes = {"grey": lambda: setup_grey(scene), **getattr(hook, "PASSES", {})}

    out = Path(manifest["out"])
    out.mkdir(parents=True, exist_ok=True)
    scene.render.resolution_x, scene.render.resolution_y = manifest["size"]
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    optional_passes = {"matte", "id", "plate"}
    for unit in manifest["units"]:
        for state in unit["states"]:
            for p in manifest["passes"]:
                if p not in passes:
                    if p in optional_passes:
                        print(f"COOKER SKIP PASS {unit['id']} {state} {p} (not defined by hook)", flush=True)
                        continue
                    raise KeyError(f"pass {p!r} is not defined by hook {manifest['hook']}; available: {sorted(passes)}")
                hook.setup(unit, state)
                restore = passes[p]()
                path = out / f"{unit['id']}_{state}_{p}.png"
                scene.render.filepath = str(path)
                bpy.ops.render.render(write_still=True)
                if restore:
                    restore()
                print(f"COOKER RENDERED {path}", flush=True)


if __name__ == "__main__":
    main()
