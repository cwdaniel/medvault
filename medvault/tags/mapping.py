"""Map a tag onto the other date's scan through a ready compare set's rigid transform.

Each compare member's cache holds tx.tfm, which maps REFERENCE (newest) LPS points to that
EARLIER member's LPS points (SimpleITK registration: fixed = reference, moving = earlier).
So: tag on the reference -> earlier member: forward; earlier -> reference: inverse; one earlier
member -> another earlier member of the same set: inverse of the source's, then forward of the
target's. The point and every outline vertex are mapped in full 3D (no slice snapping); the
drawing-plane normal is rotated with the transform. Only members that are ready and whose
quality_state is ok/good are used (spec "Decisions from the builder review" 1); mapped
positions are always shown as approximate. Geometry-less tags (X-ray, cine) are never mapped.
"""
import logging
import threading

import numpy as np
import SimpleITK as sitk

from .. import db
from ..compare import prepare, store as compare_store

log = logging.getLogger("medvault.tags.mapping")

USABLE_QUALITY = ("ok", "good")

_lock = threading.Lock()
_tx_cache = {}  # (path, mtime_ns) -> sitk.Transform (forward)


def _usable_members(s):
    """{series_uid: member} of a ready set's members that may carry a mapping."""
    if s.get("status") != "ready":
        return {}
    return {m["series_uid"]: m for m in s.get("members") or []
            if m.get("status") == "ready" and compare_store.quality_state(m) in USABLE_QUALITY}


def _forward(set_id, member):
    """The member's reference -> earlier transform, or None (missing / unreadable / not 3D)."""
    path = prepare.cache_dir(set_id, member["series_uid"], member.get("info")) / "tx.tfm"
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return None
    with _lock:
        tx = _tx_cache.get(key)
    if tx is None:
        try:
            tx = sitk.ReadTransform(str(path))
        except Exception:
            log.warning("unreadable compare transform %s", path)
            return None
        if tx.GetDimension() != 3:
            return None
        with _lock:
            _tx_cache[key] = tx
            while len(_tx_cache) > 64:
                _tx_cache.pop(next(iter(_tx_cache)))
    return tx


def _inverse(tx):
    try:
        return tx.GetInverse()
    except Exception:
        return None


def _worse(a, b):
    """The weaker of two quality states (ok is weaker than good)."""
    return "ok" if "ok" in (a, b) else "good"


def _chain(source, target, sets=None):
    """[(set, [transforms...], quality_state)] for each ready set linking source -> target."""
    out = []
    if sets is None:
        sets = compare_store.list_sets(db.profile_of_series(source))
    for s in sets:
        members = _usable_members(s)
        ref = s["reference_series_uid"]
        sid = s["id"]
        if source == ref and target in members:
            tx = _forward(sid, members[target])
            if tx is not None:
                out.append((s, [tx], compare_store.quality_state(members[target])))
        elif target == ref and source in members:
            a = _forward(sid, members[source])
            inv = _inverse(a) if a is not None else None
            if inv is not None:
                out.append((s, [inv], compare_store.quality_state(members[source])))
        elif source in members and target in members:
            a, b = _forward(sid, members[source]), _forward(sid, members[target])
            inv = _inverse(a) if a is not None else None
            if inv is not None and b is not None:
                out.append((s, [inv, b], _worse(compare_store.quality_state(members[source]),
                                                 compare_store.quality_state(members[target]))))
    return out


def linked_series(series_uid, sets=None):
    """Series a tag on series_uid could be mapped to / from (any ready set, usable members).
    Pass sets (compare_store.list_sets of its person) to avoid re-reading them for every call."""
    out = []
    if sets is None:
        sets = compare_store.list_sets(db.profile_of_series(series_uid))
    for s in sets:
        members = _usable_members(s)
        uids = [s["reference_series_uid"], *members]
        if series_uid in uids:
            out.extend(u for u in uids if u != series_uid)
    return list(dict.fromkeys(out))


def _apply(txs, p):
    q = [float(v) for v in p]
    for tx in txs:
        q = list(tx.TransformPoint(q))
    return [float(v) for v in q]


def _map_points(points, source_series, target_series, sets=None):
    """(mapped points, quality_state, set) through the newest ready set linking the two series,
    or None when none does (or source == target)."""
    if not source_series or source_series == target_series:
        return None
    chains = _chain(source_series, target_series, sets)
    if not chains:
        return None
    s, txs, quality = chains[0]  # newest set first (list_sets orders by id DESC)
    return [_apply(txs, p) for p in points], quality, s


def map_points_lps(points, source_series, target_series, sets=None):
    """(points, quality_state): LPS points of source_series mapped onto target_series in full
    3D, or (None, None) when no ready set with usable quality links the two series."""
    hit = _map_points(points, source_series, target_series, sets)
    return (None, None) if hit is None else (hit[0], hit[1])


def unit_between(base, tip):
    """Unit vector from base to tip (a direction mapped as base and base + direction); None
    when degenerate."""
    n = np.asarray(tip, float) - np.asarray(base, float)
    return (n / np.linalg.norm(n)).tolist() if np.linalg.norm(n) > 1e-9 else None


def map_tag(tag, target_series_uid, sets=None):
    """{"point_lps", "outline_lps", "plane_normal", "set_id", "quality_state"} of the tag on
    target_series_uid (sets: optional pre-fetched compare sets), or None when no ready set with
    usable quality links the two series, the tag has no LPS geometry, or the target is the
    tag's own series."""
    if not tag or tag.get("point_lps") is None:
        return None
    outline = tag.get("outline_lps") or []
    normal = tag.get("plane_normal")
    has_normal = normal is not None and np.linalg.norm(normal) > 1e-9
    pts = [tag["point_lps"], *outline]
    if has_normal:
        base = np.asarray(tag["point_lps"], float)
        pts.append((base + np.asarray(normal, float) / np.linalg.norm(normal)).tolist())
    hit = _map_points(pts, tag.get("series_uid"), target_series_uid, sets)
    if hit is None:
        return None
    mapped, quality, s = hit
    point = mapped[0]
    out_outline = mapped[1:1 + len(outline)] or None
    normal = unit_between(point, mapped[-1]) if has_normal else None
    return {"point_lps": point, "outline_lps": out_outline, "plane_normal": normal,
            "set_id": s["id"], "quality_state": quality}
