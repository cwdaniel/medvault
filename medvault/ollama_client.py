"""Minimal Ollama client (chat with optional images)."""
import base64
import logging
import re
import time

import requests

from . import config

log = logging.getLogger("medvault.ollama")


class VisionUnsupported(RuntimeError):
    pass


class OllamaError(RuntimeError):
    pass


_caps = {}  # model name -> capabilities list (None when the Ollama build doesn't report them)

_used = {}   # model -> time.monotonic() MedVault last used it: the only models it ever unloads
_base = (None, 0.0)   # (url that answered, time.monotonic() until which it is trusted)
_BASE_TTL = 30


def _keep_alive_s(value):
    """Seconds an Ollama keep_alive ("30s", "5m", "1m30s", "45", "-1") keeps a model loaded."""
    v = str(value).strip()
    try:
        n = float(v)
        return float("inf") if n < 0 else n
    except ValueError:
        pass
    if v.startswith("-"):
        return float("inf")
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", v)
    unit = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
    return sum(float(x) * unit[u] for x, u in parts)


def _keep_alive_value():
    """config.OLLAMA_KEEP_ALIVE as Ollama wants it: a plain number as a number of seconds."""
    v = str(config.OLLAMA_KEEP_ALIVE).strip()
    try:
        return int(v)
    except ValueError:
        return v


def _before_load(model, wait=True, tell=None):
    """Every request: wait for a running TotalSegmentator to finish, and for room for `model`
    on the shared GPU (gpu.GpuBusy if it never comes). wait=False: somebody is waiting for the answer, so
    don't wait for room; Ollama puts what doesn't fit in normal memory. tell(text) gets what is going on."""
    from . import gpu
    if wait:
        with gpu._lock:
            gpu.room_for_model(model)
        return
    tell = tell or (lambda text: None)
    if gpu._mapping.is_set():
        tell("A scan is being mapped. Your question is next")
        while gpu._mapping.is_set():
            time.sleep(0.5)
    need = model_vram_mb(model)
    if need:
        free = gpu.free_mb()
        tell("Starting the AI model" if free is None or free >= need else
             f"Starting the AI model. It's slower right now: other programs leave {free / 1000:.0f} GB of the graphics card free, and it wants {need / 1000:.0f} GB")


def _reset_cache():
    global _base
    _base = (None, 0.0)


def base_url():
    """The Ollama to talk to. One configured URL: that one, no probing. Several (Docker): the
    first that answers, remembered for 30 s; none answering: the first."""
    global _base
    urls = config.OLLAMA_URLS
    if len(urls) == 1:
        return urls[0]
    url, until = _base
    if url and time.monotonic() < until:
        return url
    for u in urls:
        try:
            requests.get(f"{u}/api/tags", timeout=2)
        except Exception:
            continue
        _base = (u, time.monotonic() + _BASE_TTL)
        return u
    return urls[0]


def installed():
    """Names of the installed models ([] when Ollama is down)."""
    try:
        tags = requests.get(f"{base_url()}/api/tags", timeout=5).json()
    except Exception:
        return []
    return [m.get("name") for m in tags.get("models", []) if m.get("name")]


def capabilities(model):
    if model not in _caps:
        try:
            info = requests.post(f"{base_url()}/api/show", json={"model": model}, timeout=10).json()
            _caps[model] = info.get("capabilities")
        except Exception:
            return None  # not cached: Ollama may just be busy
    return _caps[model]


def _installed_name(model, names):
    for n in (model, f"{model}:latest"):
        if n in names:
            return n
    return None


def tool_model(names=None):
    """The model the Assistant runs on: config.TOOL_MODEL when installed with the "tools"
    capability, else the first installed model that has it; None when there is none."""
    names = installed() if names is None else names
    first = _installed_name(config.TOOL_MODEL, names)
    order = ([first] if first else []) + [n for n in names if n != first]
    for n in order:
        caps = capabilities(n)
        if caps is not None and "tools" in caps:
            return n
    return None


def chat_tools(messages, tools, model, think=None, temperature=0.2, num_ctx=32768, max_tokens=2500, tell=None):
    """One tool-calling turn: the model's reply message ({role, content, tool_calls?}). `think`
    defaults to config.TOOL_THINK (thinking models reason before choosing a tool)."""
    _before_load(model, wait=False, tell=tell)
    body = {"model": model, "messages": messages, "tools": tools, "stream": False,
            "keep_alive": _keep_alive_value(),
            "think": config.TOOL_THINK if think is None else bool(think),
            "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": max_tokens}}
    try:
        r = requests.post(f"{base_url()}/api/chat", json=body, timeout=config.OLLAMA_TIMEOUT)
    except requests.RequestException as e:
        raise OllamaError(f"Ollama request failed: {e}") from e
    finally:
        _used[model] = time.monotonic()
    if r.status_code != 200:
        raise OllamaError(f"Ollama error {r.status_code}: {r.text[:300]}")
    return r.json().get("message") or {}


def status():
    """Report whether Ollama is up and whether the configured models exist / see images."""
    out = {"ok": False, "vision_model": config.VISION_MODEL, "text_model": config.TEXT_MODEL,
           "vision_ok": False, "text_ok": False, "installed": [], "message": ""}
    try:
        tags = requests.get(f"{base_url()}/api/tags", timeout=5).json()
    except Exception as e:
        out["message"] = (f"Ollama isn't reachable at {' or '.join(config.OLLAMA_URLS)} "
                          f"({e.__class__.__name__}). Is it running?")
        return out
    out["ok"] = True
    names = [m.get("name") for m in tags.get("models", [])]
    out["installed"] = names

    def has(model):
        return model in names or f"{model}:latest" in names

    out["text_ok"] = has(config.TEXT_MODEL)
    out["tool_model"] = tool_model(names)
    out["tools_ok"] = out["tool_model"] is not None
    out["tool_model_wanted"] = config.TOOL_MODEL
    if has(config.VISION_MODEL):
        try:
            info = requests.post(f"{base_url()}/api/show",
                                 json={"model": config.VISION_MODEL}, timeout=10).json()
            caps = info.get("capabilities")
            # Older Ollama builds don't report capabilities; assume yes and find out on first call.
            out["vision_ok"] = True if caps is None else ("vision" in caps)
            if caps is not None and "vision" not in caps:
                out["message"] = (f"{config.VISION_MODEL} is text-only in Ollama, so it can't look at images. "
                                  f"Run 'ollama pull medgemma:4b' and set MEDVAULT_VISION_MODEL=medgemma:4b "
                                  f"in config.env (keep medgemma:27b for summaries).")
        except Exception as e:
            out["message"] = f"Couldn't query {config.VISION_MODEL}: {e}"
    else:
        out["message"] = f"Model {config.VISION_MODEL} not found. Run: ollama pull {config.VISION_MODEL}"
    if out["ok"] and not out["text_ok"] and not out["message"]:
        out["message"] = f"Model {config.TEXT_MODEL} not found. Run: ollama pull {config.TEXT_MODEL}"
    return out


def chat(prompt, images=None, model=None, system=None, temperature=0.2,
         max_tokens=1200, history=None, num_ctx=8192, schema=None, repeat_penalty=1.15, wait=True):
    """One reply from the model. `history` = earlier [{role, content}] turns for a conversation.

    `max_tokens` caps the reply and `repeat_penalty` discourages the model from getting stuck
    repeating one sentence (which it otherwise does until it runs out of context). `schema`: a JSON
    schema the reply has to follow. A copy or a list, where the same words come back for good reason, needs
    a `repeat_penalty` of 1. `wait`: False when somebody is waiting for the answer (_before_load)."""
    model = model or (config.VISION_MODEL if images else config.TEXT_MODEL)
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.extend({"role": m["role"], "content": m["content"]} for m in (history or []))
    user = {"role": "user", "content": prompt}
    if images:
        user["images"] = [base64.b64encode(b).decode() for b in images]
    msgs.append(user)
    _before_load(model, wait=wait)
    try:
        r = requests.post(
            f"{base_url()}/api/chat",
            json={"model": model, "messages": msgs, "stream": False, "keep_alive": _keep_alive_value(),
                  "options": {"temperature": temperature, "num_ctx": num_ctx,
                              "num_predict": max_tokens, "repeat_penalty": repeat_penalty,
                              "repeat_last_n": 256},
                  **({"format": schema} if schema else {})},
            timeout=config.OLLAMA_TIMEOUT,
        )
    except requests.RequestException as e:
        raise OllamaError(f"Ollama request failed: {e}") from e
    finally:
        _used[model] = time.monotonic()   # its keep-alive counts from the end of the request
    if r.status_code != 200:
        txt = r.text
        if "image" in txt.lower() and ("missing" in txt.lower() or "not support" in txt.lower()):
            raise VisionUnsupported(
                f"{model} can't read images. Pull a vision model (e.g. 'ollama pull medgemma:4b') "
                f"and set MEDVAULT_VISION_MODEL in config.env.")
        raise OllamaError(f"Ollama error {r.status_code}: {txt[:300]}")
    return r.json().get("message", {}).get("content", "").strip()


def used_lately(but, within=90):
    """Whether another model than this one has just answered: somebody is chatting."""
    return any(m != but and time.monotonic() - t < within for m, t in list(_used.items()))


def unload_ours():
    """Free the GPU memory MedVault's own Ollama models hold (keep_alive 0): only models it
    used within the keep-alive window, so a model another program loaded since is left alone.
    Never raises."""
    window = _keep_alive_s(config.OLLAMA_KEEP_ALIVE)
    now = time.monotonic()
    for model, used_at in list(_used.items()):
        _used.pop(model, None)
        if now - used_at > window:
            continue   # Ollama already let it go; if it is loaded now, someone else loaded it
        try:
            requests.post(f"{base_url()}/api/generate", json={"model": model, "keep_alive": 0}, timeout=15)
        except Exception:
            log.info("couldn't unload %s", model)


def model_vram_mb(model):
    """GPU memory (MB) loading `model` would take now: 0 when it is already loaded (or Ollama
    can't say), else its size on disk, which is about what it needs on the GPU."""
    try:
        loaded = requests.get(f"{base_url()}/api/ps", timeout=5).json().get("models", [])
        if any(m.get("name") in (model, f"{model}:latest") for m in loaded):
            return 0
        tags = requests.get(f"{base_url()}/api/tags", timeout=5).json().get("models", [])
    except Exception:
        return 0
    for m in tags:
        if m.get("name") in (model, f"{model}:latest"):
            return int((m.get("size") or 0) / 1e6)
    return 0
