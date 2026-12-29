from types import SimpleNamespace as NS

import pytest

from medvault import db
from medvault.compare import pairing

AX = [1, 0, 0, 0, 1, 0]
COR = [1, 0, 0, 0, 0, -1]
SAG = [0, 1, 0, 0, 0, -1]
PLANES = {"ax": AX, "cor": COR, "sag": SAG, None: None}

PHILIPS = dict(Manufacturer="Philips", ManufacturerModelName="Ingenia", MagneticFieldStrength=3.0)
SIEMENS = dict(Manufacturer="Siemens", ManufacturerModelName="MAGNETOM Aera", MagneticFieldStrength=1.5)

B26 = ("s26", "20260130", "MR BRAIN W/O CONTRAST", PHILIPS)
B24 = ("s24", "20240206", "MRI BRAIN W WO CONTRAST", SIEMENS)

# (study, series description, files, plane, thickness, modality, series_number)
BRAIN = [
    (B26, "Paperwork", 75, None, None, "OT", 1),
    (B26, "SAG T1 3D", 170, "sag", 1.0, "MR", 2),
    (B26, "AX RECON", 214, "ax", 1.0, "MR", 3),
    (B26, "COR RECON", 250, "cor", 1.0, "MR", 4),
    (B26, "SWI", 67, "ax", 10, "MR", 5),
    (B26, "SWIp", 154, "ax", 2, "MR", 6),
    (B26, "dADC", 40, "ax", 4, "MR", 7),
    (B26, "dADC", 40, "ax", 4, "MR", 8),
    (B26, "B0.", 40, "ax", 4, "MR", 9),
    (B26, "B1000", 40, "ax", 4, "MR", 10),
    (B26, "FLAIR_TRA", 39, "ax", 4, "MR", 11),
    (B26, "T1 AX", 39, "ax", 4, "MR", 12),
    (B26, "T2 AXIAL", 39, "ax", 4, "MR", 13),
    (B26, "FLAIR_COR", 47, "cor", 4, "MR", 14),
    (B24, "AAHScout", 128, "sag", 1.6, "MR", 1),
    (B24, "AAHScout_MPR_sag", 5, "sag", 5, "MR", 2),
    (B24, "AAHScout_MPR_cor", 3, "cor", 5, "MR", 3),
    (B24, "AAHScout_MPR_tra", 3, "ax", 5, "MR", 4),
    (B24, "AX DIFFUSION_TRACEW", 24, "ax", 5, "MR", 5),
    (B24, "AX DIFFUSION_TRACEW", 24, "ax", 5, "MR", 6),
    (B24, "AX DIFFUSION_ADC", 24, "ax", 5, "MR", 7),
    (B24, "SAG T2", 26, "sag", 5, "MR", 8),
    (B24, "SAG FLAIR", 26, "sag", 5, "MR", 9),
    (B24, "AX T2", 25, "ax", 5, "MR", 10),
    (B24, "AX FLAIR", 25, "ax", 5, "MR", 11),
    (B24, "AX GRE", 25, "ax", 5, "MR", 12),
    (B24, "COR T2 FS", 28, "cor", 5, "MR", 13),
    (B24, "AX T1 MPRAGE PRE", 176, "ax", 1, "MR", 14),
    (B24, "AX T1 MPRAGE PRE_MPR_Cor", 180, "cor", 1, "MR", 15),
    (B24, "AX T1 MPRAGE PRE_MPR_Sag", 180, "sag", 1, "MR", 16),
    (B24, "AX T1 MPRAGE +C", 176, "ax", 1, "MR", 17),
    (B24, "AX T1 MPRAGE +C_MPR_Cor", 180, "cor", 1, "MR", 18),
    (B24, "AX T1 MPRAGE +C_MPR_Sag", 180, "sag", 1, "MR", 19),
]

CHEST_SCANNER = dict(Manufacturer="FUJIFILM", ManufacturerModelName="FDR")
C1 = ("c1", "20231003", "XR CHEST PA AND LATERAL", CHEST_SCANNER)
C2 = ("c2", "20231107", "XR CHEST PA AND LATERAL", CHEST_SCANNER)
C3 = ("c3", "20240828", "DIAG-CHEST PA & LATERAL", CHEST_SCANNER)
CHEST = [
    (C1, "W CHEST PA", 1, None, None, "CR", 1, "PA"),
    (C1, "W CHEST LAT", 1, None, None, "CR", 2, "LAT"),
    (C1, "Exam Protocol (CR)", 1, None, None, "CR", 3, None),
    (C2, "W CHEST PA", 1, None, None, "CR", 1, "PA"),
    (C2, "W CHEST LAT", 1, None, None, "CR", 2, "LAT"),
    (C2, "Exam Protocol (CR)", 1, None, None, "CR", 3, None),
    (C3, "Series 1001", 1, None, None, "DX", 1, "PA"),
    (C3, "Series 1002", 1, None, None, "DX", 2, "LL"),
]


def _header(scanner, plane, thick, view=None):
    h = dict(scanner)
    h["ImageOrientationPatient"] = PLANES[plane]
    if thick is not None:
        h["SliceThickness"] = thick
    if view:
        h["ViewPosition"] = view
    return NS(**h)


@pytest.fixture
def rows(mv):
    """Insert the real series rows; uid is '<study>.<index>'. Headers are fakes."""
    headers, info, uids = {}, {}, {}
    seen = set()
    for i, row in enumerate(BRAIN + CHEST):
        (suid, date, sdesc, scanner), desc, nfiles, plane, thick, mod, num = row[:7]
        view = row[7] if len(row) > 7 else None
        if suid not in seen:
            seen.add(suid)
            db.upsert_study(suid, profile_id=1, patient_name="X", patient_id="1", study_date=date,
                            description=sdesc, modalities=mod)
        uid = f"{suid}.{i}"
        db.upsert_series(uid, suid, "p", modality=mod, description=desc, series_number=num)
        db.set_series_count(uid, nfiles)
        headers[uid] = _header(scanner, plane, thick, view)
        info[uid] = (desc, suid)
        uids.setdefault((suid, desc), []).append(uid)
    return NS(headers=headers, info=info, uids=uids, header_for=headers.get)


def _desc(rows, uid):
    return rows.info[uid][0]


def test_brain_pairs(rows):
    props = [p for p in pairing.propose(1, header_for=rows.header_for) if p["region"] == "brain"]
    got = {(_desc(rows, p["reference_series_uid"]),
            tuple(_desc(rows, u) for u in p["earlier_series_uids"]), p["kind"]) for p in props}
    assert ("SAG T1 3D", ("AX T1 MPRAGE PRE",), "t1_3d") in got
    assert ("FLAIR_TRA", ("AX FLAIR",), "flair") in got
    assert ("T2 AXIAL", ("AX T2",), "t2") in got
    assert ("B1000", ("AX DIFFUSION_TRACEW",), "dwi") in got
    assert ("dADC", ("AX DIFFUSION_ADC",), "adc") in got
    related = [p for p in props if p["kind"] == "related"]
    assert len(related) == 1
    assert _desc(rows, related[0]["earlier_series_uids"][0]) == "AX GRE"
    assert _desc(rows, related[0]["reference_series_uid"]) in ("SWI", "SWIp")
    assert "related technique, not identical" in related[0]["label"]
    assert len(props) == 6  # no duplicate dADC/TRACEW sets, nothing else
    for p in props:
        for u in [p["reference_series_uid"], *p["earlier_series_uids"]]:
            d = _desc(rows, u)
            for bad in ("+C", "_MPR", "RECON", "Scout", "Paperwork", "B0."):
                assert bad not in d
    adc_ref = [p for p in props if p["kind"] == "adc"][0]["reference_series_uid"]
    info = pairing.classify({"description": "dADC", "modality": "MR", "num_files": 40},
                            {"description": "MR BRAIN"}, rows.headers[adc_ref])
    assert info.quantitative


def test_duplicates_pick_most_files_then_lowest_number(rows):
    props = pairing.propose(1, header_for=rows.header_for)
    adc = [p for p in props if p["kind"] == "adc"][0]
    assert adc["reference_series_uid"] == rows.uids[("s26", "dADC")][0]
    dwi = [p for p in props if p["kind"] == "dwi"][0]
    assert dwi["earlier_series_uids"] == [rows.uids[("s24", "AX DIFFUSION_TRACEW")][0]]


def test_contrast_never_pairs_with_plain(rows):
    props = pairing.propose(1, header_for=rows.header_for)
    for p in props:
        for u in [p["reference_series_uid"], *p["earlier_series_uids"]]:
            assert "+C" not in _desc(rows, u)


def test_chest_three_dates(rows):
    props = [p for p in pairing.propose(1, header_for=rows.header_for) if p["region"] == "chest"]
    pa = [p for p in props if p["kind"] == "xr_pa"]
    assert len(pa) == 1
    p = pa[0]
    assert p["reference_series_uid"] == rows.uids[("c3", "Series 1001")][0]
    assert [rows.info[u][1] for u in p["earlier_series_uids"]] == ["c1", "c2"]
    lat = [p for p in props if p["kind"] == "xr_lat"]
    assert len(lat) == 1 and len(lat[0]["earlier_series_uids"]) == 2
    assert len(props) == 2


def test_scanner_label():
    assert pairing.scanner_label(NS(**PHILIPS)) == "Philips Ingenia 3.0T"
    assert pairing.scanner_label(NS(**SIEMENS)) == "Siemens MAGNETOM Aera 1.5T"
    assert pairing.scanner_label(None) == ""


def test_classify_basics():
    st = {"description": "MRI BRAIN"}
    c = pairing.classify({"description": "AX T1 MPRAGE +C", "modality": "MR", "num_files": 176},
                         st, _header(SIEMENS, "ax", 1))
    assert (c.kind, c.plane, c.contrast, c.is_3d, c.region) == ("t1_3d", "axial", True, True, "brain")
    c = pairing.classify({"description": "COR T2 FS", "modality": "MR", "num_files": 28},
                         st, _header(SIEMENS, "cor", 5))
    assert (c.kind, c.plane, c.is_3d) == ("t2_fs", "coronal", False)
    c = pairing.classify({"description": "Foo", "modality": "MR", "num_files": 200},
                         {"description": "CERVICAL SPINE"}, _header(SIEMENS, "sag", 1.0))
    assert c.kind is None and c.region == "cspine"
    for d in ("AAHScout", "AX RECON", "X_MPR_cor", "B0.", "Exam Protocol (CR)"):
        assert pairing.classify({"description": d, "modality": "MR", "num_files": 5}, st, None).kind is None
    assert pairing.classify({"description": "T1", "modality": "OT"}, st, None).kind is None


def test_unknown_plane_2d_never_pairs(mv):
    for suid, date, uid in (("u1", "20240101", "u1.a"), ("u2", "20250101", "u2.a")):
        db.upsert_study(suid, profile_id=1, patient_name="X", patient_id="1", study_date=date,
                        description="MRI BRAIN", modalities="MR")
        db.upsert_series(uid, suid, "p", modality="MR", description="AX FLAIR", series_number=1)
        db.set_series_count(uid, 25)
    noplane = NS(Manufacturer="Siemens", ManufacturerModelName="Aera", SliceThickness=5)
    assert pairing.propose(1, header_for=lambda uid: noplane) == []
    assert pairing.propose(1, header_for=lambda uid: None) == []


def test_mprage_with_underscores_is_t1_3d():
    st = {"description": "MRI BRAIN"}
    c = pairing.classify({"description": "T1_MPRAGE_3D", "modality": "MR", "num_files": 176},
                         st, _header(SIEMENS, "sag", 1.0))
    assert c.kind == "t1_3d" and c.is_3d
    # an MPR reformat is still not comparable
    assert pairing.classify({"description": "T1_MPR_cor", "modality": "MR", "num_files": 176},
                            st, _header(SIEMENS, "cor", 1.0)).kind is None


def test_t1_3d_needs_thin_slices():
    st = {"description": "MRI BRAIN"}
    thick = pairing.classify({"description": "T1 3D", "modality": "MR", "num_files": 40},
                             st, _header(SIEMENS, "ax", 4.0))
    assert thick.kind == "t1" and not thick.is_3d
    unknown = pairing.classify({"description": "T1 MPRAGE", "modality": "MR", "num_files": 40},
                               st, None)  # no header: thickness unknown, keep the keyword rule
    assert unknown.kind == "t1_3d"


def test_has_contrast():
    assert pairing.has_contrast("COR +C") and pairing.has_contrast("AX T1 POST")
    assert not pairing.has_contrast("COR PD") and not pairing.has_contrast(None)
