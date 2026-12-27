"""FastAPI router: POST /api/assistant/chat (NDJSON stream of steps, then the reply) and
GET /api/assistant/status."""
import json
import logging
import queue
import threading

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from .. import analysis, config, ollama_client
from ..profiles.guard import current_profile, not_found
from . import agent, tools

log = logging.getLogger("medvault.assistant.api")
router = APIRouter(prefix="/api/assistant")

NO_MODEL = "No tool-capable model is installed. Run: ollama pull {model}"


@router.get("/status")
def status():
    model = ollama_client.tool_model()
    return {"model": model, "ok": model is not None, "wanted": config.TOOL_MODEL, "tools": tools.TOOL_NAMES}


def chat_refused(e):
    """The answer when a conversation can't be continued (both chat endpoints)."""
    if isinstance(e, analysis.ChatNotFound):
        return not_found()
    return JSONResponse({"detail": str(e), "error": str(e)}, 409)


def _line(obj):
    return json.dumps(obj, ensure_ascii=False) + "\n"


@router.post("/chat")
def chat(body: dict = Body(...), pid: int = Depends(current_profile)):
    """{conv_id?, message, context?} -> NDJSON lines: {"step": {...}} as tools start / finish,
    then {"done": {conv_id, reply, steps, ops}} (or {"error": "..."})."""
    message = (body.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "Type a message first")
    conv_id = body.get("conv_id")
    try:  # before the stream starts: once it has, the answer is already 200
        analysis.check_chat(pid, conv_id)
    except (analysis.ChatNotFound, analysis.ChatLocked) as e:
        return chat_refused(e)
    model = ollama_client.tool_model()
    if not model:
        raise HTTPException(503, NO_MODEL.format(model=config.TOOL_MODEL))
    ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    q = queue.Queue()

    def work():
        try:
            out = agent.run_turn(pid, conv_id, message, ctx,
                                 on_step=lambda s: q.put({"step": s}), model=model)
            q.put({"done": out})
        except Exception as e:  # the stream has started: the error travels as a line
            log.exception("assistant turn failed")
            q.put({"error": str(e)})
        q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def gen():
        while True:
            item = q.get()
            if item is None:
                return
            yield _line(item)

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
