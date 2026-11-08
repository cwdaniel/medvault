"""The tool-calling loop: the model picks tools (Ollama native tool calls), the tools run, their
results go back, until the model answers in words. Every number in the reply should come from a
tool; the system prompt says so. Conversations are stored in chat_messages like the plain chat,
with the steps and view ops as JSON in `meta` on the assistant's rows."""
import json
import logging
import time

from .. import analysis, config, db, ollama_client
from . import tools

log = logging.getLogger("medvault.assistant")

MAX_ROUNDS = 8
HISTORY_TURNS = 20
SKIPPED = "(skipped because the step before it failed)"

RULES = (
    "You are MedVault's assistant: you help a patient look at their own medical scans in the MedVault "
    "app, which you work through tools. Rules:\n"
    "- Use the tools for every fact about the scans: which scans exist, what is mapped, sizes, volumes, "
    "dates, changes, what was found. Never state a size, volume, date or change you did not get from a "
    "tool in this conversation, and never invent findings. If a tool says there is no map or no finder, "
    "say so plainly and offer what the tool suggested.\n"
    "- Quote numbers exactly as the tools gave them, with units, and name the scan date you mean.\n"
    "- When the user refers to the scan on screen, 'this', 'here' or 'the spot I clicked', use the "
    "screen context below (no series_uid needed).\n"
    "- Prefer doing over asking: if the request is clear, call the tools and answer. Chain tools when "
    "needed (open the scan, then measure). Ask only when something is truly ambiguous.\n"
    "- Plain language, short answers. You are not a doctor and cannot diagnose: say so when it matters, "
    "and tell them to seek urgent care if something sounds urgent. Their doctor is the reference.\n"
    "- Reply in words only (no JSON) once you have what you need."
)


def _screen(ctx):
    ctx = ctx or {}
    lines = []
    uid = ctx.get("series_uid")
    if uid:
        s = tools.catalog.scan_summary(uid)
        if s:
            lines.append(f"Open scan: {s['description']} ({s['date']}, {s['modality']}, {s['images']} images, "
                         f"series_uid={uid}); structure maps: {', '.join(s['maps']) or 'none yet'}.")
        i = ctx.get("image_index")
        if isinstance(i, (int, float)):
            lines.append(f"Image shown: {int(i) + 1}.")
        lines.append("The 3D view is on." if ctx.get("in_3d") else "The 2D slice view is on.")
        if ctx.get("point_lps") or ctx.get("pixel"):
            lines.append("The user has clicked a spot on the scan (grow_at can measure the region there).")
        mid = ctx.get("measurement_id")
        if mid is not None:
            lines.append(f"A measurement's card is open: id {mid}.")
    else:
        lines.append("No scan is open (list_scans / open_scan to open one).")
    return "\n".join(lines)


def system_prompt(ctx):
    parts = [RULES]
    bg = analysis.patient_context(None, full=False)
    if bg:
        parts.append(bg)
    parts.append("What's on screen now:\n" + _screen(ctx))
    parts.append("Today: " + time.strftime("%Y-%m-%d"))
    return "\n\n".join(parts)


def history(conv_id):
    if conv_id is None:
        return []
    rows = db.rows("SELECT role, content FROM chat_messages WHERE conv_id=? ORDER BY id", (conv_id,))
    return [{"role": r["role"], "content": r["content"] or ""} for r in rows[-HISTORY_TURNS:]]


def _args(call):
    a = (call.get("function") or {}).get("arguments")
    if isinstance(a, str):
        try:
            a = json.loads(a) if a.strip() else {}
        except ValueError:
            a = {}
    return a if isinstance(a, dict) else {}


def run_turn(conv_id, message, ctx, on_step=None, model=None):
    """One user message -> the assistant's reply, with the steps (tool calls) it took and the
    view ops for the frontend. Raises OllamaError when the model can't be reached."""
    model = model or ollama_client.tool_model()
    if not model:
        raise ollama_client.OllamaError(
            f"No tool-capable model is installed. Run: ollama pull {config.TOOL_MODEL}")
    if conv_id is None:
        conv_id = (db.one("SELECT MAX(conv_id) m FROM chat_messages")["m"] or 0) + 1
    emit = on_step or (lambda s: None)
    msgs = [{"role": "system", "content": system_prompt(ctx)}] + history(conv_id)
    msgs.append({"role": "user", "content": message})
    steps, ops = [], []
    reply = ""
    for _ in range(MAX_ROUNDS):
        m = ollama_client.chat_tools(msgs, tools.TOOLS, model)
        calls = m.get("tool_calls") or []
        content = (m.get("content") or "").strip()
        msgs.append({"role": "assistant", "content": content, **({"tool_calls": calls} if calls else {})})
        if not calls:
            reply = content
            break
        failed = False
        for call in calls:
            name = (call.get("function") or {}).get("name") or ""
            args = _args(call)
            step = {"tool": name, "args": args, "title": tools.describe(name, args)}
            emit(dict(step))
            if failed:
                result = tools.err(SKIPPED)
            else:
                result = tools.run(name, args, ctx, progress=lambda t, s=step: emit({**s, "title": t}))
            if "error" in result:
                failed = True
                text = result["error"]
            else:
                text = result["text"]
                ops.extend(result.get("ops") or [])
            step = {**step, "text": text, "ok": "error" not in result, "done": True}
            steps.append({k: step[k] for k in ("tool", "args", "title", "text", "ok")})
            emit(step)
            payload = {"error": text} if "error" in result else {"result": text}
            msgs.append({"role": "tool", "content": json.dumps(payload, ensure_ascii=False), "tool_name": name})
    else:
        reply = (msgs[-1].get("content") if msgs[-1].get("role") == "assistant" else "") or ""
        if not reply:
            reply = "I took as many steps as I'm allowed for one message. " + (steps[-1]["text"] if steps else "")
    reply = analysis.clean_repeats(reply) if reply else ""
    if not reply:
        reply = steps[-1]["text"] if steps else "I have nothing to report."
    meta = json.dumps({"steps": steps, "ops": ops}, ensure_ascii=False)
    now = time.time()
    db.execute("INSERT INTO chat_messages(conv_id, role, content, created_at) VALUES (?,?,?,?)",
               (conv_id, "user", message, now))
    db.execute("INSERT INTO chat_messages(conv_id, role, content, created_at, meta) VALUES (?,?,?,?,?)",
               (conv_id, "assistant", reply, now + 0.001, meta))
    return {"conv_id": conv_id, "reply": reply, "steps": steps, "ops": ops, "model": model}
