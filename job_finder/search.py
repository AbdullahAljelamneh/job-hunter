from datetime import datetime, timedelta, timezone

from .matching import MAX_POSTING_AGE_DAYS, MAX_UNSEEN_DAYS, _normalize, _terms_regex, is_expired, score_job, stale_reason  # noqa: F401
import hashlib
import re
import json
import sqlite3

from . import ai_rank
from .learning import adjust, learn
from .company_boards import COMPANY_BOARDS
from .models import CompanySeed, Job, SearchProfile
from .sources import ATS_FETCHERS, GULF_COMPANY_BOARDS, fetch_company_boards, BOARDS_DEADLINE, DESCRIPTIONLESS_SOURCES, PUBLIC_FEEDS, SourceError, ats_description, ats_supported
from .storage import Store


def _parse_time(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _feed_due(store: Store, source_name: str, interval_minutes: int) -> tuple[bool, str]:
    state = store.source_state(source_name)
    last = _parse_time(state.get("last_fetched", ""))
    if not last:
        return True, "First fetch"
    remaining = timedelta(minutes=interval_minutes) - (datetime.now(timezone.utc) - last)
    if remaining.total_seconds() <= 0:
        return True, "Refresh due"
    hours, seconds = divmod(int(remaining.total_seconds()), 3600)
    minutes = seconds // 60
    return False, f"Using cached results; refresh in {hours}h {minutes}m"


DESCRIPTION_LOOKUPS_KEY = "description_lookups"


def _fill_descriptions(store: Store, profile: SearchProfile, limit: int) -> tuple[int, int]:
    """Fetch full text for the best title matches among VC board jobs that arrived without a description.

    Only `limit` lookups run per search, and each job is looked up once (remembered in settings), so the
    extra traffic stays small. Returns (lookups tried, descriptions filled)."""
    tried = set(store.get_setting(DESCRIPTION_LOOKUPS_KEY, []) or [])
    pending = []
    for row in store.candidate_jobs(profile.profile_id):
        sources = set(json.loads(row.get("source_names_json") or "[]")) | {row.get("source", "")}
        if not sources & DESCRIPTIONLESS_SOURCES or len(row.get("description") or "") >= 400:
            continue
        if row["dedupe_key"] in tried or not ats_supported(row.get("apply_url") or row.get("url") or ""):
            continue
        result = score_job(row, profile)
        if result["excluded_hits"] or not result["matched_roles"] or result["location_blocked"] or result["seniority_blocked"] or stale_reason(row):
            continue
        pending.append((result["score"], row))
    pending.sort(key=lambda item: item[0], reverse=True)
    filled = 0
    for _, row in pending[: max(0, limit)]:
        tried.add(row["dedupe_key"])
        try:
            text = ats_description(row.get("apply_url") or row.get("url") or "")
        except SourceError:
            continue
        if len(text) > len(row.get("description") or ""):
            store.save_job(Job(
                source=row["source"], source_job_id=row.get("source_job_id") or "", company=row["company"],
                title=row["title"], url=row.get("url") or "", location=row.get("location") or "",
                description=text,
            ))
            filled += 1
    store.set_setting(DESCRIPTION_LOOKUPS_KEY, sorted(tried)[-5000:])
    return min(len(pending), max(0, limit)), filled


def _context_version(profile: SearchProfile, feedback: list[dict], model_name: str) -> str:
    """Changes whenever the profile, the ratings or the AI model change, so cached AI scores are redone."""
    # The "v2" marks the prompt that knows the CV's degree and years and the stricter location rules.
    basis = json.dumps(["v2", profile.degree, profile.years_experience,
                        profile.target_roles, profile.skills, profile.industries, model_name,
                        [(f["dedupe_key"], f["label"], f["reason"]) for f in feedback]], sort_keys=True)
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


def _ai_rerank(store: Store, profile: SearchProfile, scored: list[dict], feedback: list[dict],
               errors: list[str], rank=None) -> dict | None:
    config = ai_rank.load_config()
    if not ai_rank.is_ready(config) or not scored:
        return None
    rank = rank or ai_rank.rank
    top = scored[: max(1, int(config.get("top_n") or ai_rank.DEFAULT_TOP_N))]
    version = _context_version(profile, feedback, ai_rank.active_model(config))
    cached = store.get_ai_scores([item["key"] for item in top], profile.profile_id, version)
    missing = [item for item in top if item["key"] not in cached]
    cost_note = "all from cache, no cost"
    if missing:
        try:
            results, usage = rank(profile, [item["row"] for item in missing], feedback, config)
        except ai_rank.AIRankError as exc:
            errors.append(f"AI re-rank skipped: {exc}")
            return {"source": "AI re-rank", "status": "error", "detail": str(exc)}
        for index, (fit, why) in results.items():
            key = missing[index]["key"]
            store.set_ai_score(key, profile.profile_id, version, fit, why)
            cached[key] = (fit, why)
        cost = usage.get("cost")
        cost_note = f"{len(results)} scored by {ai_rank.active_model(config)}" + (f", cost ${float(cost):.4f}" if cost else "")
    for item in top:
        if item["key"] not in cached:
            continue
        fit, why = cached[item["key"]]
        item["score"] = round(0.4 * item["score"] + 0.6 * fit, 1)
        item["ai_fit"] = fit
        item["notes"].append(f"AI fit {fit:.0f}/100: {why}" if why else f"AI fit {fit:.0f}/100")
        result = item["result"]
        store.update_match(item["key"], item["score"], result["location_bucket"],
                           result["matched_roles"], result["matched_skills"], item["notes"])
    top.sort(key=lambda item: (item["score"], item["published"]), reverse=True)
    scored[: len(top)] = top
    return {"source": "AI re-rank", "status": "updated", "detail": f"Top {len(top)} re-ranked ({cost_note})"}


# A job the AI rated below this is not a real fit, whatever the rule score says. The prompt itself calls
# anything under 50 a generic match.
AI_MIN_FIT = 50.0


def _dedupe_key(item: dict) -> str:
    row = item["row"]
    company = re.sub(r"\b(?:inc|llc|ltd|gmbh|corp|corporation|co|industries|technologies|technology|labs|group|holdings|ai)\b",
                     " ", _normalize(row.get("company", "")))
    company = re.sub(r"\s+", " ", re.sub(r"\b(?:yc|[wsf]\d{2})\b", " ", company)).strip()
    return f"{company}|{_normalize(row.get('title', ''))}"


def _dedupe(scored: list[dict]) -> list[dict]:
    """Keep one entry per normalised company + title (the highest score); order is otherwise unchanged."""
    best: dict[str, dict] = {}
    for item in scored:
        key = _dedupe_key(item)
        if key not in best or item["score"] > best[key]["score"]:
            best[key] = item
    return [item for item in scored if best[_dedupe_key(item)] is item]


def _final_filter(scored: list[dict], profile: SearchProfile, ai_checked: bool = False) -> list[dict]:
    """After the AI blend: drop what fell below min_score or that the AI rated as a poor fit, then duplicates.
    When the AI step ran, a job it never looked at (outside its top N) is not shown either."""
    kept = [item for item in scored
            if item["score"] >= profile.min_score
            and item.get("ai_fit", None if ai_checked else 100.0) is not None
            and item.get("ai_fit", 100.0) >= AI_MIN_FIT]
    return _dedupe(kept)


def _fetch_feeds(feeds: list, workers: int = 12) -> list[tuple[str, list, str]]:
    """(name, jobs, error) for each feed, in the given order."""
    from concurrent.futures import ThreadPoolExecutor

    def one(feed):
        name, fetcher = feed
        try:
            return name, fetcher(), ""
        except SourceError as exc:
            return name, [], str(exc)
        except Exception as exc:  # one broken feed must not sink the whole search
            return name, [], f"{type(exc).__name__}: {exc}"

    if not feeds:
        return []
    with ThreadPoolExecutor(max_workers=min(workers, len(feeds))) as pool:
        return list(pool.map(one, feeds))


def _boards_progress(progress):
    if not progress:
        return None
    return lambda done, total: progress(f"Company boards: {done} of {total} checked")


def _save_jobs(store: Store, jobs: list[Job]) -> int:
    """Store fetched listings and return how many are new. Ones past the age limit are skipped, or every
    search would add back what the cleanup deletes."""
    now = datetime.now(timezone.utc)
    created = 0
    for job in jobs:
        if not is_expired({"source": job.source, "published_at": job.published_at, "last_seen": now.isoformat()}, now):
            created += int(store.save_job(job)[1])
    return created


def run_search(store: Store, profile: SearchProfile, company_batch_size: int = 20, max_results: int = 5,
               description_lookups: int = 20, progress=None) -> dict:
    run_id = store.create_run(profile.profile_id)
    store.import_companies([CompanySeed(n, plat, slug) for n, plat, slug in GULF_COMPANY_BOARDS + COMPANY_BOARDS])
    source_status = []
    errors = []
    fetched_jobs = 0
    companies_checked = 0

    try:
        deleted = store.purge_expired()
        if deleted:
            source_status.append({"source": "Old listings", "status": "updated",
                                  "detail": f"Deleted {deleted} listings older than {MAX_POSTING_AGE_DAYS} days"})
    except sqlite3.OperationalError as exc:  # e.g. database locked: search anyway, clean up next time
        errors.append(f"Old listings not deleted: {exc}")

    due_feeds = []
    for name, fetcher, interval_minutes in PUBLIC_FEEDS:
        if not getattr(fetcher, "enabled", lambda: True)():
            continue  # a paid source with no key saved
        due, message = _feed_due(store, name, interval_minutes)
        if due:
            due_feeds.append((name, fetcher))
        else:
            source_status.append({"source": name, "status": "cached", "detail": message})
    # Feeds were fetched one after another, which alone took minutes. Fetch them together; the database
    # writes stay on this thread.
    for name, jobs, error in _fetch_feeds(due_feeds):
        if error:
            store.set_source_state(name, error)
            errors.append(f"{name}: {error}")
            source_status.append({"source": name, "status": "error", "detail": error})
            continue
        fetched_jobs += _save_jobs(store, jobs)
        store.set_source_state(name)
        source_status.append({"source": name, "status": "updated", "detail": f"Fetched {len(jobs)} listings"})

    due_companies = store.due_companies(max(0, company_batch_size))
    seeds = [(row, CompanySeed(row["name"], row["platform"], row["slug"], row["website"])) for row in due_companies]
    seeds = [(row, company) for row, company in seeds if company.platform in ATS_FETCHERS]
    for (row, company), (_, jobs, error) in zip(seeds, fetch_company_boards([c for _, c in seeds], progress=_boards_progress(progress))):
        label = f"{company.name} ({company.platform})"
        if jobs is not None:
            fetched_jobs += _save_jobs(store, jobs)
            source_status.append({"source": label, "status": "updated", "detail": f"Fetched {len(jobs)} listings"})
        else:
            errors.append(f"{company.name}: {error}")
            source_status.append({"source": label, "status": "error", "detail": error})
            if error == BOARDS_DEADLINE:
                continue  # not reached this time, so leave it due
        store.mark_company_checked(row["id"])
        companies_checked += 1

    tried, filled = _fill_descriptions(store, profile, description_lookups)
    if tried:
        source_status.append({"source": "VC job descriptions", "status": "updated",
                              "detail": f"Filled {filled} of {tried} top title matches from the employer's job page"})

    # 1) Rule score from the profile, 2) plus what was learned from the user's ratings,
    # 3) optionally blended with an AI fit score for the shortlist.
    feedback = store.list_feedback(profile.profile_id)
    model = learn(feedback)
    candidates = store.candidate_jobs(profile.profile_id)
    now = datetime.now(timezone.utc)
    role_re = _terms_regex(profile.target_roles) if profile.target_roles else None
    scored = []
    updates = []
    for row in candidates:
        # Tens of thousands of stored postings: skip the full scoring for ones that are too old or never
        # name a target role. Neither can be recommended, and scoring them was most of a search's time.
        stale = stale_reason(row, now)
        if stale:
            updates.append((row["dedupe_key"], row.get("score") or 0.0, row.get("location_bucket") or "",
                            [], [], ["Not recommended: " + stale]))
            continue
        if (role_re and not role_re.search(_normalize(f"{row.get('title', '')} {row.get('description', '')} {row.get('company', '')}"))):
            continue
        result = score_job(row, profile)
        learned, why = adjust({**row, "location_bucket": result["location_bucket"],
                               "matched_skills_json": result["matched_skills"]}, model)
        score = round(max(0.0, min(100.0, result["score"] + learned)), 1)
        notes = list(result["notes"])
        if learned:
            notes.append(f"Learned from your ratings: {learned:+.0f} ({'; '.join(why)})")
        updates.append((row["dedupe_key"], score, result["location_bucket"],
                        result["matched_roles"], result["matched_skills"], notes))
        if (not result["excluded_hits"] and score >= profile.min_score
                and not result["location_blocked"] and not result["seniority_blocked"]):
            scored.append({"score": score, "published": row.get("published_at", ""), "key": row["dedupe_key"],
                           "row": row, "result": result, "notes": notes})
    store.update_matches(updates)
    scored.sort(key=lambda item: (item["score"], item["published"]), reverse=True)
    scored = _dedupe(scored)  # before the AI step so duplicates do not cost AI calls

    ai_status = _ai_rerank(store, profile, scored, feedback, errors)
    if ai_status:
        source_status.append(ai_status)
    scored = _final_filter(scored, profile, ai_checked=bool(ai_status and ai_status.get("status") == "updated"))
    selected = [item["key"] for item in scored[: max(0, min(5, max_results))]]
    store.finish_run(run_id, profile.profile_id, companies_checked, fetched_jobs, selected, source_status, errors)
    return {
        "run_id": run_id,
        "sources": source_status,
        "errors": errors,
        "companies_checked": companies_checked,
        "new_jobs": fetched_jobs,
        "recommendation_count": len(selected),
    }
