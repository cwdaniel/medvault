"""ReportLab PDF of a saved comparison report (US Letter, greyscale-friendly).

All user text goes through `_p`, which XML-escapes it for Paragraph markup (AI text goes through
`_ai_p`: escaped first, then **bold** becomes <b>). A comparison that is missing or can't be
rendered prints its heading plus why: no longer available / still being prepared / couldn't be
prepared. Every image is captioned with its own date, series description and scanner, and every
item says what kind of pairing it is (when not identical) and how the images were processed."""
import io
import logging
import re
import time
from xml.sax.saxutils import escape

import numpy as np
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

from .. import db
from ..measure import api as measure_api, render as measure_render, store as measure_store
from ..profiles import store as profile_store
from ..tags import mapping as tag_mapping, render as tag_render, store as tag_store
from ..views import store as views_store
from . import render, store

log = logging.getLogger(__name__)

FOOTER = "Prepared by the patient with MedVault (AI-assisted, not a medical report)"
CAVEAT = ("These scans were made on different machines. MRI brightness depends on the scanner, "
          "so unless noted otherwise images were aligned and brightness-matched before "
          "comparison. Differences in overall brightness are expected and are not, by themselves, "
          "a change.")
UNAVAILABLE = "This comparison is no longer available."
NOT_READY = "This comparison is still being prepared."
FAILED = "This comparison couldn't be prepared."
KIND_LINE = {
    "related": "Related technique, not identical — compare structures, not brightness",
    "manual": "Paired by the patient — not checked to be the same sequence",
    "adc": "Quantitative ADC map — values shown as measured, not brightness-matched",
}
MARGIN = 0.6 * inch
WIDTH = letter[0] - 2 * MARGIN
GAP = 0.12 * inch
MAX_PX = 1024
MAX_IMG_H = 3.4 * inch

_ss = getSampleStyleSheet()
BODY = ParagraphStyle("body", parent=_ss["BodyText"], fontSize=9.5, leading=12.5)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8, leading=10,
                       textColor=colors.HexColor("#333333"))
CAP = ParagraphStyle("cap", parent=SMALL, alignment=1)
H1 = ParagraphStyle("h1", parent=_ss["Title"], fontSize=20, leading=24, alignment=0)
H2 = ParagraphStyle("h2", parent=_ss["Heading2"], fontSize=12, spaceBefore=12, spaceAfter=4,
                    keepWithNext=1)
WARN = ParagraphStyle("warn", parent=BODY, fontName="Helvetica-Bold")
KIND = ParagraphStyle("kind", parent=BODY, fontName="Helvetica-Bold", spaceAfter=3)


def _p(text, style=BODY):
    """Paragraph from untrusted text (escaped; newlines kept)."""
    return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), style)


_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.S)


def ai_markup(text):
    """AI text as Paragraph markup: escaped first, then **x** -> <b>x</b>, newlines kept."""
    return _BOLD.sub(r"<b>\1</b>", escape(str(text or ""))).replace("\n", "<br/>")


def _ai_p(text, style=BODY):
    return Paragraph(ai_markup(text), style)


class _Unavailable(Exception):
    """The item can't be drawn; str(e) is what the PDF says instead."""


def fmt_date(d):
    d = str(d or "").strip()
    if re.fullmatch(r"\d{8}", d):
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return d


def _split_scanner(label):
    m = re.search(r"\s*(\d+(?:\.\d+)?\s*T)$", label or "")
    if m:
        return (label[:m.start()].strip(), m.group(1).replace(" ", ""))
    return (label or "", "")


def safe_filename(title):
    s = re.sub(r"[^A-Za-z0-9 ._()-]+", "_", str(title or "")).strip(" ._")
    return (s or "report")[:80]


# ---- data gathering ----------------------------------------------------------------------------

def _series_study(uid):
    return db.one("SELECT st.* FROM series s JOIN studies st ON st.study_uid=s.study_uid "
                  "WHERE s.series_uid=?", (uid,))


def _scanner_for(s, uid, is_ref):
    for m in (s or {}).get("members") or []:
        info = m.get("info") or {}
        if is_ref:
            if info.get("ref_scanner"):
                return info["ref_scanner"]
        elif m["series_uid"] == uid and info.get("mov_scanner"):
            return info["mov_scanner"]
    return ""


def _linked_series(it):
    """Series a measurement / view / capture block shows (its own and its chain's)."""
    kind, out = it.get("kind"), []
    if kind == "measurement":
        m = measure_store.get(it["measurement_id"]) if it.get("measurement_id") else None
        if m:
            out += [e["series_uid"] for e in measure_api.chain_entries(m["id"])]
    elif kind == "view":
        v = views_store.get_view(it["view_id"]) if it.get("view_id") else None
        out += [v["series_uid"]] if v else []
    c = views_store.get_capture(it["capture_id"]) if it.get("capture_id") else None
    out += [c["series_uid"]] if c else []
    return list(dict.fromkeys(out))


def _studies(items, tagctx=None):
    """Distinct studies of every reference/earlier series in the report, oldest first."""
    seen = {}
    for it in items:
        if it.get("kind") in ("measurement", "view", "capture"):
            for uid in _linked_series(it):
                st = _series_study(uid)
                if st:
                    e = seen.setdefault(st["study_uid"], {"study": st, "scanner": ""})
                    e["scanner"] = e["scanner"] or tag_render.scanner(uid)
            continue
        if it.get("kind") == "tag":
            tag = tag_store.get_tag(it["tag_id"]) if it.get("tag_id") is not None else None
            for uid in _tag_series(tag, tagctx):
                st = _series_study(uid)
                if st:
                    e = seen.setdefault(st["study_uid"], {"study": st, "scanner": ""})
                    e["scanner"] = e["scanner"] or tag_render.scanner(uid)
            continue
        s = store.get_set(it["set_id"]) if it.get("set_id") is not None else None
        ref = (s or {}).get("reference_series_uid")
        pairs = [(u, False) for u in (it.get("earlier_series_uids") or [])]
        pairs += [(ref, True)] if ref else []
        for uid, is_ref in pairs:
            st = _series_study(uid)
            if not st:
                continue
            e = seen.setdefault(st["study_uid"], {"study": st, "scanner": ""})
            if not e["scanner"]:
                e["scanner"] = _scanner_for(s, uid, is_ref)
    return sorted(seen.values(), key=lambda e: (e["study"].get("study_date") or ""))


# ---- images ------------------------------------------------------------------------------------

def _flow_image(png, max_w, max_h=MAX_IMG_H):
    with PILImage.open(io.BytesIO(png)) as im:
        w, h = im.size
    k = min(max_w / w, max_h / h)
    return Image(io.BytesIO(png), width=w * k, height=h * k)


def _composite_diff(base_png, diff_png, letters=None):
    """The diff map (RGBA, transparent outside the head) laid over the newer greyscale image (drawn
    without letters), then the orientation letters on top so the colour never hides them."""
    base = PILImage.open(io.BytesIO(base_png)).convert("RGBA")
    d = PILImage.open(io.BytesIO(diff_png)).convert("RGBA").resize(base.size)
    out = render.draw_markers(PILImage.alpha_composite(base, d).convert("RGB"), letters)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def _legend(adc, width):
    t = np.linspace(-1, 1, 256)
    bar = np.repeat(render._diverging(t)[None, :, :], 14, axis=0)
    buf = io.BytesIO()
    PILImage.fromarray(bar, "RGB").save(buf, "PNG")
    bw = min(3.0 * inch, width)
    img = Image(io.BytesIO(buf.getvalue()), width=bw, height=0.16 * inch)
    right = ParagraphStyle("r", parent=SMALL, alignment=2)
    labels = Table([[_p("older brighter", SMALL), _p("no change", CAP),
                     _p("newer brighter", right)]], colWidths=[bw / 3] * 3)
    labels.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 1),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    if adc:
        scale = Paragraph("Difference in ADC, &minus;1.0 to +1.0 &times;10<super>-3</super> "
                          "mm<super>2</super>/s (blue = older higher, red = newer higher).", SMALL)
    else:
        scale = _p("Difference scaled to 3 standard deviations of the newer image's brightness; "
                   "colour is only a guide, not a measurement.", SMALL)
    t = Table([[img], [labels], [scale]], colWidths=[bw], hAlign="LEFT")
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
    return t


def _grid(cells):
    """cells: [(png, caption)] -> up to three per row, scaled to the column."""
    out = []
    cw = (WIDTH - GAP * 2) / 3
    for r in range(0, len(cells), 3):
        row = cells[r:r + 3]
        data = [[[_flow_image(png, cw - 4), Spacer(1, 2), _p(cap, CAP)] for png, cap in row]]
        t = Table(data, colWidths=[cw] * len(row), hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 2),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
        out.append(t)
        out.append(Spacer(1, 4))
    return out


# ---- item blocks -------------------------------------------------------------------------------

def _heading(item, s):
    seq = (s or {}).get("seq") or "Comparison"
    plane = item.get("plane")
    parts = [seq]
    if plane and plane != "image":
        parts.append(str(plane))
    parts.append(f"position {int(item.get('image_index') or 0) + 1}")
    return " · ".join(parts)


def _text_parts(item, with_ai=True):
    out = []
    if with_ai and item.get("ai_text"):
        out.append(_p("AI-assisted description (not a diagnosis)", SMALL))
        out.append(_ai_p(item["ai_text"]))
    if item.get("note"):
        out.append(_p("My note: " + str(item["note"])))
    return out


STATUS_LABEL = {"open": "Open", "asked": "Asked my doctor", "answered": "Answered"}
TAG_DELETED = "This tag was deleted."


def _tag_caption(uid, study, lead=None):
    """"date · sequence · scanner"; lead replaces the date (e.g. the approximate-position line)."""
    desc = (db.one("SELECT description FROM series WHERE series_uid=?", (uid,)) or {}).get(
        "description")
    first = lead or fmt_date((study or {}).get("study_date")) or "date unknown"
    return (f"{first} · {desc or 'series unknown'} · "
            f"{tag_render.scanner(uid) or 'scanner unknown'}")


# the compare quality badge for a mapped tag position (only ok / good ever map)
QUALITY_NOTE = {"ok": "alignment looks good", "good": "you marked the alignment good"}


def _tag_cells(tag, ctx=None):
    """[(png, caption, series_uid)]: the tag on its own image, then (at most one) the same spot
    on the first linked date with an image that contains it. When the tag maps onto a linked
    date whose scan doesn't reach the spot, a text-only (None, "The <date> scan does not reach
    this spot.", None) takes that place. Cached per tag in ctx (one list_sets read)."""
    if ctx is not None and tag["id"] in ctx:
        return ctx[tag["id"]]
    uid = tag["series_uid"]
    cells = [(tag_render.tag_snapshot(tag, max_size=MAX_PX),
              _tag_caption(uid, _series_study(uid)), uid)]
    pid = db.profile_of_series(uid)
    sets = None if ctx is None else ctx.get(("sets", pid))
    if sets is None:
        sets = store.list_sets(pid)
        if ctx is not None:
            ctx["sets", pid] = sets
    missed = None
    for other in tag_mapping.linked_series(uid, sets):
        m = tag_mapping.map_tag(tag, other, sets)
        if not m:
            continue
        st = _series_study(other)
        when = fmt_date((st or {}).get("study_date")) or "the other date"
        try:
            png = tag_render.tag_snapshot(tag, other, m, max_size=MAX_PX)
        except ValueError:  # no image of that scan contains the mapped spot
            missed = missed or f"The {when} scan does not reach this spot."
            continue
        except Exception as e:  # unreadable earlier image ...: keep the tag's own picture
            log.warning("tag %s: mapped snapshot on %s unavailable: %s", tag.get("id"), other, e)
            continue
        q = QUALITY_NOTE.get(m.get("quality_state"))
        lead = f"Same spot on {when} — position approximate" + (f" ({q})" if q else "")
        cells.append((png, _tag_caption(other, st, lead), other))
        break
    else:
        if missed:
            cells.append((None, missed, None))
    if ctx is not None:
        ctx[tag["id"]] = cells
    return cells


def _tag_series(tag, ctx):
    """Series whose studies the tag block shows (its own, then the mapped snapshot's)."""
    if not tag:
        return []
    try:
        return [c[2] for c in _tag_cells(tag, ctx) if c[2]]
    except Exception:
        return [tag["series_uid"]]


def _tag_images(cells):
    pics = [c for c in cells if c[0] is not None][:2]
    cw = (WIDTH - GAP) / 2 if len(pics) > 1 else WIDTH * 0.62
    data = [[[_flow_image(png, cw - 4, MAX_IMG_H + 0.3 * inch), Spacer(1, 2), _p(cap, CAP)]
             for png, cap, _ in pics]]
    t = Table(data, colWidths=[cw] * len(data[0]), hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 2),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    notes = [_p(cap, SMALL) for png, cap, _ in cells if png is None]
    return [t, *notes, Spacer(1, 4)]


def _tag_flowables(item, tagctx=None):
    tag = tag_store.get_tag(item["tag_id"]) if item.get("tag_id") is not None else None
    if not tag:
        return [KeepTogether([Paragraph("Deleted tag", H2), _p(TAG_DELETED)])] + _text_parts(
            item, with_ai=False)
    out = [Paragraph(escape(tag.get("title") or "Tag"), H2)]
    try:
        out += _tag_images(_tag_cells(tag, tagctx))
    except Exception as e:  # image gone, unreadable header ...
        log.warning("tag %s snapshot unavailable: %s", tag.get("id"), e)
        out.append(_p("The image for this tag is no longer available.", SMALL))
    inside = tag_render.nearby_structure(tag)
    if inside:
        out.append(_p(f"Inside: {inside}", SMALL))
    if tag.get("note"):
        out.append(_p(tag["note"]))
    if (tag.get("question") or "").strip():
        out.append(_p("Question for my doctor: " + tag["question"], KIND))
    out.append(_p("Status: " + STATUS_LABEL.get(tag.get("status"), str(tag.get("status") or ""))))
    if (tag.get("answer") or "").strip():
        out.append(_p("Doctor's answer: " + tag["answer"]))
    return [KeepTogether(out)] + _text_parts(item, with_ai=False)


MEASUREMENT_DELETED = "This measurement was deleted."
VIEW_DELETED = "This view was deleted."
PICTURE_DELETED = "This picture was deleted."
APPROX = "(approx.)"
KIND_NAME = {"ruler": "Distance", "diameters": "Two diameters", "angle": "Angle", "area": "Area",
             "volume_outlines": "Volume (outlines)", "volume_grow": "Volume (grown region)"}


def _arrow_p(text, style=BODY):
    """Paragraph from untrusted text whose arrows print (the base fonts have no arrow glyph,
    so it is set in Symbol)."""
    return Paragraph(escape(str(text or "")).replace("\u2192", '<font face="Symbol">\u2192</font>'),
                     style)


def _capture_png(cid):
    """(png bytes, capture row) of a capture whose file is still there, else (None, None)."""
    c = views_store.get_capture(cid) if cid else None
    if not c:
        return None, None
    try:
        return views_store.capture_file(c["id"]).read_bytes(), c
    except OSError:
        return None, None


def _picture(png, caption):
    cw = WIDTH * 0.62
    t = Table([[[_flow_image(png, cw - 4, MAX_IMG_H + 0.3 * inch), Spacer(1, 2),
                 _p(caption, CAP)]]], colWidths=[cw], hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 2),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    return [t, Spacer(1, 4)]


def _series_caption(uid, approx=False):
    return _tag_caption(uid, _series_study(uid)) + (f" {APPROX}" if approx else "")


def _measurement_flowables(item):
    m = measure_store.get(item["measurement_id"]) if item.get("measurement_id") else None
    if not m:
        return [KeepTogether([Paragraph("Deleted measurement", H2),
                              _p(MEASUREMENT_DELETED)])] + _text_parts(item, with_ai=False)
    m = measure_api._out(m)
    head = m.get("label") or KIND_NAME.get(m["kind"], "Measurement")
    out = [Paragraph(escape(head), H2)]
    line = " ".join(x for x in (m["text"], m["precision_text"],
                                APPROX if m["approximate"] else "") if x)
    out.append(_p(line or "No value", KIND))
    if m.get("brightness_text"):
        out.append(_p("Brightness inside: " + m["brightness_text"], SMALL))
    if m.get("note"):
        out.append(_p(m["note"], SMALL))
    chain = measure_api.chain_text(measure_api.chain_entries(m["id"]))
    if chain:
        out.append(_arrow_p("Over time: " + chain))
    png, cap = _capture_png(item.get("capture_id"))
    if item.get("capture_id") and png is None:
        out.append(_p(PICTURE_DELETED, SMALL))
    if png is None:
        try:
            png = measure_render.measurement_snapshot(m, MAX_PX)
        except ValueError:  # 3D-only, or its image is gone: numbers only
            pass
        except Exception as e:  # unreadable image ...
            log.warning("measurement %s snapshot unavailable: %s", m["id"], e)
    if png is not None:
        uid = cap["series_uid"] if cap else m["series_uid"]
        # a picture taken while the measurement was still mapped (or of it on another date) is
        # approximate even when the measurement itself has since been placed
        out += _picture(png, _series_caption(uid, m["approximate"]
                                             or bool(cap and _capture_mapped(cap))))
    else:
        out.append(_p(_series_caption(m["series_uid"], m["approximate"]), SMALL))
    return [KeepTogether(out)] + _text_parts(item, with_ai=False)


def _capture_mapped(c):
    """True when the capture shows a saved view or measurement mapped onto another date (the
    flag stored at upload, so it holds after the view or its study is deleted)."""
    return bool(c.get("approximate"))


def _view_flowables(item):
    v = views_store.get_view(item["view_id"]) if item.get("view_id") else None
    if not v:
        return [KeepTogether([Paragraph("Deleted view", H2), _p(VIEW_DELETED)])] + _text_parts(
            item, with_ai=False)
    png, c = _capture_png(item.get("capture_id"))
    approx = bool(c and _capture_mapped(c))
    out = [Paragraph(escape((v.get("name") or "Saved view") + (f" {APPROX}" if approx else "")),
                     H2)]
    if png is not None:
        out += _picture(png, _series_caption(c["series_uid"], approx))
    else:
        if item.get("capture_id"):
            out.append(_p(PICTURE_DELETED, SMALL))
        out.append(_p("Saved view on " + _series_caption(v["series_uid"]), SMALL))
    return [KeepTogether(out)] + _text_parts(item, with_ai=False)


def _capture_flowables(item):
    png, c = _capture_png(item.get("capture_id"))
    if png is None:
        return ([KeepTogether([Paragraph("Deleted picture", H2), _p(PICTURE_DELETED)])]
                + _text_parts(item, with_ai=False))
    approx = _capture_mapped(c)
    v = views_store.get_view(c["view_id"]) if c.get("view_id") else None
    m = measure_store.get(c["measurement_id"]) if c.get("measurement_id") else None
    name = ((v or {}).get("name") or (m and (m.get("label") or KIND_NAME.get(m["kind"])))
            or "Picture")
    out = [Paragraph(escape(name + (f" {APPROX}" if approx else "")), H2)]
    out += _picture(png, _series_caption(c["series_uid"], approx))
    return [KeepTogether(out)] + _text_parts(item, with_ai=False)


def _item_flowables(item, tagctx=None):
    kind = item.get("kind")
    if kind == "tag":
        return _tag_flowables(item, tagctx)
    if kind == "measurement":
        return _measurement_flowables(item)
    if kind == "view":
        return _view_flowables(item)
    if kind == "capture":
        return _capture_flowables(item)
    set_id = item.get("set_id")
    s = store.get_set(set_id) if set_id is not None else None
    head = [Paragraph(escape(_heading(item, s)), H2)]
    if s and KIND_LINE.get(s.get("kind")):
        head.append(_p(KIND_LINE[s["kind"]], KIND))
    try:
        if not s:
            raise _Unavailable(UNAVAILABLE)
        visual = _render_item(item, s)
        text = _text_parts(item)
    except Exception as e:  # missing/unready member, bad plane, damaged cache ...
        log.warning("report item %s unavailable: %s", item.get("id"), e)
        visual = [_p(str(e) if isinstance(e, _Unavailable) else UNAVAILABLE)]
        text = _text_parts(item, with_ai=False)  # the AI text describes images not shown
    return [KeepTogether(head + visual)] + text


def _processing(kind, aligned, normalized):
    parts = ["Aligned" if aligned else "Not aligned (as acquired, centred)"]
    if kind == "adc":
        parts.append("ADC values shown as measured")
    else:
        parts.append("Brightness-matched" if normalized else "Brightness not matched (raw)")
    return "Processing: " + " · ".join(parts)


def _caption(date, desc, scanner, tag):
    return f"{fmt_date(date) or 'date unknown'} · {desc or 'series unknown'} · " \
           f"{scanner or 'scanner unknown'} ({tag})"


def _render_item(item, s):
    plane = item.get("plane") or "axial"
    idx = int(item.get("image_index") or 0)
    aligned = bool(item.get("aligned", 1))
    normalized = bool(item.get("normalized", 1))
    wc, ww = item.get("wc"), item.get("ww")
    earlier = list(item.get("earlier_series_uids") or [])
    if not earlier:
        raise ValueError("no earlier series")
    members = {m["series_uid"]: m for m in s["members"]}
    if any(u not in members for u in earlier):
        raise _Unavailable(UNAVAILABLE)
    if any(members[u]["status"] in store.BUSY for u in earlier):
        raise _Unavailable(NOT_READY)
    if any(members[u]["status"] != "ready" or not members[u].get("info") for u in earlier):
        raise _Unavailable(FAILED)
    ref = s["reference_series_uid"]
    first = earlier[0]
    sid = s["id"]
    kind = s.get("kind")
    letters = render.orientation_letters(sid, plane, first)

    cells, warns, offsets = [], [], []
    for u in earlier:
        info = members[u].get("info") or {}
        png = render.side_png(sid, u, plane, idx, aligned, normalized, wc, ww, MAX_PX)
        cells.append((png, _caption(info.get("mov_date"), info.get("mov_label"),
                                    info.get("mov_scanner"), "older")))
        if store.quality_state(members[u]) in ("off", "may_be_off"):
            note = store.quality_note(members[u])
            warns.append("Alignment may be off for this pair." + (f" {note}" if note else ""))
        if info.get("dims") == "2d":  # 3D/X-ray: the same position by construction
            si = render.slice_info(sid, u, plane, idx)
            who = fmt_date(info.get("mov_date"))
            pre = f"{who}: " if len(earlier) > 1 and who else ""
            offsets.append((f"{pre}Older slice is {abs(float(si['offset_mm'])):.1f} mm from "
                            "this position.", bool(si.get("warn"))))
    rinfo = members[first].get("info") or {}
    ref_png = render.side_png(sid, ref, plane, idx, aligned, normalized, wc, ww, MAX_PX,
                              earlier_uid=first)
    cells.append((ref_png, _caption(rinfo.get("ref_date"), rinfo.get("seq_label"),
                                    rinfo.get("ref_scanner"), "newer")))
    out = [_p(_processing(kind, aligned, normalized), SMALL), Spacer(1, 3)]
    out += _grid(cells)

    mode = item.get("mode") or "side"
    if mode == "overlay":
        a = float(item["alpha"] if item.get("alpha") is not None else 0.5)
        out += _grid([(render.overlay_png(sid, u, plane, idx, a, wc, ww, aligned, normalized,
                                          MAX_PX),
                       f"Overlay: older ({fmt_date((members[u].get('info') or {}).get('mov_date'))})"
                       f" blended over newer, {round(a * 100)}% older") for u in earlier])
    elif mode == "diff":
        extra = []
        how = ("aligned images, ADC values as measured" if kind == "adc"
               else "aligned, brightness-matched images")
        for u in earlier:
            base = render.side_png(sid, ref, plane, idx, aligned, normalized, wc, ww, MAX_PX,
                                   earlier_uid=u, markers=False)
            d = fmt_date((members[u].get("info") or {}).get("mov_date"))
            extra.append((_composite_diff(base, render.diff_png(sid, u, plane, idx), letters),
                          f"Difference: newer minus older ({d}), always computed on the {how}"))
        out += _grid(extra)
        out.append(_legend(kind == "adc", WIDTH))
        out.append(Spacer(1, 4))

    for text, warn in offsets:
        out.append(_p(text, WARN if warn else SMALL))
    for w in dict.fromkeys(warns):
        out.append(_p(w, WARN))
    return out


# ---- cover -------------------------------------------------------------------------------------

def _cover(report, studies):
    compare_items = any(i.get("kind") in (None, "compare") for i in report["items"])
    scanners = {e["scanner"] for e in studies if e["scanner"]}
    profile = profile_store.get_info(report["profile_id"])
    newest = studies[-1]["study"] if studies else {}
    name = " ".join(str(newest.get("patient_name") or "").replace("^", " ").split())
    dob = fmt_date(profile.get("dob") or newest.get("patient_birth"))
    out = [_p(report.get("title") or "Comparison report", H1)]
    out.append(_p(f"Patient: {name or 'not recorded'}    Date of birth: {dob or 'not recorded'}"))
    out.append(_p("Prepared " + time.strftime("%Y-%m-%d"), SMALL))
    if studies:
        out.append(Paragraph("Studies compared", H2))
        rows = [[_p(h, SMALL) for h in ("Date", "Description", "Scanner", "Field strength")]]
        for e in studies:
            sc, fs = _split_scanner(e["scanner"])
            rows.append([_p(fmt_date(e["study"].get("study_date"))),
                         _p(e["study"].get("description")), _p(sc), _p(fs)])
        t = Table(rows, colWidths=[0.9 * inch, WIDTH - 4.3 * inch, 2.4 * inch, 1.0 * inch],
                  repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6e6e6")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        out.append(t)
        reasons = [e["study"] for e in studies if (e["study"].get("reason") or "").strip()]
        if reasons:
            out.append(Paragraph("Reason for exam (as recorded)", H2))
            for st in reasons:
                out.append(_p(f"{fmt_date(st.get('study_date'))}: {st['reason']}"))
    if (report.get("appointment") or "").strip():
        out.append(Paragraph("About this appointment / my questions", H2))
        out.append(_p(report["appointment"]))
    out.append(Spacer(1, 8))
    if compare_items or len(scanners) > 1:
        out.append(_p(CAVEAT, WARN))
    if not report["items"]:
        out.append(Spacer(1, 8))
        out.append(_p("No comparisons have been added to this report yet."))
    return out


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#333333"))
    canvas.drawString(MARGIN, 0.35 * inch, f"{FOOTER}    Page {doc.page}")
    canvas.restoreState()


def build_pdf(report_id: int) -> bytes:
    report = store.get_report(report_id)
    if not report:
        raise ValueError("report not found")
    buf = io.BytesIO()
    bottom = MARGIN + 0.1 * inch
    doc = BaseDocTemplate(buf, pagesize=letter, leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=MARGIN, bottomMargin=bottom,
                          title=str(report.get("title") or "Comparison report"),
                          author="MedVault (patient-prepared)")
    frame = Frame(MARGIN, bottom, WIDTH, letter[1] - MARGIN - bottom, id="f",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate("p", [frame], onPage=_footer)])
    tagctx = {}
    story = _cover(report, _studies(report["items"], tagctx))
    for it in report["items"]:
        story += _item_flowables(it, tagctx)
    doc.build(story)
    return buf.getvalue()
