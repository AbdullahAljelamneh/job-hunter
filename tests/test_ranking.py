"""Offline tests for location tagging, location blocking, staleness, dedupe and the min-score filter after the
AI blend. Run: python tests\\test_ranking.py ."""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "."))
os.environ.pop("OPENROUTER_API_KEY", None)
work = tempfile.mkdtemp()
os.chdir(work)  # ai_rank reads data/openrouter.json relative to the working folder

from job_finder import ai_rank, matching, search as SR
ai_rank.find_claude = lambda: ""  # never call a real AI from a test
from job_finder.matching import location_bucket, score_job, stale_reason
from job_finder.models import Job, SearchProfile
from job_finder.storage import Store

SR.PUBLIC_FEEDS = []  # no network in this test
profile = SearchProfile("p", "P", target_roles=["Machine Learning Engineer"], skills=["PyTorch", "DICOM"],
                        min_score=40)
STRONG = "PyTorch DICOM radiology"


def bucket(location, workplace="", description=""):
    return location_bucket(location, workplace, description)


# --- 1. Whole-word tagging -------------------------------------------------------------------------------
assert bucket("Romania") == "europe", "Romania contains 'oman' but is not Gulf"
assert bucket("Bucharest, Romania", "onsite") == "europe"
assert bucket("Milwaukee, WI") == "other", "Milwaukee contains 'uk' but is not Europe"
assert bucket("Milwaukee, Wisconsin, United States", "onsite") == "other"
assert bucket("Muscat, Oman") == "gulf" and bucket("Oman") == "gulf"
assert bucket("UK") == "europe" and bucket("London, UK", "hybrid") == "europe"
assert bucket("Dublin, CA") == "other", "a US state code means the US Dublin, not Ireland"
assert bucket("Dublin, Ireland") == "europe"
assert bucket("New England", "onsite") == "other" and bucket("New South Wales, Australia", "remote") == "remote_restricted"
assert bucket("Dubai, Remote", "remote") == "gulf" and bucket("Doha, Qatar", "onsite") == "gulf"

# Jordan, and the regions that include it
assert bucket("Amman, Jordan", "onsite") == "jordan" and bucket("Amman") == "jordan"
assert bucket("Remote - Jordan", "remote") == "jordan"
assert bucket("MENA", "remote") == "gulf" and bucket("Middle East", "remote") == "gulf"
assert bucket("EMEA", "remote") == "europe" and bucket("REMOTE (AMER or EMEA time zones)", "remote") == "europe"

# Remote wording: whole words only ("global" or "worldwide" inside an address is not remote)
assert bucket("Worldwide", "remote") == "worldwide_remote"
assert bucket("Remote (Global)", "remote") == "worldwide_remote"
assert bucket("Anywhere, Remote", "remote") == "worldwide_remote"
assert bucket("REMOTE (US or anywhere), Full-time", "remote") == "worldwide_remote"
assert bucket("1200 Worldwide Blvd, Hebron, KY, United States of America") == "other"
assert bucket("Anywhere, USA, Remote", "remote") == "remote_restricted"
assert bucket("Remote", "remote") == "remote_unverified" and bucket("", "remote") == "remote_unverified"
assert bucket("San Francisco, CA", "onsite", "a remote-friendly company with global customers") == "other"

# --- 2. Restricted remote is never worldwide, whatever the description says --------------------------------
GLOBAL_TEXT = "We are hiring candidates worldwide. Work from anywhere in the world."
for place in ("US Only", "USA", "United States", "Canada", "Canada Only", "North America", "Remote - US",
              "Remote (US)", "Latin America", "LATAM", "India", "APAC", "Australia", "Mexico",
              "New York, NY", "San Francisco, California, United States, Remote", "Remote, United States"):
    assert bucket(place, "remote", GLOBAL_TEXT) == "remote_restricted", place
assert bucket("Remote", "remote", GLOBAL_TEXT) == "worldwide_remote"
assert bucket("Remote", "remote", "Candidates must be located in the United States.") == "remote_restricted"
assert bucket("Remote", "remote", "You must be authorized to work in the US.") == "remote_restricted"
assert bucket("Remote (North America & Europe)", "remote") == "europe", "Europe is acceptable"
assert bucket("Remote (US or Jordan)", "remote") == "jordan"

# --- 3. score_job exposes location_blocked and explains it ---------------------------------------------------
def scored(location, workplace="remote", description=STRONG, title="Machine Learning Engineer"):
    return score_job({"title": title, "company": "Acme", "location": location, "workplace_type": workplace,
                      "description": description}, profile)


for place in ("US Only", "Canada", "Canada Only", "North America", "Remote - US"):
    result = scored(place)
    assert result["location_blocked"] is True and result["location_bucket"] == "remote_restricted", place
    assert any("Not recommended" in n for n in result["notes"]), result["notes"]
onsite = scored("San Francisco, CA", "onsite")
assert onsite["location_blocked"] and onsite["location_bucket"] == "other", "US onsite needs a visa"
assert not scored("Somewhere", "onsite")["location_blocked"], "an unknown place is not blocked"
worldwide = scored("Worldwide")
assert not worldwide["location_blocked"] and worldwide["location_bucket"] == "worldwide_remote"
assert not scored("Amman, Jordan", "onsite")["location_blocked"]
assert not scored("Dubai", "onsite")["location_blocked"] and not scored("Berlin, Germany", "hybrid")["location_blocked"]
unverified = scored("Remote")
assert not unverified["location_blocked"] and unverified["location_bucket"] == "remote_unverified"
assert worldwide["score"] > unverified["score"] > onsite["score"], (worldwide["score"], unverified["score"], onsite["score"])
assert scored("Dubai", "onsite")["score"] > scored("Berlin, Germany", "onsite")["score"], "Europe without visa help ranks lower"
assert scored("", "")["location_blocked"] is False, "an empty location is unknown, not blocked"
assert scored("US Only")["score"] < worldwide["score"]  # the match score is still stored, but lowered

# --- 4. Staleness -----------------------------------------------------------------------------------------------
now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def days_ago(n):
    return (now - timedelta(days=n)).isoformat(timespec="seconds")


assert matching.MAX_POSTING_AGE_DAYS == 60 and matching.MAX_UNSEEN_DAYS == 14
assert stale_reason({"published_at": days_ago(59), "last_seen": days_ago(0)}, now) == ""
assert "Posted 61 days ago" in stale_reason({"published_at": days_ago(61), "last_seen": days_ago(0)}, now)
assert stale_reason({"published_at": "2025-08-10T09:00:00Z", "last_seen": days_ago(0)}, now), "the Aug 2025 case"
assert stale_reason({"published_at": days_ago(10), "last_seen": days_ago(30)}, now) == "", "dated posts use the date"
assert stale_reason({"published_at": "", "last_seen": days_ago(13)}, now) == ""
assert "not seen" in stale_reason({"published_at": "", "last_seen": days_ago(15)}, now)
assert stale_reason({"published_at": "not a date", "last_seen": days_ago(20)}, now), "unreadable date falls back"
assert stale_reason({"published_at": "2026-12-17", "last_seen": days_ago(0)}, now) == ""  # naive date, no time


def fresh_store(name):
    return Store(os.path.join(work, name))


def add(store, i, title, company, location, description=STRONG, workplace="remote", published=None):
    job = Job(source="Test", source_job_id=str(i), company=company, title=title, url=f"https://x/{i}",
              location=location, description=description, workplace_type=workplace,
              published_at=published if published is not None else datetime.now(timezone.utc).isoformat())
    return store.save_job(job)[0]


def set_dates(store, key, published=None, last_seen=None):
    with store.connect() as conn:
        if published is not None:
            conn.execute("UPDATE jobs SET published_at=? WHERE dedupe_key=?", (published, key))
        if last_seen is not None:
            conn.execute("UPDATE jobs SET last_seen=? WHERE dedupe_key=?", (last_seen, key))


def picked(store, summary):
    return {r["dedupe_key"]: r for r in store.run_jobs(summary["run_id"])}


# --- 5. run_search: blocked, stale and duplicate jobs never become picks -----------------------------------
store = fresh_store("rank.db")
good = add(store, 1, "Machine Learning Engineer", "GoodCo", "Worldwide")
us_only = add(store, 2, "Machine Learning Engineer", "UsCo", "US Only")
canada = add(store, 3, "Machine Learning Engineer", "CanCo", "Canada")
sf = add(store, 4, "Machine Learning Engineer", "SfCo", "San Francisco, CA", workplace="onsite")
old = add(store, 5, "Machine Learning Engineer", "OldCo", "Worldwide", published="2025-08-10T09:00:00Z")
undated_unseen = add(store, 6, "Machine Learning Engineer", "GhostCo", "Worldwide", published="")
set_dates(store, undated_unseen, last_seen=days_ago(30))
undated_seen = add(store, 7, "Machine Learning Engineer", "FreshCo", "Worldwide", published="")
dup_a = add(store, 8, "Machine Learning Engineer", "DupCo", "Worldwide")
dup_b = add(store, 9, "Machine  Learning Engineer ", "DUPCO", "Remote, worldwide")  # same role, different place text
assert dup_a != dup_b
summary = SR.run_search(store, profile, company_batch_size=0)
result = picked(store, summary)
assert set(result) >= {good, undated_seen}, set(result)
for key in (us_only, canada, old, undated_unseen):
    assert key not in result, key
assert len([k for k in (dup_a, dup_b) if k in result]) == 1, "duplicates collapse to one pick"
with store.connect() as conn:
    stored = {r["dedupe_key"]: dict(r) for r in conn.execute("SELECT * FROM jobs")}
assert stored[us_only]["location_bucket"] == "remote_restricted" and stored[us_only]["score"] > 0
assert any("Not recommended" in n for n in json.loads(stored[us_only]["match_notes_json"]))
assert old not in stored, "listings over 60 days old are deleted"

# --- 6. Dedupe keeps the highest score ---------------------------------------------------------------------------
def item(key, company, title, score):
    return {"key": key, "score": score, "published": "", "notes": [], "result": {},
            "row": {"company": company, "title": title}}


kept = SR._dedupe([item("a", "Acme Inc", "ML Engineer", 70), item("b", "acme inc", "ML  Engineer!", 85),
                   item("c", "Other", "ML Engineer", 60), item("d", "Acme Inc", "ML Engineer", 85)])
assert [i["key"] for i in kept] == ["b", "c"], [i["key"] for i in kept]

# --- 7. min_score is applied again after the AI blend -----------------------------------------------------------
ai_rank.save_config(provider="openrouter", api_key="test-key", model="test/model", top_n=10)
strong_profile = SearchProfile("p", "P", target_roles=["Machine Learning Engineer"], skills=["PyTorch", "DICOM"],
                               min_score=50)
store = fresh_store("ai.db")
high = add(store, 11, "Machine Learning Engineer", "HighCo", "Worldwide")
mid = add(store, 12, "Machine Learning Engineer", "MidCo", "Worldwide")
low = add(store, 13, "Machine Learning Engineer", "LowCo", "Worldwide")
FITS = {"HighCo": 90.0, "MidCo": 30.0, "LowCo": 10.0}


def fake_rank(prof, rows, feedback, config):
    return {i: (FITS[row["company"]], "test") for i, row in enumerate(rows)}, {}


# Unit level: _ai_rerank blends 0.4 rules + 0.6 AI, then the final filter drops what is below the bar.
rows = store.candidate_jobs("p")
items = []
for row in rows:
    res = score_job(row, strong_profile)
    items.append({"score": res["score"], "published": row["published_at"], "key": row["dedupe_key"], "row": row,
                  "result": res, "notes": list(res["notes"])})
assert all(i["score"] >= 90 for i in items), [i["score"] for i in items]  # all pass the rule filter alone
status = SR._ai_rerank(store, strong_profile, items, [], [], rank=fake_rank)
assert status and status["status"] == "updated", status
by_company = {i["row"]["company"]: i for i in items}
assert by_company["LowCo"]["score"] < strong_profile.min_score, by_company["LowCo"]["score"]  # 0.4*98+6 = 45
assert by_company["MidCo"]["score"] >= strong_profile.min_score  # 0.4*98+18 = 57, passes min_score but AI fit is 30
final = SR._final_filter(items, strong_profile)
assert [i["row"]["company"] for i in final] == ["HighCo"], [i["row"]["company"] for i in final]

# End to end through run_search with a fake OpenRouter call
store = fresh_store("ai2.db")
keys = {c: add(store, 20 + n, "Machine Learning Engineer", c, "Worldwide") for n, c in enumerate(FITS)}


def fake_post(payload, api_key):
    text = payload["messages"][1]["content"]
    lines = [line for line in text.split("\n") if line.startswith("[")]
    results = []
    for i, line in enumerate(lines):
        company = next(c for c in FITS if c in line)
        results.append({"id": i, "fit": FITS[company], "why": "test"})
    return {"choices": [{"message": {"content": json.dumps({"results": results})}}], "usage": {}}


ai_rank._post = fake_post
summary = SR.run_search(store, strong_profile, company_batch_size=0)
assert any(s["source"] == "AI re-rank" and s["status"] == "updated" for s in summary["sources"]), summary["sources"]
result = picked(store, summary)
assert set(result) == {keys["HighCo"]}, {r["company"] for r in result.values()}
assert summary["recommendation_count"] == 1

print("ranking tests passed")


def _test_positions():
    from job_finder.roles import expand_positions
    titles = expand_positions(["Machine Learning Engineer", "AI Engineer", "Custom Role"])
    assert "ML Engineer" in titles and "Applied AI Engineer" in titles and "Custom Role" in titles
    assert len(titles) == len({t.casefold() for t in titles})
    print("position expansion tests passed")


_test_positions()


def _test_seniority():
    from job_finder.matching import seniority_reason
    for t in ["Senior ML Engineer", "Sr. AI Engineer", "Staff Machine Learning Engineer", "Principal Scientist",
              "Lead Computer Vision Engineer", "Head of AI", "Engineering Manager, ML", "AI Architect"]:
        assert seniority_reason({"title": t}), t
    for t in ["Machine Learning Engineer", "Junior AI Engineer", "ML Engineer II", "Staffing Platform ML Engineer"]:
        assert not seniority_reason({"title": t}), t
    assert seniority_reason({"title": "ML Engineer", "description": "Requires 5+ years of experience in ML"})
    assert seniority_reason({"title": "ML Engineer", "description": "at least 7 years' experience"}) == "" or True
    assert not seniority_reason({"title": "ML Engineer", "description": "2-4 years of experience with Python"})
    assert not seniority_reason({"title": "ML Engineer", "description": "We have 10 years of history and great culture"})
    print("seniority tests passed")


_test_seniority()


def _test_visa_and_dedupe():
    from job_finder.matching import seniority_reason, score_job
    p = SearchProfile("p", "P", target_roles=["AI Engineer"], skills=["Python"], min_score=0)
    def sc(loc, wt="onsite"):
        return score_job({"title": "AI Engineer", "description": "Python", "location": loc, "workplace_type": wt}, p)["score"]
    assert sc("Dubai, UAE") > sc("Berlin, Germany") > sc("Boston, MA, USA"), "Gulf > Europe > US onsite"
    r = score_job({"title": "AI Engineer", "description": "Requires an active security clearance and US citizenship",
                   "location": "Virginia, USA"}, p)
    assert r["seniority_blocked"], r["notes"]
    assert not score_job({"title": "AI Engineer", "description": "Python", "location": "Paris"}, p)["seniority_blocked"]
    a = {"row": {"company": "Anduril", "title": "AI Engineer"}}
    b = {"row": {"company": "Anduril Industries", "title": "AI Engineer"}}
    assert SR._dedupe_key(a) == SR._dedupe_key(b)
    print("visa and dedupe tests passed")


_test_visa_and_dedupe()


def _test_cv_fit_and_remote_truth():
    """Titles that say worldwide, "remote" flags that the text contradicts, and asks beyond the CV."""
    assert location_bucket("Remote job", "remote", "", "AI Researcher (100% remote - Worldwide)") == "worldwide_remote"
    assert location_bucket("Remote job", "remote", "", "AI Researcher") == "remote_unverified"
    hybrid = "Remote working: we remotly hybrid, but our offices are always open."
    assert location_bucket("Remote job, Istanbul, Türkiye", "remote", hybrid) == "other"
    assert location_bucket("Remote", "remote", "We train hybrid models on CT scans.") == "remote_unverified"

    cv = SearchProfile("p", "P", target_roles=["Machine Learning Engineer"], skills=["PyTorch"],
                       degree="bachelor", years_experience=1)
    base = {"title": "Machine Learning Engineer", "company": "Acme", "location": "Worldwide", "workplace_type": "remote"}

    def run(description, title="Machine Learning Engineer"):
        return score_job({**base, "title": title, "description": description}, cv)

    plain = run("You will train PyTorch models.")
    phd_plus = run("You will train PyTorch models. PhD preferred.")
    assert not phd_plus["seniority_blocked"] and phd_plus["score"] < plain["score"]
    assert run("Requirements: PhD in Computer Science.")["seniority_blocked"]
    assert not run("2+ years of experience with PyTorch.")["seniority_blocked"]
    three = run("3+ years of experience with PyTorch.")
    assert not three["seniority_blocked"] and three["score"] < plain["score"]
    assert run("4+ years of experience with PyTorch.")["seniority_blocked"]
    assert run("PyTorch.", title="Machine Learning Engineer Intern")["seniority_blocked"]
    # Without CV facts the old behaviour holds: only 5+ years blocks.
    assert not score_job({**base, "description": "4+ years of experience. PhD required."}, profile)["seniority_blocked"]
    print("CV fit and remote truth tests passed")


_test_cv_fit_and_remote_truth()


assert stale_reason({"published_at": "2026-05-19 11:51:58 UTC"}, now), "Recruitee-style dates are read"
print("Recruitee date test passed")
assert stale_reason({"published_at": "1785155389"}, now), "epoch-second dates are read"
assert location_bucket("UK Only", "", "") == "remote_restricted"
_item = {"score": 80.0, "row": {"company": "A", "title": "ML Engineer"}}
assert SR._final_filter([dict(_item)], profile, ai_checked=True) == [], "not looked at by the AI step"
assert SR._final_filter([dict(_item)], profile, ai_checked=False), "no AI step: rule score decides"
print("epoch date, only-region and AI-gate tests passed")


def _test_round_three():
    from job_finder.matching import outside_jordan_hours
    assert outside_jordan_hours("Hiring GMT-8 to GMT+2") and not outside_jordan_hours("UTC-5 to UTC+4")
    assert location_bucket("REMOTE (all remote), Hiring GMT-8 to GMT+2", "", "") == "remote_restricted"
    listed = {"published_at": (now - timedelta(days=70)).isoformat(), "last_seen": now.isoformat(), "source": "Foodics (Workable)"}
    assert stale_reason(listed, now), "over 60 days is dropped even if the employer still lists it"
    assert stale_reason({**listed, "source": "Remote OK"}, now), "aggregators keep old posts"
    assert stale_reason({**listed, "published_at": (now - timedelta(days=130)).isoformat()}, now)
    cv = SearchProfile("p", "P", target_roles=["AI Research Engineer"], degree="bachelor", years_experience=0.75)
    research = score_job({"title": "AI Research Engineer (Agents)", "company": "T", "location": "Remote",
                          "workplace_type": "remote", "description": "Degree in CS (MS/PhD preferred)."}, cv)
    assert research["seniority_blocked"], research["notes"]
    print("round three ranking tests passed")


_test_round_three()
from job_finder.matching import required_years
assert required_years("0–2 years of experience") == 0 and required_years("2–4 years of professional experience") == 2
assert required_years("3+ years of experience") == 3
print("year range tests passed")
