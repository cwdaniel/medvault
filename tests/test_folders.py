from fastapi.testclient import TestClient

from medvault import app as medapp, folders
from people import api_client


def _tree(tmp_path):
    cd = tmp_path / "CD_2026"
    (cd / "DICOM" / "SER1").mkdir(parents=True)
    (cd / "DICOM" / "SER1" / "IM000001").write_bytes(b"x")
    (cd / "DICOM" / "SER1" / "IM000002").write_bytes(b"x")
    (cd / "DICOMDIR").write_bytes(b"x")
    (cd / "viewer.exe").write_bytes(b"x")
    (tmp_path / "Photos").mkdir()
    (tmp_path / "Photos" / "a.jpg").write_bytes(b"x")
    (tmp_path / "$RECYCLE.BIN").mkdir()
    return cd


def test_roots_when_no_path():
    r = folders.list_folder("")
    assert r["path"] == "" and r["parent"] is None and r["folders"]
    assert all(f["path"] for f in r["folders"])


def test_list_folder_marks_dicom_folders_and_counts_files(tmp_path):
    cd = _tree(tmp_path)
    r = folders.list_folder(str(tmp_path))
    names = [f["name"] for f in r["folders"]]
    assert names == ["CD_2026", "Photos"]          # hidden $RECYCLE.BIN dropped, sorted
    by = {f["name"]: f for f in r["folders"]}
    assert by["CD_2026"]["dicom"] is True            # DICOMDIR at its top
    assert by["Photos"]["dicom"] is False
    assert r["dicom_files"] == 0 and r["dicomdir"] is False and r["error"] is None
    assert r["parent"] == str(tmp_path.parent)

    inner = folders.list_folder(str(cd / "DICOM" / "SER1"))
    assert inner["dicom_files"] == 2 and inner["folders"] == []
    top = folders.list_folder(str(cd))
    assert top["dicomdir"] is True and top["dicom_files"] == 1   # DICOMDIR itself; viewer.exe ignored


def test_list_folder_missing(tmp_path):
    r = folders.list_folder(str(tmp_path / "nope"))
    assert r["error"] == "That folder doesn't exist" and r["folders"] == []


def test_api_folders_and_status_without_watcher(mv, tmp_path):
    _tree(tmp_path)
    c = api_client()
    r = c.get("/api/folders", params={"path": str(tmp_path)}).json()
    names = [f["name"] for f in r["folders"]]
    assert "CD_2026" in names and "Photos" in names and "$RECYCLE.BIN" not in names
    assert c.get("/api/folders").json()["folders"]
    st = c.get("/api/status").json()
    assert "watcher" not in st and "media" not in st


def test_roots_override(monkeypatch, tmp_path):
    from medvault import config
    monkeypatch.setattr(config, "BROWSE_ROOTS", [str(tmp_path), str(tmp_path / "missing")])
    r = folders.list_folder("")
    assert r["folders"] == [{"name": str(tmp_path), "path": str(tmp_path), "dicom": False}]


def test_roots_default_when_override_empty(monkeypatch):
    from medvault import config
    monkeypatch.setattr(config, "BROWSE_ROOTS", [])
    assert folders.list_folder("")["folders"]
