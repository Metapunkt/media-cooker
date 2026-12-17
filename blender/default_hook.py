"""Default Blender blocking hook used when project.yaml omits blender.hook.

Selects the camera named in shot.yaml (string object name or {location, rotation_euler, lens} dict) and
optional blocking frame, and exposes the scene as the `preview` pass alongside board.py's `grey` pass.
"""
import math
import bpy


def _find_camera(cam_spec):
    if isinstance(cam_spec, str):
        obj = bpy.data.objects.get(cam_spec)
        if obj and obj.type == "CAMERA":
            return obj
    if bpy.context.scene.camera and bpy.context.scene.camera.type == "CAMERA":
        return bpy.context.scene.camera
    for obj in bpy.data.objects:
        if obj.type == "CAMERA":
            return obj
    cam_data = bpy.data.cameras.new("CookerCamera")
    cam_obj = bpy.data.objects.new("CookerCamera", cam_data)
    bpy.context.scene.collection.objects.link(cam_obj)
    return cam_obj


def setup(unit, state):
    scn = bpy.context.scene
    cam_spec = unit.get("camera")
    cam = _find_camera(cam_spec)
    scn.camera = cam
    if isinstance(cam_spec, dict):
        if "location" in cam_spec:
            cam.location = tuple(float(v) for v in cam_spec["location"])
        if "rotation_euler" in cam_spec:
            cam.rotation_euler = tuple(float(v) for v in cam_spec["rotation_euler"])
        elif "rotation_deg" in cam_spec:
            cam.rotation_euler = tuple(math.radians(float(v)) for v in cam_spec["rotation_deg"])
        if "lens" in cam_spec and cam.data:
            cam.data.lens = float(cam_spec["lens"])
    states = (unit.get("blocking") or {}).get("states") or {}
    st_cfg = states.get(state) if isinstance(states, dict) else None
    if isinstance(st_cfg, dict) and "frame" in st_cfg:
        scn.frame_set(int(st_cfg["frame"]))


def _setup_preview():
    return None


PASSES = {"preview": _setup_preview}
