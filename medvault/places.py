"""What is stored by an image's place in its series: the notes about images, where an organ map has its organs, and
the images the Assistant has opened. When a series gets more images, others can come before them, and all of it has
to go along with its image."""
import json


def moves(before, after):
    """From an image's place among those there were to its place now, as a function. Both are orders of
    imaging.SeriesIndex. A place past the end is the last image, as when it is shown."""
    now = {(path.name, frame): i for i, (path, frame) in enumerate(after)}

    def place(i):
        if i is None or not before:
            return i
        path, frame = before[max(0, min(i, len(before) - 1))]
        return now.get((path.name, frame), i)
    return place


def organs(result, place):
    """The result of an organ map with its places moved."""
    for found in (*(result.get("structures") or []), *(result.get("flags") or [])):
        if found.get("slice") is not None:
            found["slice"] = place(found["slice"])
    return result


def renumber(c, series_uid, place):
    """Move all that is stored about the images of a series, on the connection that brings the new ones in."""
    for f in c.execute("SELECT id, kind, image_index, content FROM findings WHERE series_uid=?", (series_uid,)).fetchall():
        content = f["content"]
        if f["kind"] == "totalseg":
            content = _changed(content, lambda result: organs(result, place))
        c.execute("UPDATE findings SET image_index=?, content=? WHERE id=?", (place(f["image_index"]), content, f["id"]))

    def opened(meta):
        for item in (*(meta.get("ops") or []), *(meta.get("cards") or [])):
            if item.get("series_uid") == series_uid and item.get("image_index") is not None:
                item["image_index"] = place(item["image_index"])
        return meta
    for m in c.execute("SELECT id, meta FROM chat_messages WHERE instr(meta, 'image_index')").fetchall():
        c.execute("UPDATE chat_messages SET meta=? WHERE id=?", (_changed(m["meta"], opened), m["id"]))


def _changed(text, change):
    """JSON with something changed in it. What isn't JSON (a damaged row) stays as it is."""
    try:
        now = change(json.loads(text))
        return text if now == json.loads(text) else json.dumps(now)
    except (AttributeError, TypeError, ValueError):
        return text
