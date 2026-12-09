"""Stop everything that can generate or render: the ComfyUI queue and running job, and background Blender renders."""
import json
import os
import signal
import subprocess
import urllib.request

COMFY = os.environ.get("COOKER_COMFY", "http://127.0.0.1:8188")


def _post(path, data):
    req = urllib.request.Request(COMFY + path, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).read()


def comfy():
    try:
        _post("/queue", {"clear": True})
        _post("/interrupt", {})
        return "ComfyUI: queue cleared, running job interrupted"
    except OSError as e:
        return f"ComfyUI: not reachable ({e})"


def blender():
    """Only headless renders (-b/--background); an interactive Blender session is never touched."""
    out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True).stdout
    killed = []
    for line in out.splitlines():
        pid, _, args = line.strip().partition(" ")
        argv = args.split()
        if argv and os.path.basename(argv[0]).startswith("blender") and ({"-b", "--background"} & set(argv)):
            os.kill(int(pid), signal.SIGTERM)
            killed.append(pid)
    return f"Blender: stopped background renders {', '.join(killed)}" if killed else "Blender: no background renders"


def everything():
    return [comfy(), blender()]
