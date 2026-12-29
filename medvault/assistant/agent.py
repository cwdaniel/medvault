"""The tool-calling loop: the model picks tools (Ollama native tool calls), the tools run, their
results go back, until the model answers in words. Every number in the reply should come from a
tool; the system prompt says so. Conversations are stored in chat_messages like the plain chat,
with the steps and view ops as JSON in `meta` on the assistant's rows."""
import json
import logging
import re
import time

from .. import analysis, config, db, ollama_client
from ..measure import store as measure_store
from . import catalog, tools

log = logging.getLogger("medvault.assistant")

MAX_ROUNDS = 8
HISTORY_TURNS = 20
SKIPPED = "(skipped because the step before it failed)"

# A request that needs a tool (an action, or a fact only a tool knows). When the model answers
# one of these without calling any tool, it is reminded once and asked again - small models like
# to say "done" or "nothing found" instead of acting, and every such reply would teach the next
# turn to do the same.
ACTION_RE = re.compile(
    r"\b(open|show|hide|display|colou?r|highlight|focus|zoom|close[- ]?up|fly|find|look for|search|detect|"
    r"check for|any(thing)? (wrong|abnormal|unusual)|tumou?rs?|nodules?|cysts?|lesions?|bleeds?|mass(es)?|"
    r"measure|how (big|large|long|wide)|size|volume|diameter|grow|compare|chang(e|ed)|grown|shrunk|"
    r"over time|between|since|map|segment|structures?|scans?|3d|2d|slice|image|"
    r"labs?|blood|cholesterol|test results?|my results?|visits?|appointments?|medications?|medicines?|vaccin\w+|"
    r"my records?|journey|timeline|missed|waiting (for|on)|follow[- ]?ups?|referrals?)\b", re.I)
NUDGE = ("You answered without calling any tool, but this request needs one (an action on the screen, "
         "or a fact only a tool can give). Do not describe or assume a result: call the right tool now "
         "- for anything abnormal (tumors, nodules, cysts, lesions, bleeds, masses, 'anything wrong') "
         "that is find_abnormalities; for lab results lab_results; for visits, doctors, notes and other tests "
         "search_records - then answer from what it returned.")

RULES = (
    "You are MedVault's assistant: you help a patient look at their own medical scans and understand their "
    "health records (visits, lab results, tests, notes, medicines) in the MedVault app, which you work "
    "through tools. Rules:\n"
    "- Use lab_results and search_records for every fact about their health records, and read_record before "
    "you explain a visit or report. Give the date of what you quote, and say so when a tool marks something as "
    "read by AI and not checked: they should compare it with the original.\n"
    "- For how something developed, a timeline, what a doctor thinks of the patient, what was missed or is still open, use health_journey. "
    "Pass on a doctor's view as that doctor's view, with their words, and neither defend nor dismiss it.\n"
    "- For what a picture in a document shows (photos of the retina, an EKG, ultrasound pictures) use look_at_document, and pass on that "
    "it is an AI's impression their eye doctor or other doctor has to confirm.\n"
    "- Use the tools for every fact about the scans: which scans exist, what is mapped, sizes, volumes, "
    "dates, changes, what was found. Never state a size, volume, date or change you did not get from a "
    "tool in this conversation, and never invent findings. If a tool says there is no map or no finder, "
    "say so plainly and offer what the tool suggested.\n"
    "- Every action on the screen happens ONLY through a tool call in this turn: opening a scan "
    "(open_scan), showing / hiding / colouring structures in 3D (show_structures), moving the view "
    "(focus_on, close_up), measuring (measure_structure, grow_at), looking for anything abnormal — "
    "tumors, nodules, cysts, lesions, bleeds, masses, 'anything wrong' (find_abnormalities), comparing dates "
    "(compare_over_time). Never say you did or found something unless a tool in this turn did it. "
    "Earlier turns' tool results are not in your memory: call the tool again rather than recalling.\n"
    "- Quote numbers exactly as the tools gave them, with units, and name the scan date you mean.\n"
    "- When the user refers to the scan on screen, 'this', 'here' or 'the spot I clicked', use the "
    "screen context below (no series_uid needed).\n"
    "- Prefer doing over asking: if the request is clear, call the tools and answer. Chain tools when "
    "needed (open the scan, then measure). Ask only when something is truly ambiguous.\n"
    "- Plain language, short answers. You are not a doctor and cannot diagnose: say so when it matters, "
    "and tell them to seek urgent care if something sounds urgent. Their doctor is the reference.\n"
    "- Reply in words only (no JSON) once you have what you need."
)


def _screen(pid, ctx):
    ctx = ctx or {}
    lines = []
    uid = ctx.get("series_uid")
    s = catalog.scan_summary(pid, uid) if uid else None   # the browser names it: it may not be pid's
    if s:
        lines.append(f"Open scan: {s['description']} ({s['date']}, {s['modality']}, {s['images']} images, "
                     f"series_uid={uid}); structure maps: {', '.join(s['maps']) or 'none yet'}.")
        i = ctx.get("image_index")
        if isinstance(i, (int, float)):
            lines.append(f"Image shown: {int(i) + 1}.")
        lines.append("The 3D view is on." if ctx.get("in_3d") else "The 2D slice view is on.")
        if ctx.get("point_lps") or ctx.get("pixel"):
            lines.append("The user has clicked a spot on the scan (grow_at can measure the region there).")
        # the browser names this one too: only one of pid's own reaches the model, by our id for it
        mid = next((m["id"] for m in measure_store.list_for_profile(pid)
                    if m["id"] == ctx.get("measurement_id")), None)
        if mid is not None:
            lines.append(f"A measurement's card is open: id {mid}.")
    else:
        lines.append("No scan is open (list_scans / open_scan to open one).")
    return "\n".join(lines)


def system_prompt(pid, ctx):
    parts = [RULES]
    bg = analysis.patient_context(pid, full=False)
    if bg:
        parts.append(bg)
    parts.append("What's on screen now:\n" + _screen(pid, ctx))
    parts.append("Today: " + time.strftime("%Y-%m-%d"))
    return "\n\n".join(parts)


def history(pid, conv_id):
    analysis.check_chat(pid, conv_id)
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


def run_turn(pid, conv_id, message, ctx, on_step=None, model=None):
    """One user message -> the assistant's reply, with the steps (tool calls) it took and the
    view ops for the frontend. Raises OllamaError when the model can't be reached."""
    # the screen context comes from the browser, which doesn't get to say whose records these are
    ctx = {**(ctx or {}), "profile_id": pid}
    model = model or ollama_client.tool_model()
    if not model:
        raise ollama_client.OllamaError(
            f"No tool-capable model is installed. Run: ollama pull {config.TOOL_MODEL}")
    emit = on_step or (lambda s: None)
    msgs = [{"role": "system", "content": system_prompt(pid, ctx)}] + history(pid, conv_id)
    msgs.append({"role": "user", "content": message})
    steps, ops, cards = [], [], []
    reply = ""
    nudged = False
    for _ in range(MAX_ROUNDS):
        m = ollama_client.chat_tools(msgs, tools.TOOLS, model, tell=lambda text: emit({"tool": "", "title": text}))
        calls = m.get("tool_calls") or []
        content = (m.get("content") or "").strip()
        if not calls and not steps and not nudged and ACTION_RE.search(message):
            # answered an action request from thin air: one reminder, then ask again
            nudged = True
            msgs.append({"role": "system", "content": NUDGE})
            continue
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
                for c in result.get("cards") or []:  # once each, in the order they came up
                    if not any(x["kind"] == c["kind"] and x["id"] == c["id"] for x in cards):
                        cards.append(c)
            step = {**step, "text": text, "ok": "error" not in result, "done": True}
            steps.append({k: step[k] for k in ("tool", "args", "title", "text", "ok")})
            emit(step)
            payload = {"error": text} if "error" in result else {"result": text}
            msgs.append({"role": "tool", "content": json.dumps(payload, ensure_ascii=False), "tool_name": name})
    else:
        reply = (msgs[-1].get("content") if msgs[-1].get("role") == "assistant" else "") or ""
        if not reply:
            reply = "I took as many steps as I'm allowed for one message. " + (steps[-1]["text"] if steps else "")
    if not reply:
        reply = steps[-1]["text"] if steps else "I have nothing to report."
    cards = with_scan_card(pid, ops, cards)
    meta = json.dumps({"steps": steps, "ops": ops, "cards": cards}, ensure_ascii=False)
    now = time.time()
    conv_id = db.save_turn(pid, conv_id, [("user", message, now, None),
                                          ("assistant", reply, now + 0.001, meta)])
    return {"conv_id": conv_id, "reply": reply, "steps": steps, "ops": ops, "cards": cards, "model": model}


# ---------------------------------------------------------------------------
# cards: what a reply leaves behind in the conversation so the result can be reopened later

def scan_card(pid, ops):
    """A card for the scan a reply opened (its first open_series op): the image it landed on,
    the scan's name and date. A click replays the reply's ops. None if nothing was opened, or the
    scan isn't pid's."""
    for o in ops or []:
        if o.get("op") == "open_series" and o.get("series_uid"):
            s = catalog.scan_summary(pid, o["series_uid"])
            if not s:
                return None
            return {"kind": "scan", "series_uid": o["series_uid"], "study_uid": s["study_uid"],
                    "image_index": o.get("image_index"), "label": s["description"], "text": s["date"]}
    return None


def with_scan_card(pid, ops, cards):
    """The scan card first, then the measurement cards (never two scan cards)."""
    cards = [c for c in (cards or []) if c.get("kind") != "scan"]
    sc = scan_card(pid, ops)
    return ([sc] if sc else []) + cards


def backfill_cards(pid, rows):
    """Older replies were saved without cards (meta has steps and ops only). Give them cards
    from what they did: the scan they opened and the measurements created during that turn
    (between the user's message and the reply), then store them so this runs once per row.
    `rows` are chat_messages rows with id, role, created_at and meta already parsed."""
    prev_t = 0.0
    for r in rows:
        m = r.get("meta")
        # cards are stored: a reply about another person's scan is left for them to fill in
        theirs = isinstance(m, dict) and any(
            db.profile_of_series(o.get("series_uid")) not in (None, pid)
            for o in m.get("ops") or [] if o.get("op") == "open_series")
        if r.get("role") == "assistant" and isinstance(m, dict) and not theirs and (
                "cards" not in m or (not any(c.get("kind") == "scan" for c in m["cards"])
                                     and scan_card(pid, m.get("ops")))):
            sc = scan_card(pid, m.get("ops"))
            if "cards" in m:  # saved with measurement cards only (before scan cards): add the scan
                cards = m["cards"]
            else:
                cards = []
                uids = {o["series_uid"] for o in m.get("ops") or [] if o.get("op") == "open_series" and o.get("series_uid")}
                for mm in measure_store.list_for_study(sc["study_uid"]) if sc and uids else []:
                    if mm["series_uid"] in uids and prev_t < (mm.get("created_at") or 0) <= (r.get("created_at") or 0) + 1:
                        cards.append(tools.card(mm))
            m["cards"] = with_scan_card(pid, m.get("ops"), cards)
            try:
                db.execute("UPDATE chat_messages SET meta=? WHERE id=?", (json.dumps(m, ensure_ascii=False), r["id"]))
            except Exception:
                log.exception("couldn't save backfilled cards for chat row %s", r.get("id"))
        prev_t = r.get("created_at") or prev_t
    return rows
