"""Minimal Ollama client (chat with optional images)."""
import base64
import logging

import requests

from . import config

log = logging.getLogger("medvault.ollama")


class VisionUnsupported(RuntimeError):
    pass


class OllamaError(RuntimeError):
    pass


def status():
    """Report whether Ollama is up and whether the configured models exist / see images."""
    out = {"ok": False, "vision_model": config.VISION_MODEL, "text_model": config.TEXT_MODEL,
           "vision_ok": False, "text_ok": False, "installed": [], "message": ""}
    try:
        tags = requests.get(f"{config.OLLAMA_URL}/api/tags", timeout=5).json()
    except Exception as e:
        out["message"] = f"Ollama isn't reachable at {config.OLLAMA_URL} ({e.__class__.__name__}). Is it running?"
        return out
    out["ok"] = True
    names = [m.get("name") for m in tags.get("models", [])]
    out["installed"] = names

    def has(model):
        return model in names or f"{model}:latest" in names

    out["text_ok"] = has(config.TEXT_MODEL)
    if has(config.VISION_MODEL):
        try:
            info = requests.post(f"{config.OLLAMA_URL}/api/show",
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
         max_tokens=1200, history=None, num_ctx=8192):
    """One reply from the model. `history` = earlier [{role, content}] turns for a conversation.

    `max_tokens` caps the reply and `repeat_penalty` discourages the model from getting stuck
    repeating one sentence (which it otherwise does until it runs out of context)."""
    model = model or (config.VISION_MODEL if images else config.TEXT_MODEL)
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.extend({"role": m["role"], "content": m["content"]} for m in (history or []))
    user = {"role": "user", "content": prompt}
    if images:
        user["images"] = [base64.b64encode(b).decode() for b in images]
    msgs.append(user)
    try:
        r = requests.post(
            f"{config.OLLAMA_URL}/api/chat",
            json={"model": model, "messages": msgs, "stream": False,
                  "options": {"temperature": temperature, "num_ctx": num_ctx,
                              "num_predict": max_tokens, "repeat_penalty": 1.15,
                              "repeat_last_n": 256}},
            timeout=config.OLLAMA_TIMEOUT,
        )
    except requests.RequestException as e:
        raise OllamaError(f"Ollama request failed: {e}") from e
    if r.status_code != 200:
        txt = r.text
        if "image" in txt.lower() and ("missing" in txt.lower() or "not support" in txt.lower()):
            raise VisionUnsupported(
                f"{model} can't read images. Pull a vision model (e.g. 'ollama pull medgemma:4b') "
                f"and set MEDVAULT_VISION_MODEL in config.env.")
        raise OllamaError(f"Ollama error {r.status_code}: {txt[:300]}")
    return r.json().get("message", {}).get("content", "").strip()
