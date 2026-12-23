import sys, time
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
from job_finder import sources as S
vc = []
for name, fn, _ in S.PUBLIC_FEEDS:
    t = time.time()
    try:
        jobs = fn()
        print(f"OK   {name}: {len(jobs)} jobs ({time.time()-t:.1f}s)" + (f" e.g. {jobs[0].company} - {jobs[0].title} [{jobs[0].location}]" if jobs else ""))
        if name in S.DESCRIPTIONLESS_SOURCES:
            vc += [j for j in jobs if S.ats_supported(j.apply_url or j.url)][:2]
    except Exception as e:
        print(f"FAIL {name}: {type(e).__name__}: {e}")
print(f"\nDescription lookups ({len(vc)} VC jobs with Greenhouse/Lever/Ashby links):")
for j in vc[:8]:
    try:
        text = S.ats_description(j.apply_url or j.url)
        print(f"  {'OK  ' if text else 'EMPTY'} {j.source}: {j.title} -> {len(text)} chars")
    except Exception as e:
        print(f"  FAIL {j.source}: {j.title} -> {e}")
items, errs = S.startup_news(); print("\nnews", len(items), errs)
