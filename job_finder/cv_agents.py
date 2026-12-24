"""Tailor the CV to a job and have a second AI agent review it, using the AI model set up in ai_rank.

The tailor drafts, code checks every claim against the master CV (cv_builder.guard), and the reviewer reads
the draft with fresh eyes. Problems go back to the tailor, at most twice. Anything still unsupported after that is
replaced by the user's own wording, so a finished CV never contains an invented claim.

The rules both agents follow live in job_finder/cv_rules, shared with the tailor-cv Claude skill. Contact details
are never sent: they are added on this computer when the Word file is written.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import ai_rank, cv_builder

RULES_DIR = Path(__file__).resolve().parent / "cv_rules"
MIN_POSTING_CHARS = 400  # a title or a teaser is not enough to tailor from
MAX_POSTING_CHARS = 12000
MAX_FIX_ROUNDS = 2  # each round is one tailor call and one reviewer call


class CVAgentError(RuntimeError):
    pass


def _read_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise CVAgentError("the AI reply was not readable JSON")
    return data


def _ask(rules_file: str, payload: dict, config: dict, post, usage: list) -> dict:
    messages = [{"role": "system", "content": (RULES_DIR / rules_file).read_text(encoding="utf-8")},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    for attempt in (0, 1):
        try:
            reply = post({"model": ai_rank.active_model(config), "messages": messages,
                          "max_tokens": 12000, "response_format": {"type": "json_object"},
                          "usage": {"include": True}}, config.get("api_key", ""))
        except ai_rank.AIRankError as exc:
            raise CVAgentError(str(exc)) from exc
        usage.append(float((reply.get("usage") or {}).get("cost") or 0))
        try:
            return _read_json(reply["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise CVAgentError(f"unexpected AI reply: {str(reply)[:160]}") from exc
        except CVAgentError:
            if attempt:
                raise
    raise CVAgentError("no reply")


def _shape(draft: dict) -> dict:
    """Make a loosely formed AI draft safe to check: right types everywhere, wrong parts dropped."""
    def strings(value):
        return [str(v) for v in value if isinstance(v, (str, int, float))] if isinstance(value, list) else []

    bullets = {}
    for entry, items in (draft.get("bullets") if isinstance(draft.get("bullets"), dict) else {}).items():
        bullets[str(entry)] = [
            {"source": strings(b["source"]) if isinstance(b.get("source"), list) else [str(b.get("source") or "")],
             "text": str(b["text"])}
            for b in (items if isinstance(items, list) else []) if isinstance(b, dict) and b.get("text")]
    return {
        "base": str(draft.get("base") or ""), "headline": str(draft.get("headline") or ""),
        "summary": str(draft.get("summary") or ""), "bullets": bullets,
        "projects": list(dict.fromkeys(strings(draft.get("projects")))),
        "skills": [{"group": str(g.get("group") or "Skills"), "items": strings(g.get("items"))}
                   for g in (draft.get("skills") if isinstance(draft.get("skills"), list) else []) if isinstance(g, dict)],
        "keywords": strings(draft.get("keywords")),
    }


def _review(facts, draft, posting, config, post, usage) -> dict:
    review = _ask("reviewer.md", {"facts": facts, "draft": draft, "posting": posting}, config, post, usage)
    issues = [{k: str(i.get(k) or "") for k in ("where", "kind", "problem", "fix")}
              for i in review.get("issues") or [] if isinstance(i, dict)]
    return {"verdict": "pass" if review.get("verdict") == "pass" and not issues else "fix", "issues": issues}


def tailor_cv(job: dict, profile_id: str, config: dict | None = None, post=None,
              master_path: str | Path = cv_builder.MASTER_PATH, out_dir: str | Path = cv_builder.OUTPUT_DIR) -> dict:
    """Tailor, check, review and save one CV. Returns save_cv's result plus the cost in dollars."""
    config = config or ai_rank.load_config()
    post = post or ai_rank.sender(config)
    master = cv_builder.load_master(master_path)
    posting = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", job.get("description") or "")).strip()[:MAX_POSTING_CHARS]
    if len(posting) < MIN_POSTING_CHARS:
        raise CVAgentError("the listing has no full job text to tailor to")
    posting = f"{job.get('title', '')} at {job.get('company', '')}. {posting}"
    facts = {k: v for k, v in master.items() if k not in {"name", "contact", "bases"}}
    start = cv_builder.base_draft(master, profile_id)
    usage: list[float] = []

    task = {"facts": facts, "starting_draft": start, "posting": posting}
    draft = _shape(_ask("tailor.md", task, config, post, usage))
    problems = cv_builder.guard(draft, master)
    review = _review(facts, draft, posting, config, post, usage)
    for round_number in range(MAX_FIX_ROUNDS):
        doubts = problems or [i for i in review["issues"] if i["kind"] not in {"weak", "ats"}]
        if not doubts and (round_number or not review["issues"]):
            break  # wording gets one round of polish; only a doubt about the truth earns a second
        wanted = draft["keywords"]
        draft = _shape(_ask("tailor.md", {**task, "your_draft": draft, "problems": problems + review["issues"]},
                            config, post, usage))
        draft["keywords"] = list(dict.fromkeys(wanted + draft["keywords"]))  # never lose a gap found earlier
        draft, problems = cv_builder.repair(draft, master, cv_builder.guard(draft, master)), []
        review = _review(facts, draft, posting, config, post, usage)
    untrue = [i for i in review["issues"] if i["kind"] == "unsupported"]
    if untrue:  # the reviewer still doubts it: use the user's own words there
        places = {"headline", "summary"} | {f"bullets.{entry}[{n}]" for entry, items in draft["bullets"].items()
                                            for n in range(len(items))}
        draft = cv_builder.repair(draft, master, untrue)
        review["issues"] = [i for i in review["issues"] if i["kind"] != "unsupported" or i["where"] not in places]
        review["verdict"] = "fix" if review["issues"] else "pass"
    draft["base"] = start["base"]
    result = cv_builder.save_cv(draft, master, posting,
                                {"company": job.get("company", ""), "title": job.get("title", ""),
                                 "url": job.get("apply_url") or job.get("url") or ""}, review, out_dir)
    return {**result, "cost": round(sum(usage), 4)}


def setting_key(job_key: str, profile_id: str) -> str:
    return f"cv:{profile_id}:{job_key}"


def tailor_top(store, jobs: list[dict], profile_id: str, progress=None, config: dict | None = None, post=None,
               **paths) -> list[dict]:
    """Tailor a CV for the best new matches. Each job is done once; its result is kept in settings."""
    config = config or ai_rank.load_config()
    limit = int(config.get("tailor_top") or 0)
    if not limit or not ai_rank.is_ready(config) or not Path(paths.get("master_path", cv_builder.MASTER_PATH)).exists():
        return []
    # Counted before skipping finished jobs, so repeating a search does not work down the list and spend more.
    todo = [job for job in jobs[:limit]
            if (store.get_setting(setting_key(job["dedupe_key"], profile_id)) or {"error": "new"}).get("error")]
    if not todo:
        return []
    if progress:
        progress(f"Tailoring your CV for {len(todo)} job(s). This can take a few minutes.")

    def one(job):
        try:
            return tailor_cv(job, profile_id, config, post, **paths)
        except (CVAgentError, cv_builder.CVError, OSError) as exc:
            return {"error": str(exc)}
        except Exception as exc:  # a CV problem must never lose the search results
            return {"error": f"{type(exc).__name__}: {exc}"}

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(one, todo))
    for job, result in zip(todo, results):
        store.set_setting(setting_key(job["dedupe_key"], profile_id), result)
    return results
