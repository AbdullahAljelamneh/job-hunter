import json, sys
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
from job_finder import sources as S

RESP = {}
CALLS = []
def fake(url, body=None, headers=None, opener=None, accept="application/json"):
    CALLS.append((url, body, headers))
    for prefix, value in RESP.items():
        if url.startswith(prefix):
            return value(body) if callable(value) else value
    raise S.SourceError("no fake for " + url)
S._fetch_text = fake

# Himalayas
RESP["https://himalayas.app/jobs/api"] = json.dumps({"jobs": [{"title": "ML Engineer", "companyName": "Acme", "guid": "https://himalayas.app/companies/acme/jobs/ml", "applicationLink": "https://acme.com/apply", "locationRestrictions": ["Jordan", "UAE"], "pubDate": 1765500000, "description": "<p>PyTorch</p>", "minSalary": 100000, "maxSalary": 150000, "currency": "USD", "salaryPeriod": "year", "employmentType": "Full Time"}]})
j = S.himalayas_jobs(); assert len(j) == 1 and j[0].location == "Jordan, UAE" and j[0].apply_url == "https://acme.com/apply" and j[0].published_at.startswith("2025-12"), j

# YC HN jobs
RESP["https://hacker-news.firebaseio.com/v0/jobstories.json"] = json.dumps([1, 2])
RESP["https://hacker-news.firebaseio.com/v0/item/1.json"] = json.dumps({"id": 1, "title": "Moonshot (YC W24) Is Hiring a Founding AI Engineer", "url": "https://moonshot.ai/jobs", "time": 1765500000, "type": "job"})
RESP["https://hacker-news.firebaseio.com/v0/item/2.json"] = json.dumps({"id": 2, "title": "Foo (YC S23) is hiring ML engineers in SF", "text": "Remote ok", "time": 1765500000})
j = S.yc_hn_jobs()
assert [(x.company, x.title) for x in j] == [("Moonshot", "Founding AI Engineer"), ("Foo", "ML engineers in SF")], [(x.company, x.title) for x in j]
assert j[1].url == "https://news.ycombinator.com/item?id=2"

# HN Who's hiring
RESP["https://hn.algolia.com/api/v1/search_by_date"] = json.dumps({"hits": [{"title": "Ask HN: Who wants to be hired? (December 2026)", "objectID": "9"}, {"title": "Ask HN: Who is hiring? (December 2026)", "objectID": "10"}]})
RESP["https://hn.algolia.com/api/v1/items/10"] = json.dumps({"children": [
    {"id": 11, "author": "a", "created_at": "2026-12-01T17:00:00Z", "text": "Acme Health | Senior ML Engineer | Remote (Worldwide) | https://acme.com/careers<p>We use PyTorch and DICOM."},
    {"id": 12, "author": "b", "text": "free form comment with no pipes"},
    {"id": 13, "author": None, "text": None, "deleted": True},
]})
j = S.hn_whos_hiring_jobs()
assert len(j) == 1 and j[0].company == "Acme Health" and j[0].title == "Senior ML Engineer" and j[0].location == "Remote (Worldwide)" and j[0].apply_url == "https://acme.com/careers" and j[0].workplace_type == "remote", j

# Consider
RESP["https://jobs.a16z.com/jobs"] = '<script>window.serverInitialData = {"csrfToken":"tok12345678","board":{"id":"andreessen-horowitz","isParent":true}};</script>'
pages = iter([
    {"jobs": [{"title": "Applied AI Engineer", "companyName": "Hippo", "url": "https://jobs.ashbyhq.com/hippo/1", "locations": ["New York"], "remote": True, "timeStamp": "2026-12-10T00:00:00Z", "salary": {"minValue": 150000, "maxValue": 200000, "currency": {"value": "USD"}, "period": {"value": "year"}}}] * 2, "meta": {"sequence": "abc"}},
    {"jobs": [{"title": "CV Engineer", "companyName": "Eye", "applyUrl": "https://boards.greenhouse.io/eye/2", "timeStamp": 1765500000000}], "meta": {}},
])
RESP["https://jobs.a16z.com/api-boards/search-jobs"] = lambda body: json.dumps(next(pages))
CALLS.clear()
j = S.consider_board_jobs("a16z portfolio", "jobs.a16z.com", "x", page_size=2)
assert len(j) == 3 and j[0].location == "New York, Remote" and j[0].workplace_type == "remote" and "USD" in j[0].salary and j[2].url.startswith("https://boards.greenhouse.io"), j
post = [c for c in CALLS if c[1]]
assert post[0][2]["X-CSRF-Token"] == "tok12345678" and post[0][1]["board"]["id"] == "andreessen-horowitz" and post[1][1]["meta"]["sequence"] == "abc"

# Getro (Accel, General Catalyst)
def getro(body):
    if body["query"] != "machine learning" or body["page"] > 0:
        return json.dumps({"results": {"jobs": [], "count": 0}})
    job = {"id": 7, "title": "ML Engineer", "url": "https://careers.acme.com/ml", "work_mode": "remote", "locations": ["United States"], "created_at": 1797011948, "skills": ["PyTorch"], "compensation_public": True, "compensation_amount_min_cents": 19600000, "compensation_amount_max_cents": 29400000, "compensation_currency": "USD", "compensation_period": "year", "organization": {"name": "Acme"}}
    return json.dumps({"results": {"jobs": [job, dict(job), {"title": "No url"}], "count": 3}})
RESP["https://api.getro.com/api/v2/collections/8672/search/jobs"] = getro
CALLS.clear()
j = S.getro_board_jobs("Accel portfolio", "8672", "jobs.accel.com")
assert len(j) == 1 and j[0].company == "Acme" and j[0].location == "United States, Remote" and j[0].workplace_type == "remote" and j[0].salary == "196000-294000 USD per year" and j[0].published_at.startswith("2026-12"), j
assert CALLS[0][2]["Origin"] == "https://jobs.accel.com" and CALLS[0][1]["hitsPerPage"] == 20

# Startup news
RESP["https://techcrunch.com/"] = '<rss><channel><item><title>Acme raises $20M Series A</title><link>https://tc.com/a</link><description>&lt;p&gt;AI health&lt;/p&gt;</description><pubDate>Fri, 11 Dec 2026</pubDate></item></channel></rss>'
RESP["https://www.producthunt.com/feed"] = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Tickabee</title><link rel="alternate" href="https://www.producthunt.com/products/tickabee"/><content type="html">&lt;p&gt;Tagline&lt;/p&gt;</content><published>2026-11-10T09:48:26-08:00</published></entry></feed>'
items, errors = S.startup_news()
assert not errors and [i["title"] for i in items] == ["Acme raises $20M Series A", "Tickabee"] and items[1]["url"].endswith("tickabee"), (items, errors)

assert len(S.PUBLIC_FEEDS) == 17 and len({n for n, _, _ in S.PUBLIC_FEEDS}) == 17
print("all offline source tests passed")

# Employer descriptions for VC board jobs
RESP["https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"] = json.dumps({"content": "&lt;p&gt;We use PyTorch and DICOM&lt;/p&gt;"})
assert S.ats_description("https://job-boards.greenhouse.io/acme/jobs/123?gh_src=x") == "We use PyTorch and DICOM"
RESP["https://api.lever.co/v0/postings/eye/0b5c1d2e-1111-2222-3333-444455556666"] = json.dumps({"descriptionPlain": "Vision team.", "lists": [{"text": "Requirements", "content": "<li>Python</li>"}]})
assert S.ats_description("https://jobs.lever.co/eye/0b5c1d2e-1111-2222-3333-444455556666/apply") == "Vision team. Requirements: Python"
RESP["https://api.ashbyhq.com/posting-api/job-board/hippo"] = json.dumps({"jobs": [{"jobUrl": "https://jobs.ashbyhq.com/hippo/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "descriptionPlain": "Medical imaging ML"}]})
assert S.ats_description("https://jobs.ashbyhq.com/hippo/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee") == "Medical imaging ML"
assert S.ats_description("https://careers.example.com/job/1") == ""

# Search fills descriptions only for top title matches, once each
import tempfile
from job_finder import search as SR
from job_finder.models import Job, SearchProfile
from job_finder.storage import Store
store = Store(tempfile.mkdtemp() + "/t.db")
store.save_job(Job(source="Sequoia portfolio", source_job_id="1", company="Acme", title="Machine Learning Engineer", url="https://job-boards.greenhouse.io/acme/jobs/123", apply_url="https://job-boards.greenhouse.io/acme/jobs/123"))
store.save_job(Job(source="Sequoia portfolio", source_job_id="2", company="Acme", title="Office Manager", url="https://job-boards.greenhouse.io/acme/jobs/999"))
profile = SearchProfile("p", "P", target_roles=["Machine Learning Engineer"], skills=["PyTorch", "DICOM"])
CALLS.clear()
assert SR._fill_descriptions(store, profile, 20) == (1, 1)
assert [c[0] for c in CALLS] == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"], CALLS
row = [r for r in store.candidate_jobs("p") if r["title"] == "Machine Learning Engineer"][0]
assert "PyTorch" in row["description"] and SR.score_job(row, profile)["matched_skills"] == ["PyTorch", "DICOM"]
CALLS.clear()
assert SR._fill_descriptions(store, profile, 20) == (0, 0) and not CALLS
print("description fill tests passed")

# a16z (new site) and YC Work at a Startup
RESP.pop("https://jobs.a16z.com/jobs", None)
RESP["https://jobs.a16z.com/jobs?titlePrefix="] = '<main><article class="x"><div data-nosnippet="true" class="y"><a class="z" href="/jobs/dyno">Dyno &amp; Co</a></div><h2 class="h"><a class="after" href="/jobs/dyno/789--sr-ml">Sr. ML Engineer</a></h2><div class="m"><span class="i"><span class="j"><svg class="s"><path d="x"/></svg>Remote; Watertown, MA</span></span><span><span>·</span><time dateTime="2026-08-18T16:58:27.000Z">Posted</time></span></div><a href="https://job-boards.greenhouse.io/dyno/jobs/789" target="_blank" rel="noopener">Apply</a></article></main>'
j = S.a16z_jobs(("machine learning", "ai engineer"))
assert len(j) == 1 and j[0].company == "Dyno & Co" and j[0].title == "Sr. ML Engineer" and j[0].location == "Remote; Watertown, MA" and j[0].workplace_type == "remote" and j[0].apply_url == "https://job-boards.greenhouse.io/dyno/jobs/789" and j[0].published_at.startswith("2026-08"), j
RESP["https://www.workatastartup.com/jobs/search?q="] = json.dumps({"jobs": [{"id": 93644, "title": "MTS, Radiology Foundation Model", "jobType": "Full-time", "location": "San Francisco, CA, US / Remote (US)", "roleType": "Research", "salary": "$150K - $320K", "companyName": "Eden", "companyBatch": "S18", "companyOneLiner": "Clinical AI."}]})
j = S.waas_jobs(("a", "b"))
assert len(j) == 1 and j[0].url == "https://www.workatastartup.com/jobs/93644" and j[0].salary == "$150K - $320K" and "Clinical AI" in j[0].description and j[0].workplace_type == "remote", j
assert S.ats_supported("https://jobs.ashbyhq.com/x/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee") and not S.ats_supported("https://ats.rippling.com/x/1")
print("a16z and Work at a Startup tests passed")

# X hiring posts: off with no token, and posts become leads when a token is set
import os, tempfile
from pathlib import Path
S.X_CONFIG_PATH = Path(tempfile.mkdtemp()) / "x.json"
os.environ.pop("X_BEARER_TOKEN", None)
assert S.x_jobs() == [] and not S.x_jobs.enabled(), "no key, no calls"
S.X_CONFIG_PATH.write_text(json.dumps({"bearer_token": "t0k"}), encoding="utf-8")
RESP["https://api.x.com/2/tweets/search/recent"] = json.dumps({
    "data": [{"id": "77", "author_id": "5", "created_at": "2026-12-22T10:00:00.000Z",
              "text": "We're hiring an AI Engineer\nRemote, MENA. Python, RAG, LLM agents."}],
    "includes": {"users": [{"id": "5", "name": "Acme AI", "username": "acmeai"}]}})
before = len(CALLS)
j = S.x_jobs()
assert S.x_jobs.enabled() and len(j) == 1, j
assert j[0].company == "Acme AI" and j[0].url == "https://x.com/acmeai/status/77" and "AI Engineer" in j[0].title, j[0]
assert CALLS[before][2] == {"Authorization": "Bearer t0k"}, CALLS[before]
print("X hiring posts tests passed")

# Workable: the widget API answers 429, so the careers-page API is used, with descriptions only for AI titles
def _wk(body):
    return json.dumps({"total": 2, "results": [
        {"shortcode": "AAA", "title": "Junior AI Engineer", "location": {"city": "Amman", "country": "Jordan"},
         "workplace": "remote", "published": "2026-12-20T00:00:00.000Z", "type": "full"},
        {"shortcode": "BBB", "title": "Accountant", "location": {"city": "Riyadh", "country": "Saudi Arabia"},
         "workplace": "on_site", "published": "2026-12-01T00:00:00.000Z"}]})
def _limited(body):
    raise S.SourceError("HTTP 429 from apply.workable.com")
RESP["https://apply.workable.com/api/v1/widget/accounts/mena"] = _limited
RESP["https://apply.workable.com/api/v3/accounts/mena/jobs"] = _wk
RESP["https://apply.workable.com/api/v2/accounts/mena/jobs/AAA"] = json.dumps({"description": "<p>RAG</p>", "requirements": "<p>0-2 years</p>"})
before = len(CALLS)
j = S.workable_jobs(S.CompanySeed("Mena", "workable", "mena"))
assert [(x.title, x.location, x.workplace_type) for x in j] == [("Junior AI Engineer", "Amman, Jordan", "remote"), ("Accountant", "Riyadh, Saudi Arabia", "onsite")], j
assert "RAG" in j[0].description and j[1].description == "" and j[0].url == "https://apply.workable.com/mena/j/AAA/"
assert not any("jobs/BBB" in c[0] for c in CALLS[before:]), "no detail call for non-AI titles"
print("Workable careers-page fallback tests passed")
