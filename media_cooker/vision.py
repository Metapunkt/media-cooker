"""Configurable multimodal vision backend for Cooker's reviewer gate.

Supports:
  - `agent`: steering vision-capable AI agent inspects full-res images directly and submits a
    structured SHA-256-bound verdict (fail-closed until submitted).
  - API providers: `openai` (and OpenAI-compatible endpoints via `url`), `anthropic`, `gemini`.
  - Local provider: `ollama`.
  - `auto`: steering vision-capable agent (when steering + vision-capable) -> API vision model
    (if configured & key present) -> local Ollama vision model -> fail closed.

Both the director and AI agents can select the provider and specific model via `project.yaml`
(`reviewer:`), runtime config (`cooker reviewer --provider ... --model ...`), or per-call overrides.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import urllib.error
import urllib.request

API_PROVIDERS = ("openai", "anthropic", "gemini")
REMOTE_OR_LOCAL_PROVIDERS = ("ollama",) + API_PROVIDERS
PROVIDERS = ("auto", "agent") + REMOTE_OR_LOCAL_PROVIDERS

DEFAULT_URLS = {
    "ollama": "http://127.0.0.1:11434",
    "openai": "https://api.openai.com",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com",
}

DEFAULT_API_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


def _env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return None


def caller_is_agent(caller: str | None = None) -> bool:
    who = (caller if caller is not None else os.environ.get("COOKER_ACTOR", "")).strip().lower()
    return who.startswith("agent:") or who == "agent" or who.startswith("mcp")


_SMALL_LOCAL_VLM_RE = re.compile(
    r"(?:^|[:/_-])(e[1-9]b|[1-9]b|1[0-4]b|2[0-7]b|mini|tiny|nano|small|moondream)(?:$|[:/_.-])",
    re.I,
)


def model_tier_warning(provider: str | None, model: str | None) -> str | None:
    """Warn when a sub-frontier local VLM is configured for holistic film QC."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if prov != "ollama" or not mod:
        return None
    if _SMALL_LOCAL_VLM_RE.search(mod):
        return (
            f"Vision reviewer model {mod!r} (local ollama) is below the recommended frontier multimodal tier "
            "for holistic film QC (prone to false positives and missed defects). Prefer a frontier multimodal "
            "Critic agent (provider: auto with agent_vision: true) or API frontier model (anthropic/gemini/openai)."
        )
    return None


def _is_local_url(url: str) -> bool:
    low = (url or "").lower()
    return any(h in low for h in ("127.0.0.1", "localhost", "0.0.0.0", "[::1]"))


def has_api_key(cfg: dict) -> bool:
    prov = cfg.get("provider")
    if prov not in API_PROVIDERS:
        return True
    if _is_local_url(cfg.get("url", "")):
        return True
    env_name = cfg.get("api_key_env") or DEFAULT_API_KEY_ENV.get(prov, "")
    return bool(env_name and os.environ.get(env_name, "").strip())


def _build_backend(layer: dict | None, default_provider: str) -> dict | None:
    if not isinstance(layer, dict):
        return None
    prov = str(layer.get("provider") or default_provider).strip().lower()
    if prov not in REMOTE_OR_LOCAL_PROVIDERS:
        raise ValueError(
            f"unknown backend provider {prov!r}; choose from {', '.join(REMOTE_OR_LOCAL_PROVIDERS)}"
        )
    model = str(layer.get("model") or "").strip() or None
    if not model:
        return None
    url = str(layer.get("url") or "").strip().rstrip("/") or DEFAULT_URLS[prov]
    key_env = str(layer.get("api_key_env") or "").strip() or DEFAULT_API_KEY_ENV.get(prov)
    think = bool(layer["think"]) if layer.get("think") is not None else None
    try:
        timeout = max(10, int(layer.get("timeout") or 150))
    except (TypeError, ValueError):
        timeout = 150
    return {
        "provider": prov,
        "model": model,
        "url": url,
        "api_key_env": key_env,
        "think": think,
        "timeout": timeout,
    }


def _collect_layers(
    project,
    *,
    provider: str | None = None,
    model: str | None = None,
    url: str | None = None,
    api_key_env: str | None = None,
    think: bool | None = None,
    agent_vision: bool | None = None,
    agent_model: str | None = None,
) -> dict:
    from .runtime import Runtime

    ollama_cfg = project.config.get("ollama") or {}
    rev_yaml = project.config.get("reviewer") or {}
    if not isinstance(rev_yaml, dict):
        rev_yaml = {}
    rt_cfg = Runtime(project).reviewer_config() or {}
    override = {
        k: v
        for k, v in (
            ("provider", provider),
            ("model", model),
            ("url", url),
            ("api_key_env", api_key_env),
            ("think", think),
            ("agent_vision", agent_vision),
            ("agent_model", agent_model),
        )
        if v is not None
    }

    layers: list[dict] = []
    if rev_yaml:
        layers.append(rev_yaml)
    if rt_cfg:
        layers.append(rt_cfg)
    if override:
        layers.append(override)

    # Local fallback starts from project.yaml ollama:
    local_layer: dict = {}
    if ollama_cfg.get("model") or ollama_cfg.get("url"):
        local_layer = {
            "provider": "ollama",
            "model": ollama_cfg.get("model"),
            "url": ollama_cfg.get("url"),
        }
    api_layer: dict = {}

    explicit_provider: str | None = None
    eff_model = None
    eff_url = None
    eff_url_provider = None
    eff_key_env = None
    eff_think: bool | None = None
    eff_timeout = 150
    eff_agent_vision: bool | None = None
    eff_agent_model: str | None = None

    for layer in layers:
        if isinstance(layer.get("api"), dict):
            api_layer = {**api_layer, **{k: v for k, v in layer["api"].items() if v is not None}}
        if isinstance(layer.get("local"), dict):
            local_layer = {**local_layer, **{k: v for k, v in layer["local"].items() if v is not None}}
        if layer.get("agent_vision") is not None:
            eff_agent_vision = bool(layer["agent_vision"])
        if layer.get("agent_model") is not None:
            eff_agent_model = str(layer["agent_model"]).strip() or None
        layer_prov = layer.get("provider")
        if layer_prov is not None:
            layer_prov = str(layer_prov).strip().lower()
            if layer_prov not in PROVIDERS:
                raise ValueError(f"unknown reviewer provider {layer_prov!r}; choose from {', '.join(PROVIDERS)}")
            if layer_prov != explicit_provider:
                if eff_url_provider != layer_prov:
                    eff_url = None
                eff_key_env = None
                explicit_provider = layer_prov
        if layer.get("model") is not None:
            eff_model = str(layer["model"]).strip() or None
        if layer.get("url") is not None:
            eff_url = str(layer["url"]).strip().rstrip("/") or None
            eff_url_provider = explicit_provider or "ollama"
        if layer.get("api_key_env") is not None:
            eff_key_env = str(layer["api_key_env"]).strip() or None
        if layer.get("think") is not None:
            eff_think = bool(layer["think"])
        if layer.get("timeout") is not None:
            try:
                eff_timeout = max(10, int(layer["timeout"]))
            except (TypeError, ValueError):
                pass

    # Environment overrides for steering agent vision
    env_av = _env_bool("COOKER_AGENT_VISION")
    if agent_vision is None and env_av is not None:
        eff_agent_vision = env_av
    if not eff_agent_model and os.environ.get("COOKER_AGENT_MODEL", "").strip():
        eff_agent_model = os.environ["COOKER_AGENT_MODEL"].strip()

    # Build normalized API and local fallback backends
    api_backend = None
    if api_layer and api_layer.get("model"):
        api_prov = str(api_layer.get("provider") or "openai").strip().lower()
        if api_prov not in API_PROVIDERS:
            raise ValueError(f"reviewer.api.provider must be one of {', '.join(API_PROVIDERS)}, got {api_prov!r}")
        api_backend = _build_backend({**api_layer, "provider": api_prov}, api_prov)

    local_backend = _build_backend(local_layer, "ollama") if local_layer.get("model") else None

    return {
        "explicit_provider": explicit_provider,
        "model": eff_model,
        "url": eff_url,
        "api_key_env": eff_key_env,
        "think": eff_think,
        "timeout": eff_timeout,
        "agent_vision": bool(eff_agent_vision),
        "agent_model": eff_agent_model,
        "api_backend": api_backend,
        "local_backend": local_backend,
    }


def resolve_config(
    project,
    *,
    provider: str | None = None,
    model: str | None = None,
    url: str | None = None,
    api_key_env: str | None = None,
    think: bool | None = None,
    caller: str | None = None,
    agent_vision: bool | None = None,
    agent_model: str | None = None,
) -> dict | None:
    """Resolve the active vision reviewer config.

    Routing order when provider is `auto` (or when agent_vision is active with no non-auto provider):
      1. Steering vision-capable agent (`agent`) — only when `agent_vision` is true and caller is an agent
         (or caller is unspecified).
      2. Configured API vision model (`openai` / `anthropic` / `gemini`) when its API key is available.
      3. Configured local Ollama vision model (`reviewer.local` or `project.yaml` `ollama:`).
      4. None (present gate fails closed).

    Explicit providers (`agent`, `openai`, `anthropic`, `gemini`, `ollama`) are honored strictly without
    silently downgrading.
    """
    st = _collect_layers(
        project,
        provider=provider,
        model=model,
        url=url,
        api_key_env=api_key_env,
        think=think,
        agent_vision=agent_vision,
        agent_model=agent_model,
    )
    exp = st["explicit_provider"]
    is_agent = caller_is_agent(caller) if caller is not None else caller_is_agent(None)
    # If caller was not explicitly passed and COOKER_ACTOR is not set, treat caller as agent only when
    # agent_vision was explicitly turned on via flag/env/config.
    actor_known = (caller is not None) or bool(os.environ.get("COOKER_ACTOR", "").strip())

    if exp == "agent":
        return {
            "provider": "agent",
            "model": st["model"] or st["agent_model"] or "steering-agent",
            "url": "agent://steering",
            "api_key_env": None,
            "think": None,
            "timeout": 0,
            "mode": "agent",
        }

    if exp in REMOTE_OR_LOCAL_PROVIDERS:
        mdl = st["model"]
        if not mdl and exp == "ollama" and st["local_backend"]:
            mdl = st["local_backend"]["model"]
        if not mdl and exp in API_PROVIDERS and st["api_backend"] and st["api_backend"]["provider"] == exp:
            mdl = st["api_backend"]["model"]
        if not mdl:
            return None
        eff_url = st["url"]
        if not eff_url and exp == "ollama" and st["local_backend"]:
            eff_url = st["local_backend"]["url"]
        if not eff_url and exp in API_PROVIDERS and st["api_backend"] and st["api_backend"]["provider"] == exp:
            eff_url = st["api_backend"]["url"]
        eff_url = (eff_url or DEFAULT_URLS[exp]).rstrip("/")
        key_env = st["api_key_env"] or DEFAULT_API_KEY_ENV.get(exp)
        return {
            "provider": exp,
            "model": mdl,
            "url": eff_url,
            "api_key_env": key_env,
            "think": st["think"],
            "timeout": st["timeout"],
            "mode": exp,
        }

    # Mode is "auto" (explicitly set OR defaulted because agent_vision / api fallback is configured)
    use_auto = (exp == "auto") or st["agent_vision"] or (st["api_backend"] is not None)
    if use_auto:
        # Tier 1: Steering agent with vision
        if st["agent_vision"] and (is_agent or not actor_known):
            return {
                "provider": "agent",
                "model": st["agent_model"] or st["model"] or "steering-agent",
                "url": "agent://steering",
                "api_key_env": None,
                "think": None,
                "timeout": 0,
                "mode": "auto",
            }
        # Tier 2: API vision fallback (only when key is available or local endpoint)
        if st["api_backend"] and has_api_key(st["api_backend"]):
            return {**st["api_backend"], "mode": "auto"}
        # Tier 3: Local Ollama vision fallback
        if st["local_backend"]:
            return {**st["local_backend"], "mode": "auto"}
        return None

    # Pure legacy default: project.yaml ollama: (or runtime model override without provider)
    if st["model"]:
        base_local = st["local_backend"] or {}
        eff_url = (st["url"] or base_local.get("url") or DEFAULT_URLS["ollama"]).rstrip("/")
        return {
            "provider": "ollama",
            "model": st["model"],
            "url": eff_url,
            "api_key_env": None,
            "think": st["think"],
            "timeout": st["timeout"],
            "mode": "ollama",
        }
    if st["local_backend"]:
        return {**st["local_backend"], "mode": "ollama"}
    return None


def describe_routing(project, *, caller: str | None = None, agent_vision: bool | None = None) -> dict:
    """Human- and machine-readable summary of the active vision routing & fallback chain."""
    st = _collect_layers(project, agent_vision=agent_vision)
    active = resolve_config(project, caller=caller, agent_vision=agent_vision)
    mode = st["explicit_provider"] or ("auto" if (st["agent_vision"] or st["api_backend"]) else "ollama")
    api_b = st["api_backend"]
    local_b = st["local_backend"]
    chain: list[str] = []
    if mode == "auto":
        if st["agent_vision"]:
            chain.append(f"agent:{st['agent_model'] or 'steering-agent'}")
        if api_b:
            key_ok = has_api_key(api_b)
            chain.append(f"api:{api_b['provider']}/{api_b['model']}" + ("" if key_ok else " (no key)"))
        if local_b:
            chain.append(f"local:{local_b['provider']}/{local_b['model']}")
        summary = f"auto ({' -> '.join(chain) if chain else 'unconfigured'})"
    elif active:
        summary = f"{active['provider']}/{active['model']}"
    else:
        summary = "unconfigured"
    return {
        "mode": mode,
        "active": active,
        "agent_vision": st["agent_vision"],
        "agent_model": st["agent_model"],
        "api": ({**api_b, "key_present": has_api_key(api_b)} if api_b else None),
        "local": local_b,
        "summary": summary,
    }


def b64_image(im, max_side: int = 1024) -> str:
    from PIL import Image
    rgb = im.convert("RGB")
    rgb.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode()


def _extract_json(text: str) -> dict:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("empty vision response")
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", raw, re.I)
    if fence:
        raw = fence.group(1)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(raw[start:end + 1])
        else:
            raise
    if not isinstance(parsed, dict):
        raise ValueError("non-dict vision json")
    return parsed


def _resolve_api_key(cfg: dict) -> str:
    env_name = cfg.get("api_key_env") or DEFAULT_API_KEY_ENV.get(cfg["provider"], "")
    key = os.environ.get(env_name, "").strip() if env_name else ""
    if not key and not _is_local_url(cfg.get("url", "")):
        raise RuntimeError(
            f"missing API key in env var {env_name or '<api_key_env>'} for vision provider {cfg['provider']}"
        )
    return key


def _post_json(url: str, payload: dict, headers: dict, timeout: int, urlopen) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def chat_json(
    cfg: dict,
    prompt: str,
    images_b64: list[str],
    *,
    keep_alive: str | int = "30s",
    urlopen=None,
) -> dict:
    """Send a vision JSON prompt to the configured local/API provider and return a parsed JSON dict."""
    opener = urlopen or urllib.request.urlopen
    provider = cfg["provider"]
    model = cfg["model"]
    base = cfg["url"].rstrip("/")
    timeout = int(cfg.get("timeout") or 150)

    if provider == "ollama":
        payload = {
            "model": model,
            "stream": False,
            "format": "json",
            "keep_alive": keep_alive,
            "messages": [{"role": "user", "content": prompt, "images": images_b64}],
        }
        payload["think"] = bool(cfg["think"]) if cfg.get("think") is not None else False
        try:
            data = _post_json(f"{base}/api/chat", payload, {}, timeout, opener)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if "think" in detail.lower() and "think" in payload:
                payload.pop("think", None)
                data = _post_json(f"{base}/api/chat", payload, {}, timeout, opener)
            else:
                raise RuntimeError(f"ollama HTTP {e.code}: {detail or e.reason}") from e
        content = (data.get("message") or {}).get("content") or ""
        return _extract_json(content)

    if provider == "openai":
        key = _resolve_api_key(cfg)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        endpoint = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
        content_parts: list[dict] = [{"type": "text", "text": prompt}]
        for img in images_b64:
            content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}})
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": content_parts}],
            "response_format": {"type": "json_object"},
        }
        try:
            data = _post_json(endpoint, payload, headers, timeout, opener)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if "response_format" in detail.lower():
                payload.pop("response_format", None)
                data = _post_json(endpoint, payload, headers, timeout, opener)
            else:
                raise RuntimeError(f"openai vision HTTP {e.code}: {detail or e.reason}") from e
        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        text = msg.get("content") or ""
        if isinstance(text, list):
            text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
        return _extract_json(text)

    if provider == "anthropic":
        key = _resolve_api_key(cfg)
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        endpoint = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        content_parts = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": img},
            }
            for img in images_b64
        ]
        content_parts.append({"type": "text", "text": prompt})
        payload = {
            "model": model,
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": content_parts}],
        }
        try:
            data = _post_json(endpoint, payload, headers, timeout, opener)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise RuntimeError(f"anthropic vision HTTP {e.code}: {detail or e.reason}") from e
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        return _extract_json(text)

    if provider == "gemini":
        key = _resolve_api_key(cfg)
        headers = {"x-goog-api-key": key} if key else {}
        if "/v1beta" in base:
            endpoint = f"{base}/models/{model}:generateContent"
        else:
            endpoint = f"{base}/v1beta/models/{model}:generateContent"
        parts: list[dict] = [
            {"inline_data": {"mime_type": "image/jpeg", "data": img}}
            for img in images_b64
        ]
        parts.append({"text": prompt})
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        try:
            data = _post_json(endpoint, payload, headers, timeout, opener)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise RuntimeError(f"gemini vision HTTP {e.code}: {detail or e.reason}") from e
        cands = data.get("candidates") or []
        c_parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        text = "".join(p.get("text", "") for p in c_parts if isinstance(p, dict))
        return _extract_json(text)

    raise ValueError(f"unsupported vision provider: {provider}")
