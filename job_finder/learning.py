"""Learn from the user's thumbs up / thumbs down so ranking improves with every rating.

Each rated job is broken into simple features (title words, company, location type, source, seniority,
CV skills found, and words from the user's own reason). A feature's weight is how much more often it
appeared in liked jobs than in disliked ones, smoothed so one rating cannot swing the ranking. New jobs
get a bonus or penalty from the features they share with rated jobs. Everything is local and free.
"""

import json
import re

STOPWORDS = {
    "a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to", "with", "we", "are", "is",
    "i", "ii", "iii", "iv", "us", "usa", "remote", "hybrid", "onsite", "full", "time", "fulltime",
    "contract", "team", "role", "job", "position", "new", "based", "level", "f", "m", "d", "x",
    "not", "too", "very", "no", "it", "this", "that", "be", "my", "me", "dont", "don", "t", "s",
    "want", "like", "liked", "good", "bad", "fit", "really", "just", "more", "less", "only",
}
SENIORITY = {
    "intern": "intern", "internship": "intern", "junior": "junior", "jr": "junior", "graduate": "junior",
    "entry": "junior", "mid": "mid", "senior": "senior", "sr": "senior", "staff": "staff",
    "principal": "principal", "lead": "lead", "head": "head", "director": "director", "vp": "director",
    "founding": "founding", "manager": "manager",
}
# How many score points a fully learned feature can move a job, by feature type.
SCALE = {"title": 6.0, "company": 8.0, "loc": 5.0, "src": 2.0, "skill": 3.0, "level": 7.0, "why": 9.0, "work": 4.0}
MAX_ADJUST = 25.0
PRIOR = 2.0  # pseudo-ratings: a feature needs a few consistent ratings before it carries full weight


def _words(text: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9+#]+", " ", (text or "").casefold()).split() if w not in STOPWORDS and len(w) > 1]


def _title_terms(title: str) -> set[str]:
    words = [w for w in _words(title) if w not in SENIORITY]
    return set(words) | {f"{a} {b}" for a, b in zip(words, words[1:])}


def job_snapshot(row: dict) -> dict:
    """The parts of a job that learning uses, kept with the rating so it survives the job going stale."""
    skills = row.get("matched_skills_json")
    if isinstance(skills, str):
        try:
            skills = json.loads(skills or "[]")
        except json.JSONDecodeError:
            skills = []
    return {
        "title": row.get("title", ""),
        "company": row.get("company", ""),
        "location": row.get("location", ""),
        "location_bucket": row.get("location_bucket", ""),
        "workplace_type": row.get("workplace_type", ""),
        "source": row.get("source", ""),
        "skills": skills or [],
        "description": (row.get("description") or "")[:3000],
    }


def features(snapshot: dict) -> set[str]:
    out = {f"title:{t}" for t in _title_terms(snapshot.get("title", ""))}
    for word in _words(snapshot.get("title", "")):
        if word in SENIORITY:
            out.add(f"level:{SENIORITY[word]}")
    if snapshot.get("company"):
        out.add(f"company:{snapshot['company'].casefold().strip()}")
    if snapshot.get("location_bucket"):
        out.add(f"loc:{snapshot['location_bucket']}")
    if snapshot.get("workplace_type"):
        out.add(f"work:{snapshot['workplace_type'].casefold()}")
    if snapshot.get("source"):
        out.add(f"src:{snapshot['source']}")
    out |= {f"skill:{s.casefold()}" for s in snapshot.get("skills") or []}
    return out


def reason_terms(reason: str) -> set[str]:
    words = _words(reason)
    return set(words) | {f"{a} {b}" for a, b in zip(words, words[1:])}


def learn(feedback: list[dict]) -> dict:
    """Turn ratings into feature weights in [-1, 1]. `feedback` rows need label (+1/-1), snapshot, reason."""
    counts: dict[str, list[int]] = {}
    for item in feedback:
        label = 1 if item.get("label", 0) > 0 else -1
        snapshot = item.get("snapshot") or {}
        feats = features(snapshot)
        # Words from the user's reason say directly what they liked or disliked; they are matched
        # against later jobs' title and description.
        feats |= {f"why:{t}" for t in reason_terms(item.get("reason", ""))}
        for feat in feats:
            pos_neg = counts.setdefault(feat, [0, 0])
            pos_neg[0 if label > 0 else 1] += 1
    weights = {}
    for feat, (pos, neg) in counts.items():
        if pos == neg:
            continue
        weights[feat] = (pos - neg) / (pos + neg + PRIOR)
    return {"weights": weights, "ratings": len(feedback)}


def adjust(row: dict, model: dict) -> tuple[float, list[str]]:
    """Score points to add for this job and short explanations of the biggest reasons."""
    weights = model.get("weights") or {}
    if not weights:
        return 0.0, []
    snapshot = job_snapshot(row)
    feats = features(snapshot)
    text = f"{snapshot['title']} {snapshot['description']}".casefold()
    text_terms = set(_words(text))
    words = _words(text)
    text_terms |= {f"{a} {b}" for a, b in zip(words, words[1:])}
    feats |= {f"why:{t}" for t in text_terms if f"why:{t}" in weights}
    contributions = []
    for feat in feats:
        weight = weights.get(feat)
        if weight:
            kind = feat.split(":", 1)[0]
            contributions.append((weight * SCALE.get(kind, 3.0), feat))
    total = max(-MAX_ADJUST, min(MAX_ADJUST, sum(points for points, _ in contributions)))
    contributions.sort(key=lambda item: abs(item[0]), reverse=True)
    reasons = []
    for points, feat in contributions[:3]:
        if abs(points) < 1:
            break
        kind, value = feat.split(":", 1)
        label = {"title": "title has", "company": "company", "loc": "location", "src": "source", "skill": "skill",
                 "level": "seniority", "why": "matches your note", "work": "work mode"}.get(kind, kind)
        reasons.append(f"{'+' if points > 0 else '−'}{abs(points):.0f} {label} '{value}'")
    return round(total, 1), reasons


def top_features(model: dict, n: int = 8) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    items = sorted((model.get("weights") or {}).items(), key=lambda kv: kv[1])
    liked = [(k, v) for k, v in reversed(items) if v > 0][:n]
    disliked = [(k, v) for k, v in items if v < 0][:n]
    return liked, disliked
