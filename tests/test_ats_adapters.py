import json, sys
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
from job_finder import sources as S
from job_finder.models import CompanySeed

RESP = {}
def fake(url, body=None, headers=None, opener=None, accept="application/json"):
    for prefix, value in RESP.items():
        if url.startswith(prefix):
            return value
    raise S.SourceError("no fake for " + url)
S._fetch_text = fake
co = CompanySeed("Acme", "x", "acme")

RESP["https://apply.workable.com/api/v1/widget/accounts/acme"] = json.dumps({"jobs": [
    {"title": "ML Engineer", "shortcode": "AB1", "url": "https://apply.workable.com/j/AB1", "city": "Dubai", "country": "UAE",
     "telecommuting": True, "description": "<p>PyTorch</p>", "published_on": "2026-12-01", "employment_type": "Full-time"}]})
j = S.workable_jobs(co)
assert len(j) == 1 and j[0].location == "Dubai, UAE" and j[0].workplace_type == "remote" and "PyTorch" in j[0].description, j

RESP["https://api.smartrecruiters.com/v1/companies/acme/postings"] = json.dumps({"content": [
    {"id": "1", "name": "Computer Vision Engineer", "location": {"fullLocation": "Berlin, Germany", "remote": False},
     "releasedDate": "2026-12-02T00:00:00Z", "typeOfEmployment": {"label": "Full-time"}}]})
j = S.smartrecruiters_jobs(co)
assert len(j) == 1 and j[0].url == "https://jobs.smartrecruiters.com/acme/1" and j[0].location == "Berlin, Germany", j  # de-duplicated across queries

RESP["https://acme.recruitee.com/api/offers/"] = json.dumps({"offers": [
    {"id": 7, "title": "LLM Engineer", "careers_url": "https://acme.recruitee.com/o/llm", "city": "Amsterdam", "country": "NL",
     "description": "<b>RAG</b>", "status": "published", "remote": True},
    {"id": 8, "title": "Draft", "status": "draft"}]})
j = S.recruitee_jobs(co)
assert len(j) == 1 and j[0].title == "LLM Engineer" and "RAG" in j[0].description, j

RESP["https://acme.jobs.personio.de/xml"] = """<workzag-jobs><position><id>5</id><office>Munich</office>
<additionalOffices><office>Berlin</office></additionalOffices><name>ML Engineer</name>
<jobDescriptions><jobDescription><name>Tasks</name><value>&lt;p&gt;Train models&lt;/p&gt;</value></jobDescription></jobDescriptions>
<createdAt>2026-12-03T10:00:00+00:00</createdAt><applyUrl>https://acme.jobs.personio.de/job/5</applyUrl></position></workzag-jobs>"""
j = S.personio_jobs(co)
assert len(j) == 1 and j[0].location == "Munich, Berlin" and "Train models" in j[0].description, j

# parallel fetch: order preserved, errors isolated
def boom(c):
    raise S.SourceError("nope")
S.ATS_FETCHERS["boom"] = boom
res = S.fetch_company_boards([CompanySeed("A", "workable", "acme"), CompanySeed("B", "boom", "b"), CompanySeed("C", "zzz", "c")])
assert [r[0].name for r in res] == ["A", "B", "C"]
assert res[0][1] and res[1][1] is None and "nope" in res[1][2] and res[2][1] is None
print("ats adapter tests ok")


def _test_workable_host_cap():
    """Workable boards are fetched at most two at a time, however many workers the search uses."""
    import threading, time
    live, peak, lock = [0], [0], threading.Lock()

    def slow(company):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
        return []

    original = S.ATS_FETCHERS["workable"]
    S.ATS_FETCHERS["workable"] = slow
    try:
        results = S.fetch_company_boards([CompanySeed(f"c{i}", "workable", f"c{i}") for i in range(8)], workers=8)
    finally:
        S.ATS_FETCHERS["workable"] = original
    assert all(jobs == [] for _, jobs, _ in results), results
    assert peak[0] <= 2, peak[0]
    print("workable host cap test ok")


_test_workable_host_cap()
