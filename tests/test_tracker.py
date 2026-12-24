"""Offline tests for the job tracker. Run: python tests/test_tracker.py ."""

import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()))

from openpyxl import load_workbook  # noqa: E402

from job_finder import job_tracker as t  # noqa: E402


def job(company="Acme", role="AI Engineer", link="https://acme.example/jobs/1", **more):
    return {"Found": date(2026, 1, 2), "Company": company, "Role": role, "Location": "Remote", "Link": link, **more}


def copy(rows):
    return [dict(r) for r in rows]


def test_add_and_reload():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "CVs" / "t.xlsx"
        rows = []
        assert t.add_job(rows, job(CV="Me_CV_Acme.docx"))
        assert not t.add_job(rows, job(link="http://www.acme.example/jobs/1/")), "same posting is added once"
        assert t.add_job(rows, job(role="ML Engineer", link="https://acme.example/jobs/2", Found=date(2026, 1, 9)))
        t.save_rows(rows, path)
        back = t.load_rows(path)
        assert [r["Role"] for r in back] == ["ML Engineer", "AI Engineer"], "newest first"
        assert back[1]["Link"] == "https://acme.example/jobs/1" and back[1]["Found"] == date(2026, 1, 2)
        assert back[1]["Status"] == "Found" and back[1]["CV"] == "Me_CV_Acme.docx"


def test_formula_text_stays_text():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "t.xlsx"
        t.save_rows([job(company='=HYPERLINK("http://x","y")')], path)
        assert load_workbook(path).worksheets[0]["B2"].data_type == "s"


def test_update():
    rows = [job(Status="Found"), job(role="ML Engineer", link="https://acme.example/jobs/2")]
    for bad in (dict(company="Acme"), dict(company="Nobody"), dict(company=""),
                dict(company="Acme", title="ML", Status="Maybe")):
        try:
            t.update_job(rows, **bad)
        except t.TrackerError:
            continue
        raise AssertionError(f"should be refused: {bad}")
    t.update_job(rows, "acme", "AI", Status="Applied", Reply="")
    assert rows[0]["Status"] == "Applied" and "Status" not in rows[1]
    assert rows[0]["Applied on"] == date.today()
    t.update_job(rows, "acme", "AI", Status="Interview", Reply="Call on Monday")
    t.update_job(rows, "acme", "ML", Status="Applied", **{"Applied on": date(2026, 1, 5)})
    assert rows[1]["Applied on"] == date(2026, 1, 5), "a given date is kept"


def test_merge():
    base = [job(Status="Found"), job("Gone", link="https://g.example"), job("Old", link="https://o.example")]
    pc = copy(base)
    pc[0]["Status"], pc[0]["My notes"] = "Applied", "call them"
    del pc[1]
    pc.append(job("Mine", link="https://m.example"))
    main = copy(base)
    main[0]["Reply"] = "Interview invite"
    main.append(job("New", link="https://n.example"))
    merged = {r["Company"]: r for r in t.merge(main, pc, base)}
    assert set(merged) == {"Acme", "Old", "Mine", "New"}
    assert merged["Acme"]["Status"] == "Applied" and merged["Acme"]["Reply"] == "Interview invite"
    assert merged["Acme"]["My notes"] == "call them"


def test_merge_when_pc_missed_updates():
    base = [job(Status="Found")]
    main = [job(Status="Rejected")]
    assert t.merge(main, copy(base), base)[0]["Status"] == "Rejected"
    cleared = [job(Status="Found", Reply="x")]
    assert not t.merge(copy(cleared), [job(Status="Found")], cleared)[0]["Reply"], "a cell cleared on the PC stays clear"


if __name__ == "__main__":
    tests = [fn for name, fn in list(globals().items()) if name.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print(f"All {len(tests)} test groups pass")
