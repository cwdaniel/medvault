"""The pictures in a document, for the picture model: a page as it looks, and the photos on it (a retina, an ultrasound, a tracing)
each by itself, because on a whole page they are too small to judge."""
import hashlib
import io
import logging

import pypdfium2
from PIL import Image, ImageOps

from . import store

log = logging.getLogger("medvault.records")
KINDS = ("pdf", "jpg", "png", "gif")
SIDE = 1344         # more than the model takes in is of no use
SMALL = 200         # pixels: a logo, a line, a signature
PAGES, PHOTOS = 2, 5    # at once


def _png(img):
    img = img.convert("RGB")
    img.thumbnail((SIDE, SIDE))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _photos(page):
    """The photos on a page in reading order, without logos and without the strips some programs cut a page into."""
    found, seen = [], set()
    for obj in page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE]):
        try:
            w, h = obj.get_px_size()
            if min(w, h) < SMALL or max(w, h) > 4 * min(w, h):
                continue
            img = obj.get_bitmap(render=True).to_pil()
            left, _, _, top = obj.get_bounds()
        except Exception as e:      # a kind of picture the library can't take out: it is still on the page
            log.info("a picture in a PDF: %s", type(e).__name__)
            continue
        png = _png(img)
        if (sha := hashlib.sha256(png).digest()) not in seen:
            seen.add(sha)
            found.append((-round(top / 40), left, png))
    return [png for *_, png in sorted(found, key=lambda x: x[:2])]


def of(f, page=None):
    """([(what it is, PNG)], the text printed on those pages, how many pages there are) of a file. page: from 1; without it, the
    first pages that have photos. ValueError if there is nothing to look at."""
    if f["kind"] not in KINDS:
        raise ValueError("That document has no pictures.")
    path = store.path_of(f)
    if f["kind"] != "pdf":
        with Image.open(path) as img:
            return [("the picture", _png(ImageOps.exif_transpose(img)))], "", 1
    pdf = pypdfium2.PdfDocument(path)
    try:
        total = len(pdf)
        if page is not None and not 1 <= page <= total:
            raise ValueError(f"The document has {total} page{'' if total == 1 else 's'}.")
        photos = {}
        for n in [page] if page else range(1, min(total, 40) + 1):
            if (some := _photos(pdf[n - 1])) or page:
                photos[n] = some
            if len(photos) == PAGES:
                break
        out, text = [], []
        for n, some in (photos or {1: []}).items():
            p = pdf[n - 1]
            out.append((f"the whole of page {n}", _png(p.render(scale=SIDE / max(p.get_size())).to_pil())))
            out += [(f"photo {i} on page {n}, larger", png) for i, png in enumerate(some[:PHOTOS], 1)]
            text.append(p.get_textpage().get_text_bounded().replace("\r\n", "\n").strip())
        return out, "\n\n".join(filter(None, text)), total
    finally:
        pdf.close()
