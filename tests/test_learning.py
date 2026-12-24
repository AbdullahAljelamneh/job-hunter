"""Offline tests for learning from ratings and the optional AI re-rank. Run: python tests\\test_learning.py ."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "."))
os.environ.pop("OPENROUTER_API_KEY", None)
work = tempfile.mkdtemp()
os.chdir(work)  # ai_rank reads data/openrouter.json relative to the working folder

from job_finder import ai_rank, search as SR
ai_rank.find_claude = lambda: ""  # never call a real AI from a test
from job_finder.learning import adjust, learn
from job_finder.models import Job, SearchProfile
from job_finder.storage import Store

SR.PUBLIC_FEEDS = []  # no network in this test
store = Store(os.path.join(work, "t.db"))
profile = SearchProfile("p", "P", target_roles=["Machine Learning Engineer", "Computer Vision Engineer"],
                        skills=["PyTorch", "DICOM"], min_score=0)


def job(i, title, company, location, description=""):
    j = Job(source="Test", source_job_id=str(i), company=company, title=title, url=f"https://x/{i}",
            location=location, description=description)
    return store.save_job(j)[0]


# Ratings: likes medical imaging, dislikes senior/staff and US-only
liked = job(1, "Machine Learning Engineer, Medical Imaging", "Rad AI", "Remote worldwide", "PyTorch DICOM radiology")
disliked = job(2, "Ads Machine Learning Engineer", "BigCo", "United States", "PyTorch ads ranking")
rows = {r["dedupe_key"]: r for r in store.candidate_jobs("p")}
from job_finder.learning import job_snapshot
store.add_feedback(liked, "p", 1, "love medical imaging", job_snapshot(rows[liked]))
store.add_feedback(disliked, "p", -1, "too senior, ads", job_snapshot(rows[disliked]))
store.set_job_state(liked, "saved"); store.set_job_state(disliked, "dismissed")
fb = store.list_feedback("p")
assert len(fb) == 2 and fb[0]["snapshot"]["title"]
model = learn(fb)
up, why_up = adjust({"title": "Computer Vision Engineer", "company": "Scan", "description": "medical imaging startup"}, model)
down, why_down = adjust({"title": "Ads Computer Vision Engineer", "company": "AdTech", "description": "ads platform"}, model)
assert up > 0 and down < 0, (up, why_up, down, why_down)

# Search applies learning; disliked-like job ranks below the liked-like one
a = job(3, "Computer Vision Engineer", "Scan", "Remote worldwide", "medical imaging, PyTorch")
b = job(4, "Ads Computer Vision Engineer", "AdTech", "Remote worldwide", "ads, PyTorch")
summary = SR.run_search(store, profile, company_batch_size=0)
ranked = [r["dedupe_key"] for r in store.run_jobs(summary["run_id"])]
assert ranked.index(a) < ranked.index(b), ranked
notes = json.loads([r for r in store.run_jobs(summary["run_id"]) if r["dedupe_key"] == a][0]["match_notes_json"])
assert any("Learned from your ratings" in n for n in notes), notes
assert not any(s["source"] == "AI re-rank" for s in summary["sources"]), "AI must stay off without a key"

# AI re-rank with a fake OpenRouter: flips the order, caches, and survives errors
ai_rank.save_config(provider="openrouter", api_key="test-key", model="test/model", top_n=10)
assert ai_rank.is_ready()
calls = []


def fake_post(payload, api_key):
    calls.append(payload)
    assert api_key == "test-key" and payload["model"] == "test/model"
    text = payload["messages"][1]["content"]
    assert "LIKED: Machine Learning Engineer, Medical Imaging" in text and "love medical imaging" in text
    jobs = [line for line in text.split("\n") if line.startswith("[")]
    results = [{"id": i, "fit": 95 if "Ads" in line else 55, "why": "test"} for i, line in enumerate(jobs)]
    return {"choices": [{"message": {"content": "```json\n" + json.dumps({"results": results}) + "\n```"}}], "usage": {"cost": 0.0012}}


ai_rank._post = fake_post
for key in (a, b):
    store.set_job_state(key, "unseen")
with store.connect() as conn:
    conn.execute("UPDATE jobs SET recommended_profiles_json='[]'")
summary = SR.run_search(store, profile, company_batch_size=0)
ranked = [r["dedupe_key"] for r in store.run_jobs(summary["run_id"])]
assert ranked.index(b) < ranked.index(a), ranked
status = [s for s in summary["sources"] if s["source"] == "AI re-rank"][0]
assert status["status"] == "updated" and "$0.0012" in status["detail"], status
assert len(calls) == 1

with store.connect() as conn:
    conn.execute("UPDATE jobs SET recommended_profiles_json='[]'")
summary = SR.run_search(store, profile, company_batch_size=0)
assert len(calls) == 1, "second search should use cached AI scores"


def failing_post(payload, api_key):
    raise ai_rank.AIRankError("OpenRouter HTTP 401: bad key")


ai_rank._post = failing_post
store.add_feedback(a, "p", 1, "", job_snapshot(rows[liked]))  # changes ratings -> cache invalid -> new call
store.set_job_state(a, "unseen")
with store.connect() as conn:
    conn.execute("UPDATE jobs SET recommended_profiles_json='[]'")
summary = SR.run_search(store, profile, company_batch_size=0)
assert any("AI re-rank skipped" in e for e in summary["errors"]) and summary["recommendation_count"] >= 1

assert ai_rank.parse_results('{"results":[{"id":"[1]","fit":"70","why":"ok"},{"id":9,"fit":5}]}', 2) == {1: (70.0, "ok")}
print("learning and AI re-rank tests passed")
cut = '{"results": [{"id": "0", "fit": 80, "why": "great"}, {"id": "1", "fit": 30, "why": "meh"}, {"id": "2", "fit": 9'
assert ai_rank.parse_results(cut, 3) == {0: (80.0, "great"), 1: (30.0, "meh")}
try:
    ai_rank.parse_results("Sorry, I cannot help.", 3); raise SystemExit("expected failure")
except ai_rank.AIRankError:
    pass
print("partial AI reply tests passed")
