"""The picture model looks at the photos in a PDF, such as those of a retina (the document and the AI made up)."""
import io

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from medvault import db, ollama_client
from medvault.assistant import tools
from medvault.profiles import store as profile_store
from medvault.records import pictures, store


def eye(color):
    img = Image.new("RGB", (600, 600), "black")
    ImageDraw.Draw(img).ellipse((40, 40, 560, 560), fill=color)
    return ImageReader(img)


def exam():
    """A page of text; one with a logo and the photos of both eyes; one more page of text."""
    out = io.BytesIO()
    c = canvas.Canvas(out)
    c.drawString(72, 700, "Retinal imaging report")
    c.showPage()
    c.drawString(72, 760, "OD (right eye)          OS (left eye)     C/D 0.3")
    c.drawImage(ImageReader(Image.new("RGB", (60, 60), "blue")), 20, 780, 30, 30)
    c.drawImage(eye("green"), 320, 450, 220, 220)      # drawn first, but it is on the right
    c.drawImage(eye("red"), 60, 450, 220, 220)
    c.showPage()
    c.drawString(72, 700, "Notes")
    c.showPage()
    c.save()
    return out.getvalue()


@pytest.fixture
def retina(mv):
    fid = store.add_file(1, "retina.pdf", "pdf", "r", exam(), then=lambda c, fid: store.add(c, 1, {"kind": "test", "title": "Retina", "date": "", "doctor": "", "place": "", "body": "", "data": {}}, fid))
    return db.one("SELECT * FROM record_files WHERE id=?", (fid,))


def middle(png):
    img = Image.open(io.BytesIO(png))
    return img.getpixel((img.width // 2, img.height // 2))


def test_the_photos_are_taken_out_of_the_page(retina):
    shown, text, total = pictures.of(retina)
    assert [what for what, _ in shown] == ["the whole of page 2", "photo 1 on page 2, larger", "photo 2 on page 2, larger"] and total == 3
    right, left = middle(shown[1][1]), middle(shown[2][1])
    assert right[0] > 200 > 60 > right[1] and left[1] > 100 > 60 > left[0]         # as on the page: red, then green
    assert "OD (right eye)" in text and "Retinal imaging" not in text
    assert [what for what, _ in pictures.of(retina, 3)[0]] == ["the whole of page 3"]
    with pytest.raises(ValueError, match="3 pages"):
        pictures.of(retina, 4)
    with pytest.raises(ValueError, match="no pictures"):
        pictures.of({**retina, "kind": "txt"})


def test_the_chat_can_have_them_looked_at(retina, monkeypatch):
    asked = []
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, images=None, **k: asked.append((prompt, images)) or "Two photos of the retina.")
    record = db.one("SELECT id FROM records")["id"]
    for args in ({"file_id": retina["id"]}, {"record_id": record}, {"record_id": str(record), "page": 2}):
        said = tools.run("look_at_document", {"question": "Is anything unusual?", **args}, {"profile_id": 1})
        assert "Two photos of the retina." in said["text"] and "not a diagnosis" in said["text"]
    prompt, images = asked[0]
    assert len(images) == 3 and "Picture 2 is photo 1 on page 2" in prompt and "C/D 0.3" in prompt and "Is anything unusual?" in prompt
    assert f"file {retina['id']}" in tools.run("read_record", {"id": record}, {"profile_id": 1})["text"]
    asked.clear()
    dad = profile_store.create_profile("Dad", None)
    for args in ({"file_id": retina["id"]}, {"record_id": record}, {"file_id": 999}, {"file_id": "x"}, {}):
        assert "error" in tools.run("look_at_document", {"question": "?", **args}, {"profile_id": dad})
    assert not asked
