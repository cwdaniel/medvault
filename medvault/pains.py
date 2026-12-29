"""Where it hurts: spots somebody marked on a figure of the body, what each is like, and how its strength changed.

The figures are drawn by tools/body-models/build.py: in 3D for the page (web/public/body), and flat, from the front and the back, for
paper (body/). Both have the same areas. `_l` and `_r` are the patient's own left and right."""
import json
import math
import re
import time
from datetime import date
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException
from reportlab.graphics.shapes import Circle, Drawing, Polygon, String
from reportlab.lib.colors import Color, HexColor, white

from . import db
from .profiles import store as profile_store
from .profiles.guard import current_profile, found

router = APIRouter(prefix="/api/pains")

HERE = Path(__file__).resolve().parent / "body"
FIGURES = ("male", "female")
SMALLER = 0.935     # the woman's figure is the man's, this much smaller: a spot on one is there on the other
AREAS = {f: {a["id"]: a["name"] for a in json.loads((HERE / f"regions-{f}.json").read_text("utf-8"))} for f in FIGURES}
WORDS = ((0, "no pain"), (3, "mild"), (6, "moderate"), (9, "severe"), (10, "worst possible"))


# ---- what is stored ------------------------------------------------------------------------------

def _row(r):
    out = {**r, **{k: json.loads(r[k]) if r[k] else empty for k, empty in (("spot", None), ("types", []), ("levels", {}))}}
    out["name"] = AREAS[out["figure"]].get(out["region"], out["region"])
    return {**out, "text": told(out)}


def told(p):
    """One pain in a line, for a doctor or the AI."""
    word = next(w for most, w in WORDS if p["level"] <= most)
    before = [(day, n) for day, n in sorted(p["levels"].items()) if n != p["level"]]
    about = [f"{p['level']} of 10 ({word})" + (f", was {before[-1][1]} on {before[-1][0]}" if before else ""), ", ".join(p["types"]).lower(),
             f"since about {p['since']}" if p["since"] else "", p["often"].lower(), " ".join(p["note"].split()),
             f"gone since {p['ended']}" if p["ended"] else ""]
    return f"{p['name']}: " + "; ".join(x for x in about if x)


def listed(pid):
    return [_row(r) for r in db.rows("SELECT * FROM pains WHERE profile_id=? ORDER BY id", (pid,))]


def current(pid):
    return [p for p in listed(pid) if not p["ended"]]


def figure_of(pid, rows):
    """The figure to show: by what Health info says, else the one that was marked last."""
    sex = (profile_store.get_info(pid).get("sex") or "").lower()
    return sex if sex in FIGURES else rows[-1]["figure"] if rows else "female"


def _texts(body, now=None):
    """What a request says about a pain, checked, as it is stored. now: the pain so far."""
    def bad(what):
        raise HTTPException(400, what)
    out = {}
    for k, most in (("since", 10), ("often", 60), ("note", 2000)):
        if k in body:
            if not isinstance(body[k], str) or len(body[k]) > most:
                bad(f"{k} must be a text of up to {most} characters")
            out[k] = body[k]
    if out.get("since") and not re.fullmatch(r"\d{4}-\d\d-\d\d", out["since"]):
        bad("since must be a day")
    if "types" in body:
        if not isinstance(body["types"], list) or len(body["types"]) > 20 or not all(isinstance(t, str) and len(t) <= 40 for t in body["types"]):
            bad("types must be a list of words")
        out["types"] = json.dumps(body["types"], ensure_ascii=False)
    if "level" in body:
        if type(body["level"]) is not int or not 0 <= body["level"] <= 10:
            bad("level must be 0 to 10")
        out["level"] = body["level"]
        out["levels"] = json.dumps({**(now["levels"] if now else {}), date.today().isoformat(): body["level"]})
    if "ended" in body:
        out["ended"] = date.today().isoformat() if body["ended"] else ""
    if "region" in body or not now:
        figure, spot = body.get("figure"), body.get("spot")
        if figure not in FIGURES or not isinstance(body.get("region"), str) or body["region"] not in AREAS[figure]:
            bad("Unknown area")
        if spot is not None:
            try:
                spot = {k: [round(float(x), 4) for x in spot[k]] for k in ("p", "n")}
            except (TypeError, ValueError, KeyError, OverflowError):
                bad("spot must be a point and its direction")
            if any(len(v) != 3 or not all(math.isfinite(x) and abs(x) <= 3 for x in v) for v in spot.values()):
                bad("spot must be on the body")
        out |= {"figure": figure, "region": body["region"], "spot": json.dumps(spot) if spot else None}
    return out


@router.get("")
def list_pains(pid: int = Depends(current_profile)):
    rows = listed(pid)
    return {"pains": rows, "figure": figure_of(pid, rows), "areas": AREAS}


@router.post("")
def add(body: dict = Body(...), pid: int = Depends(current_profile)):
    now = time.time()
    new = {"since": "", "often": "", "note": "", "types": "[]", "ended": "", **_texts({"level": 5, **body})}
    return get(found(db.insert_for_profile("pains", {**new, "profile_id": pid, "created_at": now, "updated_at": now})))


def get(pain_id):
    return _row(found(db.one("SELECT * FROM pains WHERE id=?", (pain_id,))))


@router.put("/{pain_id}")
def change(pain_id: int, body: dict = Body(...)):
    values = {**_texts(body, get(pain_id)), "updated_at": time.time()}
    db.execute(f"UPDATE pains SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), pain_id))
    return get(pain_id)


@router.delete("/{pain_id}")
def delete(pain_id: int):
    db.execute("DELETE FROM pains WHERE id=?", (pain_id,))
    return {"ok": True}


# ---- in the records ------------------------------------------------------------------------------

_BELLY, _HEAD, _ARM = "abdomen abdominal stomach belly bowel", "head headache headaches migraine migraines brain", "arm arms"
_HAND, _FOOT, _LEG, _BACK = "hand hands finger fingers thumb", "foot feet toe toes heel", "leg legs", "back lumbar thoracic spine spinal disc"
_SAID = {"back": _BACK, "spine": _BACK, "sacrum": f"{_BACK} tailbone sacrum", "scapula": "shoulder scapula back", "trapezius": "shoulder neck cervical", "neck": "neck throat cervical thyroid",
         "buttock": "buttock hip sciatica sciatic", "hip": "hip hips", "genital": "genital pelvis pelvic", "crown": _HEAD, "head": _HEAD, "forehead": _HEAD, "temple": _HEAD,
         "cheek": "face facial sinus", "jaw": "jaw tooth teeth", "mouth": "mouth tooth teeth", "nose": "nose nasal sinus", "eye": "eye eyes vision retina retinal", "ear": "ear ears hearing",
         "epigastric": _BELLY, "hypochondriac": f"{_BELLY} liver gallbladder", "umbilical": _BELLY, "suprapubic": f"{_BELLY} bladder pelvic", "iliac": f"{_BELLY} groin", "flank": f"{_BELLY} kidney kidneys",
         "chest": "chest heart lung lungs rib ribs breast", "sternum": "chest heart sternum", "collarbone": "collarbone clavicle shoulder", "shoulder": "shoulder shoulders rotator",
         "upperarm": _ARM, "forearm": f"{_ARM} forearm", "elbow": "elbow elbows", "wrist": "wrist wrists carpal", "hand": _HAND, "palm": _HAND, "finger": _HAND, "thumb": _HAND,
         "thigh": f"{_LEG} thigh", "calf": f"{_LEG} calf", "shin": f"{_LEG} shin", "knee": "knee knees meniscus", "ankle": "ankle ankles", "foot": _FOOT, "sole": _FOOT, "heel": _FOOT, "toe": _FOOT, "toes": _FOOT}


def words(region):
    """What doctors' notes and reports call this part of the body."""
    return _SAID[region.split("_")[0]].split()


# ---- on paper ------------------------------------------------------------------------------------

W, H, PIXEL = 916, 1550, 0.0012       # of the flat charts, and how many metres one of their units is


@lru_cache
def _shapes(figure, side):
    """{area: [its outlines as [x, y, x, y ...]]} on a flat chart, y from the bottom."""
    svg = (HERE / f"body-{figure}-{side}.svg").read_text("utf-8")
    return {m[1]: [[v for x, y in re.findall(r"(-?\d+) (-?\d+)", part) for v in (int(x), H - int(y))] for part in m[2].split("Z") if part]
            for m in re.finditer(r'<path id="(\w+)"[^>]* d="([^"]+)"', svg)}


def _where(p, figure):
    """(side, x, y) of a pain on the flat charts."""
    if p["spot"]:
        (x, y, _), normal = p["spot"]["p"], p["spot"]["n"]
        size = {"male": 1, "female": SMALLER}
        k = size[figure] / size[p["figure"]]
        back = normal[2] < 0
        return "back" if back else "front", ((-x if back else x) * k + 0.55) / PIXEL, H - (1.82 - y * k) / PIXEL
    side = "front" if p["region"] in _shapes(figure, "front") else "back"
    line = max(_shapes(figure, side).get(p["region"]) or [[W / 2, H / 2]], key=len)
    return side, sum(line[::2]) / len(line[::2]), sum(line[1::2]) / len(line[1::2])


def chart(rows, figure, height):
    """The body from the front and the back, with these pains numbered on it."""
    k = height / H
    d = Drawing(2 * W * k, height + 12)
    levels = {}
    for p in rows:
        levels[p["region"]] = max(p["level"], levels.get(p["region"], 0))
    for n, side in enumerate(("front", "back")):
        left = n * W * k
        for area, outlines in _shapes(figure, side).items():
            t = levels.get(area, 0) / 10
            fill = Color(0.96 - 0.14 * t, 0.72 - 0.55 * t, 0.62 - 0.49 * t) if area in levels else HexColor("#e9e5e0")
            for line in outlines:
                d.add(Polygon([left + v * k if i % 2 == 0 else v * k for i, v in enumerate(line)], fillColor=fill, strokeColor=HexColor("#9a928a"), strokeWidth=0.3))
        d.add(String(left + W * k / 2, height + 2, side.capitalize(), textAnchor="middle", fontSize=8))
        for x, own in ((0.13, "right" if side == "front" else "left"), (0.87, "left" if side == "front" else "right")):
            d.add(String(left + W * k * x, height * 0.9, own, textAnchor="middle", fontSize=6.5, fillColor=HexColor("#555555")))
        for i, p in enumerate(rows, 1):
            where, x, y = _where(p, figure)
            if where == side:
                d.add(Circle(left + x * k, y * k, 5.5, fillColor=HexColor("#8f1712"), strokeColor=white, strokeWidth=0.8))
                d.add(String(left + x * k, y * k - 2.6, str(i), textAnchor="middle", fontSize=7.5, fontName="Helvetica-Bold", fillColor=white))
    return d
