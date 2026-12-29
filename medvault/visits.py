"""Preparing for a doctor's visit: what somebody wrote in their own words becomes one page for the doctor.

The AI only puts their words in order. Medicines, allergies and the rest of the health info are copied from
what is stored, never written by the AI, and the page can be changed by hand afterwards."""
import io
import json
import logging
import time

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

from . import analysis, db, ollama_client, pains
from .compare.report_pdf import H1, H2, MARGIN, SMALL, WIDTH, _p, fmt_date, safe_filename
from .profiles import store as profile_store
from .profiles.guard import current_profile, found

log = logging.getLogger("medvault.visits")
router = APIRouter(prefix="/api/visits")

MAX_STORY = 10000
MAX_FIELD = 5000
FOOTER = "Prepared by the patient or their family with MedVault (AI-assisted, not a medical report)"

SYSTEM = (
    "You help a patient, or a relative who writes for them, prepare for a doctor's visit. You turn what they "
    "wrote into short notes that a busy doctor can read in a minute.\n"
    "Rules:\n"
    "- Use only what they wrote. Never add a symptom, date, number, name, cause or diagnosis of your own. If they "
    "suspect something themselves, write that they are worried about it.\n"
    "- Every fact they wrote about somebody's health has to be in the notes somewhere, also small ones: earlier "
    "tests and their results, relatives with something similar, habits, sleep, mood.\n"
    "- Keep their numbers, doses, dates and which side of the body.\n"
    "- Write short, plain, factual notes, without 'I' and without names.\n"
    "- What they didn't mention belongs in 'missing' only, never in the notes."
)
# The parts of the page: (name, is it a list, what the AI is told about it). Stored as text, a list with one
# item per line, so the page can simply be typed in.
PARTS = (
    ("concern", False, "The main reason for the visit in one short sentence: what, where, since when."),
    ("details", True, "Facts about the main reason, one per item: how it started, how often, how long, how bad, "
                      "what it feels like, what makes it better or worse, what else they noticed, what it keeps "
                      "them from doing, relatives who had the same."),
    ("tried", True, "What was already done about it, one per item: medicine with its dose, rest, earlier visits, "
                    "tests with their results, and whether it helped. Empty if they didn't say."),
    ("also", True, "Other, separate matters they want to bring up, one per item, each with its facts. Empty if "
                   "there are none."),
    ("questions", True, "What they want to know from the doctor, one clear question per item, most important "
                        "first. Only what they asked or wondered about."),
    ("hoping", False, "What they hope to get out of the visit, in one sentence. Empty if they didn't say."),
    ("missing", True, "Up to 5 short questions to the writer that this doctor will most likely ask and the text "
                      "doesn't answer yet, the most important for these complaints first, also about other "
                      "symptoms the doctor will want to know about."),
)
TEXTS = ("doctor", "visit_date", "story", *(name for name, _, _ in PARTS))
SCHEMA = {"type": "object", "required": [name for name, _, _ in PARTS],
          "properties": {name: {"type": "array", "items": {"type": "string"}} if many else {"type": "string"}
                         for name, many, _ in PARTS}}
HEALTH = (("conditions", "Conditions"), ("medications", "Medications"), ("allergies", "Allergies"),
          ("surgeries", "Surgeries"), ("family", "Family history"), ("other", "Other"))
ALWAYS = ("medications", "allergies")     # a doctor has to see it if these are blank


# the day of a visit in the health records is the one that counts: the hospital may have moved it
_SQL = "SELECT v.*, r.date AS moved FROM visits v LEFT JOIN records r ON r.id=v.record_id AND r.profile_id=v.profile_id "


def _row(v):
    moved = v.pop("moved") or ""
    return {**v, "visit_date": moved if len(moved) == 10 else v["visit_date"], "answers": json.loads(v["answers"] or "{}"),
            "with_pains": bool(v["with_pains"])}


def _lines(text):
    return [x.strip() for x in (text or "").split("\n") if x.strip()]


def _get(visit_id):
    v = _row(found(db.one(f"{_SQL} WHERE v.id=?", (visit_id,))))
    info = profile_store.get_info(v["profile_id"])
    v["health"] = [{"label": label, "value": info[k]} for k, label in HEALTH if info[k] or k in ALWAYS]
    v["pains"] = pains.current(v["profile_id"])
    return v


def _texts(body):
    """The parts of a visit that are in the request, checked."""
    out = {}
    for k in TEXTS:
        if k in body:
            v = "" if body[k] is None else body[k]
            if not isinstance(v, str):
                raise HTTPException(400, f"{k} must be text")
            if len(v) > (MAX_STORY if k == "story" else MAX_FIELD):
                raise HTTPException(400, "That's too long")
            out[k] = v
    if "with_pains" in body:
        out["with_pains"] = int(bool(body["with_pains"]))
    if "answers" in body:
        a = body["answers"]
        if not isinstance(a, dict) or len(a) > 200 or not all(isinstance(x, str) and len(x) <= MAX_FIELD for x in [*a, *a.values()]):
            raise HTTPException(400, "answers must be {question: answer}")
        out["answers"] = json.dumps(a, ensure_ascii=False)
    return out


def _store(visit_id, values):
    values = {**values, "updated_at": time.time()}
    with db.conn() as c:
        if not c.execute(f"UPDATE visits SET {', '.join(f'{k}=?' for k in values)} WHERE id=?",
                         (*values.values(), visit_id)).rowcount:
            found(None)


@router.get("")
def list_visits(pid: int = Depends(current_profile)):
    out = []
    for v in map(_row, db.rows(f"{_SQL} WHERE v.profile_id=? ORDER BY v.id DESC", (pid,))):
        asked = _lines(v["questions"])
        out.append({**{k: v[k] for k in ("id", "doctor", "visit_date", "concern", "record_id", "updated_at")}, "story": (v["story"] or "")[:120],
                    "first": asked[0] if asked else "", "questions": len(asked), "asked": len(v["answers"])})
    return out


@router.get("/for/{record_id}")
def of_record(record_id: int):
    """What was written for a visit in the health records: {page}, null if nothing was."""
    v = db.one("SELECT id FROM visits WHERE record_id=? ORDER BY id", (record_id,))
    return {"page": _get(v["id"]) if v else None}


@router.post("/for/{record_id}")
def for_record(record_id: int, pid: int = Depends(current_profile)):
    """The page of that visit, a new one if there is none yet."""
    page = of_record(record_id)["page"]
    if page:
        return page
    r = found(db.one("SELECT date, doctor FROM records WHERE id=? AND kind='visit' AND profile_id=?", (record_id, pid)))
    return _get(found(db.insert_for_profile("visits", {
        **dict.fromkeys(TEXTS, ""), "doctor": r["doctor"], "visit_date": r["date"] if len(r["date"]) == 10 else "", "record_id": record_id,
        "profile_id": pid, "created_at": time.time(), "updated_at": time.time()})))


@router.post("")
def create(body: dict = Body(...), pid: int = Depends(current_profile)):
    now = time.time()
    return _get(found(db.insert_for_profile("visits", {
        **dict.fromkeys(TEXTS, ""), **_texts(body), "profile_id": pid, "created_at": now, "updated_at": now})))


@router.get("/{visit_id}")
def get(visit_id: int):
    return _get(visit_id)


@router.put("/{visit_id}")
def save(visit_id: int, body: dict = Body(...)):
    _store(visit_id, _texts(body))
    return _get(visit_id)


@router.delete("/{visit_id}")
def delete(visit_id: int):
    db.execute("DELETE FROM visits WHERE id=?", (visit_id,))
    return {"ok": True}


# ---- the AI --------------------------------------------------------------------------------------

@router.post("/{visit_id}/write")
def write(visit_id: int):
    """Have the AI write the page anew from the story."""
    v = _get(visit_id)
    story = v["story"].strip()
    asked = [q for q in _lines(v["questions"]) if q not in story]       # those that are only on the list stay
    if asked:
        story = f"{story}\n\nI want to ask:\n" .lstrip() + "\n".join(f"- {q}" for q in asked)
    if v["with_pains"] and v["pains"]:
        story = f"{story}\n\nWhere it hurts, as they marked it on a figure of the body (their own left and right):\n".lstrip() + "\n".join(f"- {p['text']}" for p in v["pains"])
    if not story:
        raise HTTPException(400, "Write down what's going on first")
    try:
        page = write_page(story, analysis.patient_context(v["profile_id"], full=False))
    except ollama_client.OllamaError as e:
        raise HTTPException(503, str(e)) from e
    _store(visit_id, page)
    return _get(visit_id)


def write_page(story, who=""):
    prompt = (f"{who}\n\n" if who else "") + (
        f'What they wrote:\n"""\n{story.strip()}\n"""\n\nFill in:\n'
        + "\n".join(f"- {name}: {what}" for name, _, what in PARTS)
        + "\n\nThe conditions, medicines, allergies and operations in their health record are added to the page "
          "separately, so don't ask for those in 'missing'.")
    answer = ollama_client.chat(prompt, system=SYSTEM, max_tokens=2500, schema=SCHEMA, wait=False)
    try:
        got = json.loads(answer)
        return {name: _tidy(got.get(name), many) for name, many, _ in PARTS}
    except (ValueError, AttributeError) as e:
        log.warning("the AI's page couldn't be read: %s", e)
        raise ollama_client.OllamaError("The AI didn't finish the page. Try again.") from e


def _tidy(value, many):
    items = value if isinstance(value, list) else [value]
    lines = (" ".join(str(x or "").replace("**", "").split()).lstrip("-• ") for x in items)
    return ("\n" if many else " ").join(x for x in lines if x)[:MAX_FIELD]


# ---- on paper ------------------------------------------------------------------------------------

@router.get("/{visit_id}/pdf")
def pdf(visit_id: int):
    v = _get(visit_id)
    person = profile_store.get_profile(v["profile_id"]) or {}
    name = safe_filename(f"Visit prep - {person.get('name') or ''}")
    return Response(build_pdf(v, person.get("name") or "", profile_store.get_info(v["profile_id"])),
                    media_type="application/pdf",
                    headers={"Cache-Control": "no-store", "Content-Disposition": f'inline; filename="{name}.pdf"'})


def build_pdf(v, name, info):
    age = analysis._age_at(None, info)
    who = [name, f"age {age}" if age is not None else "", info["sex"]]
    line = [f"Born {fmt_date(info['dob'])}" if info["dob"] else "",
            f"Visit on {v['visit_date']}" if v["visit_date"] else "", f"With {v['doctor']}" if v["doctor"] else ""]
    story = [_p("Visit prep: " + ", ".join(x for x in who if x), H1), _p("    ".join(x for x in line if x), SMALL)]

    def part(title, text, numbered=False, bullets=True):
        lines = [x.strip() for x in text.split("\n") if x.strip()]
        if lines:
            story.append(Paragraph(title, H2))
        for n, x in enumerate(lines, 1):
            story.append(_p(f"{n}. {x}" if numbered else f"• {x}" if bullets else x))
    part("Main concern", v["concern"], bullets=False)
    if v["with_pains"] and v["pains"]:
        story.append(Paragraph("Where it hurts", H2))
        body = pains.chart(v["pains"], pains.figure_of(v["profile_id"], v["pains"]), 3.1 * inch)
        story.append(Table([[body, [_p(f"{n}. {p['text']}") for n, p in enumerate(v["pains"], 1)]]], colWidths=[body.width + 8, WIDTH - body.width - 8],
                           style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (0, 0), 0)]))
    part("Details", v["details"])
    part("Already tried", v["tried"])
    part("Also to discuss", v["also"])
    part("Questions", v["questions"], numbered=True)
    part("Hoping to get from this visit", v["hoping"], bullets=False)
    part("Health info", "\n".join(f"{h['label']}: {'; '.join(h['value'].splitlines()) or 'not filled in'}"
                                  for h in v["health"]))
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 8)
        canvas.drawString(MARGIN, 0.35 * inch, FOOTER)
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN,
                      bottomMargin=MARGIN, title="Visit prep", author="MedVault (patient-prepared)"
                      ).build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
