"""Offline tests for deleting listings older than 60 days. Run: python tests\\test_cleanup.py ."""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "."))
os.environ.pop("OPENROUTER_API_KEY", None)
work = tempfile.mkdtemp()
os.chdir(work)

from job_finder import search as SR
from job_finder.learning import learn
from job_finder.models import Job, SearchProfile
from job_finder.storage import Store

now = datetime.now(timezone.utc)
path = os.path.join(work, "t.db")
store = Store(path)


def ago(days):
    return (now - timedelta(days=days)).isoformat(timespec="seconds")


def make(company, days, source="Test", description="PyTorch"):
    return Job(source=source, source_job_id="", company=company, title="Machine Learning Engineer",
               url="https://x/" + company, location="Worldwide", description=description,
               published_at="" if days is None else ago(days))


def add(company, days, seen=None, **kw):
    key = store.save_job(make(company, days, **kw))[0]
    if seen is not None:
        with store.connect() as conn:
            conn.execute("UPDATE jobs SET last_seen=? WHERE dedupe_key=?", (ago(seen), key))
    return key


def companies():
    with store.connect() as conn:
        return {r["company"] for r in conn.execute("SELECT company FROM jobs")}


# Dates: published over 60 days ago goes; undated ones go once unseen for over 60 days.
add("Fresh", 5); add("Day59", 59)
gone = add("Day61", 61); add("OldBoard", 90, source="OldBoard (greenhouse)")
add("UndatedSeen", None, seen=0); add("Undated59", None, seen=59); add("UndatedGone", None, seen=61)
# Saved, dismissed and rated jobs stay whatever their age.
saved, hidden, rated = add("Saved", 200), add("Hidden", 200), add("Rated", 200)
store.set_job_state(saved, "saved"); store.set_job_state(hidden, "dismissed")
store.add_feedback(rated, "other-profile", 1, "love it", {"title": "ML", "company": "Rated"})
store.set_ai_score(gone, "p", "v", 80, ""); store.set_ai_score(saved, "p", "v", 80, "")

assert store.purge_expired() == 3
assert companies() == {"Fresh", "Day59", "UndatedSeen", "Undated59", "Saved", "Hidden", "Rated"}, companies()
assert set(store.get_ai_scores([gone, saved], "p", "v")) == {saved}
assert store.purge_expired() == 0, "a second run finds nothing"
assert learn(store.list_feedback("other-profile"))["ratings"] == 1

# A search cleans up first and does not store old listings that a source still returns.
add("Day70", 70)
SR.GULF_COMPANY_BOARDS, SR.COMPANY_BOARDS = [], []
SR.PUBLIC_FEEDS = [("Feed", lambda: [make("Day70", 70), make("New", 1)], 60)]
SR.ai_rank.find_claude = lambda: ""  # never call a real AI from a test
summary = SR.run_search(store, SearchProfile("p", "P", target_roles=["Machine Learning Engineer"], skills=["PyTorch"]),
                        description_lookups=0)
assert "Day70" not in companies() and {"New", "Saved", "Rated"} <= companies()
assert summary["new_jobs"] == 1 and not summary["errors"], summary
assert any(s["source"] == "Old listings" and "Deleted 1 " in s["detail"] for s in summary["sources"]), summary["sources"]

# The file shrinks after a big cleanup.
for i in range(300):
    add(f"Bulk{i}", 100, description="x" * 20000)
with store.connect() as conn:
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
before = os.path.getsize(path)
assert store.purge_expired() == 300
assert os.path.getsize(path) < before / 4, (before, os.path.getsize(path))
print("cleanup tests passed")
