"""The ComfyUI REST API: stage inputs, queue a graph, wait for it, fetch what it saved. Address from project.yaml comfy:."""
import json
import shutil
import time
import urllib.request
from pathlib import Path


class Comfy:
    def __init__(self, project):
        cfg = project.config.get("comfy", {})
        self.url = cfg.get("url", "http://127.0.0.1:8188").rstrip("/")
        self.root = Path(cfg.get("root", "")).expanduser()
        self.project = project
        self._info = {}

    def post(self, path, data):
        req = urllib.request.Request(self.url + path, data=json.dumps(data).encode(),
                                     headers={"Content-Type": "application/json"})
        body = urllib.request.urlopen(req).read()
        return json.loads(body) if body else {}

    def get(self, path):
        return json.loads(urllib.request.urlopen(self.url + path).read())

    def stage(self, src, name):
        """Upload a file into ComfyUI's input folder; graphs refer to it by name."""
        try:
            shutil.copy(src, self.root / "input" / name)
            return name
        except OSError:
            data = Path(src).read_bytes()
            boundary = f"----CookerBoundary{int(time.time() * 1000)}"
            body = (f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="image"; filename="{name}"\r\n'
                    f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + (
                    f"\r\n--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
                    f"--{boundary}--\r\n").encode()
            req = urllib.request.Request(f"{self.url}/upload/image", data=body,
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
            return json.loads(urllib.request.urlopen(req).read()).get("name", name)

    def free(self, unload=False):
        self.post("/free", {"unload_models": unload, "free_memory": True})

    def node_info(self, cls):
        if cls not in self._info:
            try:
                self._info[cls] = self.get(f"/object_info/{cls}").get(cls, {})
            except (OSError, ValueError):
                self._info[cls] = {}
        return self._info[cls]

    def run(self, graph, timeout=1800):
        from . import guards
        guards.graph(self, graph, self.project)
        pid = self.post("/prompt", {"prompt": graph})["prompt_id"]
        t0 = time.time()
        while time.time() - t0 < timeout:
            h = self.get(f"/history/{pid}")
            if pid in h:
                status = h[pid].get("status", {})
                if status.get("status_str") == "error":
                    raise RuntimeError(f"ComfyUI error in {pid}: {status.get('messages', [])[-1:]}")
                return h[pid]
            time.sleep(2)
        raise TimeoutError(pid)

    def fetch(self, result, dst, node=None):
        """Copy the first image or video a finished graph saved (from node, if given) to dst."""
        outs = result["outputs"]
        items = [outs[node]] if node else outs.values()
        f = next(x for o in items for x in (o.get("images") or o.get("videos") or o.get("gifs") or []))
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.root / "output" / f["subfolder"] / f["filename"], dst)
        return Path(dst)
