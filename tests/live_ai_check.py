"""Live check: one real search with learning + AI re-rank. Prints scores, never the API key."""
import json, sys, time
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
from job_finder import ai_rank
from job_finder.profiles import load_profiles, profile_defaults
from job_finder.models import SearchProfile
from job_finder.search import run_search
from job_finder.storage import Store

cfg = ai_rank.load_config()
print("AI ready:", ai_rank.is_ready(cfg), "| provider:", cfg["provider"], "| model:", ai_rank.active_model(cfg))
store = Store()
for pid in load_profiles():
    d = profile_defaults(pid)
    saved = store.get_setting(f"profile:{pid}", d)
    p = SearchProfile(pid, saved["name"], saved.get("target_roles", []), saved.get("skills", []),
                      saved.get("industries", []), saved.get("excluded_terms", []), float(saved.get("min_score", 40)))
    t = time.time()
    s = run_search(store, p, company_batch_size=0)
    print(f"\n== {saved['name']}: {s['recommendation_count']} recommendations in {time.time()-t:.0f}s")
    for item in s["sources"]:
        if item["source"] in ("AI re-rank", "VC job descriptions") or item["status"] == "error":
            print(f"  [{item['status']}] {item['source']}: {item['detail']}")
    for e in s["errors"]:
        print("  ERROR:", e)
    for r in store.run_jobs(s["run_id"]):
        notes = [n for n in json.loads(r["match_notes_json"]) if n.startswith(("AI fit", "Learned"))]
        print(f"  {r['score']:5.1f}  {r['title']} @ {r['company']} [{r['location'][:40]}]  {' | '.join(notes)[:160]}")
