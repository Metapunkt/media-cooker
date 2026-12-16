"""The ComfyUI REST API: stage inputs, queue a graph, wait for it, fetch what it saved. Address from project.yaml comfy:."""
import json
import shutil
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_TIMEOUT = 30.0
UPLOAD_TIMEOUT = 120.0


def _format_http_error(err: urllib.error.HTTPError, path: str) -> str:
    raw = ""
    try:
        raw = err.read().decode("utf-8", errors="replace").strip()
    except Exception:
        raw = ""
    detail = raw[:1500]
    if raw:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                parts = []
                e = payload.get("error")
                if isinstance(e, dict):
                    msg = e.get("message") or e.get("type") or ""
                    extra = e.get("details") or ""
                    parts.append(f"{msg} ({extra})".strip() if extra else str(msg))
                elif e:
                    parts.append(str(e))
                node_errs = payload.get("node_errors")
                if isinstance(node_errs, dict) and node_errs:
                    for nid, info in list(node_errs.items())[:5]:
                        ctype = info.get("class_type", "") if isinstance(info, dict) else ""
                        errs = info.get("errors", []) if isinstance(info, dict) else [info]
                        msgs = [
                            (x.get("message") or "") + (f": {x.get('details')}" if x.get("details") else "")
                            if isinstance(x, dict) else str(x)
                            for x in errs
                        ]
                        parts.append(f"node {nid} ({ctype}): " + "; ".join(m for m in msgs if m))
                if parts:
                    detail = " | ".join(p for p in parts if p)[:1500]
        except ValueError:
            pass
    return f"ComfyUI HTTP {err.code} on {path}: {detail or err.reason}"


class Comfy:
    def __init__(self, project):
        cfg = project.config.get("comfy", {})
        self.url = cfg.get("url", "http://127.0.0.1:8188").rstrip("/")
        self.root = Path(cfg.get("root", "")).expanduser()
        self.timeout = float(cfg.get("timeout", DEFAULT_TIMEOUT))
        self.upload_timeout = float(cfg.get("upload_timeout", UPLOAD_TIMEOUT))
        self.project = project
        self._info = {}

    def _open(self, req_or_url, path, timeout=None):
        t = self.timeout if timeout is None else float(timeout)
        try:
            with urllib.request.urlopen(req_or_url, timeout=t) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(_format_http_error(e, path)) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
            reason = getattr(e, "reason", e)
            raise ConnectionError(f"ComfyUI unreachable at {self.url}: {reason}") from None

    def post(self, path, data, timeout=None):
        req = urllib.request.Request(self.url + path, data=json.dumps(data).encode(),
                                     headers={"Content-Type": "application/json"})
        body = self._open(req, path, timeout=timeout)
        return json.loads(body) if body else {}

    def get(self, path, timeout=None):
        return json.loads(self._open(self.url + path, path, timeout=timeout))

    def stage(self, src, name):
        """Upload a file into ComfyUI's input folder; graphs refer to it by name."""
        if str(self.root):
            try:
                dst = self.root / "input" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(src, dst)
                return name
            except OSError:
                pass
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
        return json.loads(self._open(req, "/upload/image", timeout=self.upload_timeout)).get("name", name)

    def free(self, unload=False):
        self.post("/free", {"unload_models": unload, "free_memory": True})

    def node_info(self, cls):
        if cls not in self._info:
            try:
                self._info[cls] = self.get(f"/object_info/{cls}").get(cls, {})
            except (OSError, ValueError, RuntimeError):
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
