"""Public job feeds and employer career-board adapters."""

import html
import http.cookiejar
import json
import os
import re
import urllib.error
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .models import CompanySeed, Job


USER_AGENT = "JobFinderLocal/0.1 (personal job search; contact: local user)"


class SourceError(RuntimeError):
    pass


def _fetch_text(
    url: str,
    body: dict | None = None,
    headers: dict | None = None,
    opener: urllib.request.OpenerDirector | None = None,
    accept: str = "application/json",
) -> str:
    """GET (or POST a JSON body to) a public URL and return the decoded response text."""
    request_headers = {"Accept": accept, "User-Agent": USER_AGENT}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request_headers.update(headers or {})
    request = urllib.request.Request(
        url, data=data, headers=request_headers, method="POST" if body is not None else "GET"
    )
    host = urllib.parse.urlparse(url).netloc
    try:
        open_url = opener.open if opener else urllib.request.urlopen
        with open_url(request, timeout=15) as response:
            return response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise SourceError(f"HTTP {exc.code} from {host}") from exc
    except urllib.error.URLError as exc:
        raise SourceError(f"Could not reach {host}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise SourceError(f"Timed out waiting for {host}") from exc


def _get_json(url: str, body: dict | None = None, headers: dict | None = None,
              opener: urllib.request.OpenerDirector | None = None) -> object:
    text = _fetch_text(url, body=body, headers=headers, opener=opener)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SourceError(f"Received invalid JSON from {urllib.parse.urlparse(url).netloc}") from exc


def _plain_text(value: object) -> str:
    text = str(value or "")
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return " ".join(text.split())


def _source_id(value: object) -> str:
    return str(value or "")


def _iso_from_epoch(value: object) -> str:
    """Epoch seconds or milliseconds (or an ISO string) as an ISO 8601 UTC string."""
    if isinstance(value, (int, float)) and value > 0:
        seconds = value / 1000 if value >= 1_000_000_000_000 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="seconds")
    return str(value or "")


def remoteok_jobs() -> list[Job]:
    payload = _get_json("https://remoteok.com/api")
    if not isinstance(payload, list):
        raise SourceError("Remote OK returned an unexpected response.")
    jobs = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("position"):
            continue
        tags = item.get("tags") or []
        description = _plain_text(item.get("description"))
        if tags:
            description = f"{description} Skills/tags: {', '.join(map(str, tags))}"
        jobs.append(
            Job(
                source="Remote OK",
                source_job_id=_source_id(item.get("id")),
                company=str(item.get("company") or "Unknown company"),
                title=str(item.get("position") or ""),
                url=str(item.get("url") or ""),
                location=str(item.get("location") or "Remote"),
                description=description,
                published_at=str(item.get("date") or ""),
                workplace_type="remote",
                job_type=str(item.get("commitment") or ""),
                apply_url=str(item.get("apply_url") or item.get("url") or ""),
                salary=str(item.get("salary") or ""),
            )
        )
    return jobs


def arbeitnow_jobs() -> list[Job]:
    """Arbeitnow: public API of mostly German/European jobs, including on-site roles (useful for relocating)."""
    payload = _get_json("https://www.arbeitnow.com/api/job-board-api")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise SourceError("Arbeitnow returned an unexpected response.")
    jobs = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        place = str(item.get("location") or "").strip()
        remote = bool(item.get("remote"))
        jobs.append(Job(
            source="Arbeitnow",
            source_job_id=_source_id(item.get("slug")),
            company=str(item.get("company_name") or "Unknown company"),
            title=str(item.get("title") or ""),
            url=str(item.get("url") or ""),
            location=(f"{place}, Germany" if place and "germany" not in place.casefold() else place) or "Germany",
            description=_plain_text(item.get("description")),
            published_at=_iso_from_epoch(item.get("created_at")),
            workplace_type="remote" if remote else "onsite",
            job_type=", ".join(map(str, item.get("job_types") or [])),
            apply_url=str(item.get("url") or ""),
        ))
    return jobs


def workingnomads_jobs() -> list[Job]:
    payload = _get_json("https://www.workingnomads.com/api/exposed_jobs/")
    if not isinstance(payload, list):
        raise SourceError("Working Nomads returned an unexpected response.")
    jobs = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        jobs.append(Job(
            source="Working Nomads",
            source_job_id=url.rstrip("/").rsplit("/", 1)[-1],
            company=str(item.get("company_name") or "Unknown company"),
            title=str(item.get("title") or ""),
            url=url,
            location=str(item.get("location") or "Remote"),
            description=_plain_text(item.get("description")),
            published_at=str(item.get("pub_date") or ""),
            workplace_type="remote",
            apply_url=url,
        ))
    return jobs


# Gulf/MENA employers whose boards are public (Bayt, GulfTalent and Naukrigulf block automated access, so skipped).
GULF_COMPANY_BOARDS = [
    ("Careem", "greenhouse", "careem"), ("Tamara", "greenhouse", "tamara"),
    ("Ziina", "ashby", "ziina"), ("Lean Technologies", "ashby", "leantech"),
    # Gulf, Jordan and Egypt companies with AI teams, each slug checked against the live board in Dec 2026.
    ("Foodics", "workable", "foodics"), ("Lucidya", "workable", "lucidya"),
    ("ProgressSoft", "workable", "progressoft"), ("Salla", "workable", "salla"),
    ("Arabic.AI", "workable", "arabicai"), ("Property Finder", "teamtailor", "propertyfinder"),
    ("Rasan (Tameeni)", "teamtailor", "rasan"), ("Thndr", "ashby", "thndr"),
    ("Unifonic", "recruitee", "unifonic"),
]


def remotive_jobs() -> list[Job]:
    query = urllib.parse.urlencode({"limit": 100})
    payload = _get_json(f"https://remotive.com/api/remote-jobs?{query}")
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise SourceError("Remotive returned an unexpected response.")
    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        jobs.append(
            Job(
                source="Remotive",
                source_job_id=_source_id(item.get("id")),
                company=str(item.get("company_name") or "Unknown company"),
                title=str(item.get("title") or ""),
                url=str(item.get("url") or ""),
                location=str(item.get("candidate_required_location") or "Remote"),
                description=_plain_text(item.get("description")),
                published_at=str(item.get("publication_date") or ""),
                workplace_type="remote",
                job_type=str(item.get("job_type") or ""),
                apply_url=str(item.get("url") or ""),
                salary=str(item.get("salary") or ""),
            )
        )
    return jobs


def jobicy_jobs() -> list[Job]:
    query = urllib.parse.urlencode({"count": 100})
    payload = _get_json(f"https://jobicy.com/api/jobs?{query}")
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise SourceError("Jobicy returned an unexpected response.")
    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        geo = str(item.get("jobGeo") or "Remote")
        jobs.append(
            Job(
                source="Jobicy",
                source_job_id=_source_id(item.get("id")),
                company=str(item.get("companyName") or "Unknown company"),
                title=str(item.get("jobTitle") or ""),
                url=str(item.get("url") or ""),
                location=geo,
                description=_plain_text(item.get("jobDescription") or item.get("jobExcerpt")),
                published_at=str(item.get("pubDate") or ""),
                workplace_type="remote",
                job_type=", ".join(map(str, item.get("jobType") or [])),
                apply_url=str(item.get("url") or ""),
                salary=str(item.get("annualSalaryMin") or ""),
            )
        )
    return jobs


def himalayas_jobs(pages: int = 5) -> list[Job]:
    # Terms: apply through applicationLink and credit Himalayas (the source name is shown on each card).
    jobs = []
    cursor = ""
    for _ in range(pages):
        params = {"limit": 20}
        if cursor:
            params["cursor"] = cursor
        payload = _get_json(f"https://himalayas.app/jobs/api?{urllib.parse.urlencode(params)}")
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise SourceError("Himalayas returned an unexpected response.")
        for item in payload["jobs"]:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            restrictions = [str(place) for place in item.get("locationRestrictions") or []]
            salary = ""
            if item.get("minSalary") or item.get("maxSalary"):
                salary = f"{item.get('minSalary') or ''}-{item.get('maxSalary') or ''} {item.get('currency') or ''} per {item.get('salaryPeriod') or 'year'}".strip()
            jobs.append(
                Job(
                    source="Himalayas",
                    source_job_id=_source_id(item.get("guid")),
                    company=str(item.get("companyName") or "Unknown company"),
                    title=str(item.get("title") or ""),
                    url=str(item.get("guid") or item.get("applicationLink") or ""),
                    location=", ".join(restrictions) if restrictions else "Remote, worldwide",
                    description=_plain_text(item.get("description") or item.get("excerpt")),
                    published_at=_iso_from_epoch(item.get("pubDate")),
                    workplace_type="remote",
                    job_type=str(item.get("employmentType") or ""),
                    apply_url=str(item.get("applicationLink") or item.get("guid") or ""),
                    salary=salary,
                )
            )
        cursor = str(payload.get("nextCursor") or "")
        if not cursor:
            break
    return jobs


HN_ITEM_URL = "https://news.ycombinator.com/item?id={}"
YC_BATCH = re.compile(r"\((?:YC\s+)?[SWFX]\d{2}\)", re.IGNORECASE)
YC_HIRING = re.compile(r"^(?P<company>.+?)\s*(?:\([^)]*\))?\s+(?:is\s+)?hiring(?:\s+an?)?\s+(?P<role>.+)$", re.IGNORECASE)


def yc_hn_jobs(limit: int = 60) -> list[Job]:
    """Roles posted on news.ycombinator.com/jobs, a board only YC-backed startups can post to."""
    ids = _get_json("https://hacker-news.firebaseio.com/v0/jobstories.json")
    if not isinstance(ids, list):
        raise SourceError("Hacker News returned an unexpected job list.")
    jobs = []
    for story_id in ids[:limit]:
        item = _get_json(f"https://hacker-news.firebaseio.com/v0/item/{int(story_id)}.json")
        if not isinstance(item, dict) or item.get("dead") or item.get("deleted") or not item.get("title"):
            continue
        headline = html.unescape(str(item["title"]))
        match = YC_HIRING.match(headline)
        company = match.group("company").strip() if match else headline.split(" ")[0]
        company = YC_BATCH.sub("", company).strip(" -–|")
        title = match.group("role").strip() if match else headline
        discussion = HN_ITEM_URL.format(item.get("id"))
        jobs.append(
            Job(
                source="YC startups (HN Jobs)",
                source_job_id=_source_id(item.get("id")),
                company=company or "YC startup",
                title=title,
                url=str(item.get("url") or discussion),
                location="",
                description=_plain_text(f"{headline} {item.get('text') or ''}"),
                published_at=_iso_from_epoch(item.get("time")),
                apply_url=str(item.get("url") or discussion),
            )
        )
    return jobs


ROLE_HINT = re.compile(
    r"engineer|developer|scientist|research|machine learning|\bml\b|\bai\b|designer|manager|analyst|lead|architect|founding|intern",
    re.IGNORECASE,
)
URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')]+")


def _parse_hn_hiring_comment(comment: dict) -> Job | None:
    raw = str(comment.get("text") or "")
    if not raw or comment.get("author") in (None, "") or comment.get("deleted"):
        return None
    first_line = _plain_text(re.split(r"(?i)<p>|\n", raw, maxsplit=1)[0])
    parts = [part.strip() for part in first_line.split("|") if part.strip()]
    if len(parts) < 2:
        return None  # free-form comments rarely parse into a usable title
    company = parts[0]
    role = next((part for part in parts[1:] if ROLE_HINT.search(part)), parts[1])
    location = ", ".join(part for part in parts[1:] if part != role and not URL_IN_TEXT.search(part))
    links = URL_IN_TEXT.findall(html.unescape(raw))
    discussion = HN_ITEM_URL.format(comment.get("id"))
    workplace = "remote" if re.search(r"\bremote\b", first_line, re.IGNORECASE) else ""
    return Job(
        source="HN Who's Hiring",
        source_job_id=_source_id(comment.get("id")),
        company=company[:120],
        title=role[:200],
        url=discussion,
        location=location[:200],
        description=_plain_text(raw),
        published_at=str(comment.get("created_at") or ""),
        workplace_type=workplace,
        apply_url=links[0] if links else discussion,
    )


def hn_whos_hiring_jobs() -> list[Job]:
    """Top-level comments of the latest monthly "Ask HN: Who is hiring?" thread (via the Algolia HN API)."""
    query = urllib.parse.urlencode({"tags": "story,author_whoishiring", "hitsPerPage": 10})
    search = _get_json(f"https://hn.algolia.com/api/v1/search_by_date?{query}")
    hits = search.get("hits") if isinstance(search, dict) else None
    if not isinstance(hits, list):
        raise SourceError("Hacker News search returned an unexpected response.")
    thread = next((hit for hit in hits if "who is hiring" in str(hit.get("title", "")).casefold()), None)
    if not thread:
        raise SourceError("Could not find this month's Who is hiring thread.")
    tree = _get_json(f"https://hn.algolia.com/api/v1/items/{int(thread['objectID'])}")
    if not isinstance(tree, dict) or not isinstance(tree.get("children"), list):
        raise SourceError("Hacker News returned an unexpected thread.")
    return [job for comment in tree["children"] if isinstance(comment, dict) and (job := _parse_hn_hiring_comment(comment))]


# VC portfolio job boards built on Consider. Each fund serves the board from its own host; the board
# page carries a CSRF token and the board id, then the page's own JSON search endpoint lists the jobs.
# Listings link straight to the employer's ATS but carry no description, so matching relies on titles.
CONSIDER_BOARDS: list[tuple[str, str, str]] = [
    # (label, board host, fallback board id if the page stops carrying it)
    # a16z left Consider in Dec 2026; its new board has its own fetcher (a16z_jobs) below.
    ("Sequoia portfolio", "jobs.sequoiacap.com", "sequoia-capital"),
    ("Lightspeed portfolio", "jobs.lsvp.com", "lightspeed"),
    ("Kleiner Perkins portfolio", "jobs.kleinerperkins.com", "kleiner-perkins"),
    ("Bessemer portfolio", "jobs.bvp.com", ""),
]
CONSIDER_STATE = re.compile(r"window\.serverInitialData\s*=\s*(\{.*?\})\s*;?\s*(?:</script>|$)", re.MULTILINE)


def _consider_location(item: dict) -> str:
    places = [str(place) for place in item.get("locations") or [] if isinstance(place, str)]
    if not places:
        places = [
            str(place.get("label") or place.get("value") or "")
            for place in item.get("normalizedLocations") or [] if isinstance(place, dict)
        ]
    places = [place for place in places if place]
    if item.get("remote") and not any("remote" in place.casefold() for place in places):
        places.append("Remote")
    return ", ".join(places)


def _consider_salary(item: dict) -> str:
    salary = item.get("salary")
    if not isinstance(salary, dict) or not (salary.get("minValue") or salary.get("maxValue")):
        return ""
    currency = (salary.get("currency") or {}).get("value", "") if isinstance(salary.get("currency"), dict) else ""
    period = (salary.get("period") or {}).get("value", "") if isinstance(salary.get("period"), dict) else ""
    return f"{salary.get('minValue') or ''}-{salary.get('maxValue') or ''} {currency} per {period or 'year'}".strip()


def consider_board_jobs(label: str, host: str, fallback_board_id: str = "",
                        posted_since: str = "P14D", page_size: int = 100, max_pages: int = 3) -> list[Job]:
    origin = f"https://{host}"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    page = _fetch_text(f"{origin}/jobs", opener=opener, accept="text/html,*/*")
    match = CONSIDER_STATE.search(page)
    try:
        state = json.loads(match.group(1)) if match else {}
    except json.JSONDecodeError:
        state = {}
    board = state.get("board") if isinstance(state.get("board"), dict) else {}
    board_id = str(board.get("id") or fallback_board_id).strip()
    if not board_id:
        raise SourceError(f"{label}: could not read the board id from {host}.")
    headers = {"Referer": f"{origin}/jobs"}
    token = state.get("csrfToken")
    if isinstance(token, str) and len(token) >= 8:
        headers["X-CSRF-Token"] = token
    is_parent = board.get("isParent") if isinstance(board.get("isParent"), bool) else True

    jobs = []
    sequence = None
    for _ in range(max_pages):
        meta = {"size": page_size, **({"sequence": sequence} if sequence else {})}
        body = {
            "meta": meta,
            "board": {"id": board_id, "isParent": is_parent},
            "query": {"promoteFeatured": True, "postedSince": posted_since},
        }
        payload = _get_json(f"{origin}/api-boards/search-jobs", body=body, headers=headers, opener=opener)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise SourceError(f"{label} returned an unexpected response.")
        for item in payload["jobs"]:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            url = str(item.get("url") or item.get("applyUrl") or "")
            if not url.startswith("http"):
                continue
            remote = item.get("remote") is True
            hybrid = item.get("hybrid") is True
            jobs.append(
                Job(
                    source=label,
                    source_job_id=_source_id(item.get("jobId") or url),
                    company=str(item.get("companyName") or "Unknown company"),
                    title=str(item.get("title") or ""),
                    url=url,
                    location=_consider_location(item),
                    description="",
                    published_at=_iso_from_epoch(item.get("timeStamp")),
                    workplace_type="remote" if remote and not hybrid else ("hybrid" if hybrid and not remote else ""),
                    apply_url=str(item.get("applyUrl") or url),
                    salary=_consider_salary(item),
                )
            )
        sequence = (payload.get("meta") or {}).get("sequence")
        if len(payload["jobs"]) < page_size or not sequence:
            break
    return jobs


def _consider_fetcher(label: str, host: str, fallback_board_id: str) -> Callable[[], list[Job]]:
    return lambda: consider_board_jobs(label, host, fallback_board_id)


# VC portfolio job boards built on Getro (Accel, General Catalyst). The board pages call Getro's public
# search API with the board's collection id; that endpoint answers JSON when asked for application/json.
# It returns at most 20 jobs per page, so each board is searched with a few targeted queries.
GETRO_API = "https://api.getro.com/api/v2/collections/{}/search/jobs"
GETRO_BOARDS: list[tuple[str, str, str]] = [
    # (label, collection id, board host)
    ("Accel portfolio", "8672", "jobs.accel.com"),
    ("General Catalyst portfolio", "222", "jobs.generalcatalyst.com"),
]
GETRO_QUERIES = ("machine learning", "artificial intelligence", "computer vision", "medical imaging", "deep learning")
GETRO_WORK_MODE = {"remote": "remote", "hybrid": "hybrid", "on_site": "onsite"}


def _getro_salary(item: dict) -> str:
    low, high = item.get("compensation_amount_min_cents"), item.get("compensation_amount_max_cents")
    if not item.get("compensation_public") or not (low or high):
        return ""
    def amount(cents: object) -> str:
        return f"{int(cents) // 100}" if isinstance(cents, (int, float)) and cents else ""
    currency = str(item.get("compensation_currency") or "")
    period = str(item.get("compensation_period") or "year")
    return f"{amount(low)}-{amount(high)} {currency} per {period}".strip()


def getro_board_jobs(label: str, collection_id: str, host: str,
                     queries: tuple[str, ...] = GETRO_QUERIES, pages_per_query: int = 3) -> list[Job]:
    url = GETRO_API.format(collection_id)
    headers = {"Origin": f"https://{host}", "Referer": f"https://{host}/jobs"}
    seen: set[str] = set()
    jobs = []
    for query in queries:
        for page in range(pages_per_query):
            payload = _get_json(url, body={"hitsPerPage": 20, "page": page, "query": query, "filters": ""},
                                headers=headers)
            results = payload.get("results") if isinstance(payload, dict) else None
            if not isinstance(results, dict) or not isinstance(results.get("jobs"), list):
                raise SourceError(f"{label} returned an unexpected response.")
            for item in results["jobs"]:
                if not isinstance(item, dict) or not item.get("title"):
                    continue
                job_url = str(item.get("url") or "")
                if not job_url.startswith("http"):
                    continue
                job_id = _source_id(item.get("id") or job_url)
                if job_id in seen:
                    continue
                seen.add(job_id)
                organization = item.get("organization") if isinstance(item.get("organization"), dict) else {}
                places = [str(place) for place in item.get("locations") or [] if isinstance(place, str)]
                work_mode = GETRO_WORK_MODE.get(str(item.get("work_mode") or ""), "")
                if work_mode == "remote" and not any("remote" in place.casefold() for place in places):
                    places.append("Remote")
                jobs.append(
                    Job(
                        source=label,
                        source_job_id=job_id,
                        company=str(organization.get("name") or "Unknown company"),
                        title=str(item.get("title") or ""),
                        url=job_url,
                        location=", ".join(places),
                        description=", ".join(str(skill) for skill in item.get("skills") or [] if isinstance(skill, str)),
                        published_at=_iso_from_epoch(item.get("created_at")),
                        workplace_type=work_mode,
                        apply_url=job_url,
                        salary=_getro_salary(item),
                    )
                )
            if len(results["jobs"]) < 20:
                break
    return jobs


def _getro_fetcher(label: str, collection_id: str, host: str) -> Callable[[], list[Job]]:
    return lambda: getro_board_jobs(label, collection_id, host)


# a16z's own job board (Dec 2026 rebuild). It has no JSON feed, but its server-rendered results page accepts
# ?titlePrefix=<words> and returns about 25 matching jobs as <article> cards, so a few searches cover the roles.
A16Z_ORIGIN = "https://jobs.a16z.com"
A16Z_QUERIES = ("machine learning", "ai engineer", "applied ai", "computer vision", "deep learning",
                "medical imaging", "research scientist", "research engineer")
A16Z_ARTICLE = re.compile(r"<article\b.*?</article>", re.DOTALL)
A16Z_COMPANY = re.compile(r'<a href="/(?:jobs|company)/[\w-]+">([^<]+)</a>')
A16Z_TITLE = re.compile(r'<h2><a href="(/jobs/[\w-]+/[^"]+)">([^<]+)</a></h2>(.*?)(?:<time|</div>)', re.DOTALL)
A16Z_POSTED = re.compile(r'<time dateTime="([^"]+)"')
A16Z_APPLY = re.compile(r'<a href="(https?://[^"]+)" target="_blank"')


def _a16z_cards(page: str) -> list[Job]:
    jobs = []
    for card in A16Z_ARTICLE.findall(page):
        has_salary = "dollar-sign" in card
        card = re.sub(r"<svg\b.*?</svg>", "", card, flags=re.DOTALL)
        card = re.sub(r'\s(?:class|style|rel|tabindex|data-[\w-]+|aria-[\w-]+)="[^"]*"', "", card)
        title = A16Z_TITLE.search(card)
        if not title:
            continue
        # The line under the title holds an optional salary, then the location, then the posting time.
        texts = [html.unescape(t).strip() for t in re.findall(r">([^<>]+)<", title.group(3))]
        texts = [t for t in texts if t and t != "·"]
        salary = texts.pop(0) if has_salary and texts else ""
        place = texts[0] if texts else ""
        company = A16Z_COMPANY.search(card)
        posted = A16Z_POSTED.search(card)
        apply = A16Z_APPLY.search(card)
        board_url = A16Z_ORIGIN + title.group(1)
        jobs.append(Job(
            source="a16z portfolio",
            source_job_id=_source_id(title.group(1).rsplit("/", 1)[-1].split("--")[0]),
            company=html.unescape(company.group(1)).strip() if company else "Unknown company",
            title=html.unescape(title.group(2)).strip(),
            url=board_url,
            location=place,
            published_at=posted.group(1) if posted else "",
            workplace_type="remote" if "remote" in place.casefold() else "",
            apply_url=html.unescape(apply.group(1)) if apply else board_url,
            salary=salary,
        ))
    return jobs


def a16z_jobs(queries: tuple[str, ...] = A16Z_QUERIES) -> list[Job]:
    seen: set[str] = set()
    jobs = []
    for query in queries:
        page = _fetch_text(f"{A16Z_ORIGIN}/jobs?titlePrefix={urllib.parse.quote(query)}", accept="text/html,*/*")
        for job in _a16z_cards(page):
            if job.source_job_id not in seen:
                seen.add(job.source_job_id)
                jobs.append(job)
    if not jobs and "<article" not in page:
        raise SourceError("a16z board layout changed; no job cards found.")
    return jobs


# YC Work at a Startup: the public jobs page searches through /jobs/search?q=..., which answers JSON
# (about 30 jobs per query) without a login. Applying still happens on the site with a YC account.
WAAS_ORIGIN = "https://www.workatastartup.com"
WAAS_QUERIES = ("machine learning engineer", "ai engineer", "computer vision", "medical imaging",
                "deep learning", "research engineer")


def waas_jobs(queries: tuple[str, ...] = WAAS_QUERIES) -> list[Job]:
    seen: set[str] = set()
    jobs = []
    for query in queries:
        payload = _get_json(f"{WAAS_ORIGIN}/jobs/search?q={urllib.parse.quote(query)}",
                            headers={"Referer": f"{WAAS_ORIGIN}/jobs"})
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise SourceError("Work at a Startup returned an unexpected response.")
        for item in payload["jobs"]:
            if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
                continue
            job_id = _source_id(item["id"])
            if job_id in seen:
                continue
            seen.add(job_id)
            place = str(item.get("location") or "")
            batch = f" (YC {item['companyBatch']})" if item.get("companyBatch") else ""
            jobs.append(Job(
                source="YC Work at a Startup",
                source_job_id=job_id,
                company=str(item.get("companyName") or "Unknown company"),
                title=str(item["title"]),
                url=f"{WAAS_ORIGIN}/jobs/{job_id}",
                location=place,
                description=f"{item.get('roleType') or ''}. {item.get('companyOneLiner') or ''}{batch}".strip(". "),
                workplace_type="remote" if "remote" in place.casefold() else "",
                job_type=str(item.get("jobType") or ""),
                apply_url=f"{WAAS_ORIGIN}/jobs/{job_id}",
                salary=str(item.get("salary") or ""),
            ))
    return jobs


# X (Twitter) hiring posts. Off until a bearer token is saved in data/x.json ({"bearer_token": "..."}) or the
# X_BEARER_TOKEN variable: X has no free search, and each post read is billed to that account.
X_CONFIG_PATH = Path("data/x.json")
X_SEARCH_QUERY = (
    '(hiring OR "we\'re hiring" OR "we are hiring" OR "join our team") '
    '("AI engineer" OR "ML engineer" OR "machine learning engineer" OR "LLM engineer" OR "computer vision engineer") '
    '(remote OR MENA OR Jordan OR Amman OR Dubai OR Riyadh OR Doha OR GCC) -is:retweet -is:reply lang:en'
)


def _x_token() -> str:
    token = os.getenv("X_BEARER_TOKEN", "").strip()
    if token:
        return token
    try:
        saved = json.loads(X_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(saved.get("bearer_token") or "").strip() if isinstance(saved, dict) else ""


def x_jobs(max_results: int = 100) -> list[Job]:
    """Recent X posts that look like AI/ML hiring for remote or MENA roles. Leads, not postings: the
    post text is the description, and the poster is shown as the company."""
    token = _x_token()
    if not token:
        return []
    query = urllib.parse.urlencode({
        "query": X_SEARCH_QUERY, "max_results": max(10, min(100, max_results)),
        "tweet.fields": "created_at,author_id", "expansions": "author_id", "user.fields": "name,username",
    })
    payload = _get_json(f"https://api.x.com/2/tweets/search/recent?{query}",
                        headers={"Authorization": f"Bearer {token}"})
    if not isinstance(payload, dict):
        raise SourceError("X returned an unexpected response.")
    users = {u.get("id"): u for u in (payload.get("includes") or {}).get("users", []) if isinstance(u, dict)}
    jobs = []
    for post in payload.get("data") or []:
        if not isinstance(post, dict) or not post.get("id"):
            continue
        user = users.get(post.get("author_id"), {})
        handle = str(user.get("username") or "i")
        text = re.sub(r"\s+", " ", str(post.get("text") or "")).strip()
        url = f"https://x.com/{handle}/status/{post['id']}"
        jobs.append(Job(
            source="X hiring posts", source_job_id=str(post["id"]),
            company=str(user.get("name") or handle), title=text[:120], url=url,
            description=text, published_at=str(post.get("created_at") or ""), apply_url=url,
        ))
    return jobs


x_jobs.enabled = lambda: bool(_x_token())


PUBLIC_FEEDS: list[tuple[str, Callable[[], list[Job]], int]] = [
    # Conservative polling intervals also respect each board's published guidance.
    ("Remote OK", remoteok_jobs, 60),
    ("Jobicy", jobicy_jobs, 60),
    ("Remotive", remotive_jobs, 360),
    ("Arbeitnow", arbeitnow_jobs, 360),
    ("Working Nomads", workingnomads_jobs, 360),
    ("Himalayas", himalayas_jobs, 120),
    ("YC startups (HN Jobs)", yc_hn_jobs, 360),
    ("HN Who's Hiring", hn_whos_hiring_jobs, 720),
    ("YC Work at a Startup", waas_jobs, 360),
    ("a16z portfolio", a16z_jobs, 720),
    ("X hiring posts", x_jobs, 720),
    *[(label, _consider_fetcher(label, host, board_id), 720) for label, host, board_id in CONSIDER_BOARDS],
    *[(label, _getro_fetcher(label, collection_id, host), 720) for label, collection_id, host in GETRO_BOARDS],
]
# Feeds whose listings arrive without a description; the search fills in the best title matches.
DESCRIPTIONLESS_SOURCES = ({label for label, _, _ in CONSIDER_BOARDS} | {label for label, _, _ in GETRO_BOARDS}
                           | {"a16z portfolio"})


# Startup news: not job listings, but a lead list of companies that just raised or launched and are
# likely to hire. Add their Greenhouse/Lever/Ashby boards under Company boards to search them directly.
STARTUP_NEWS_FEEDS: list[tuple[str, str]] = [
    ("TechCrunch Venture", "https://techcrunch.com/category/venture/feed/"),
    ("Product Hunt", "https://www.producthunt.com/feed"),
]
ATOM = "{http://www.w3.org/2005/Atom}"


def startup_news(limit_per_feed: int = 30) -> tuple[list[dict], list[str]]:
    items, errors = [], []
    for name, url in STARTUP_NEWS_FEEDS:
        try:
            root = ET.fromstring(_fetch_text(url, accept="application/rss+xml, application/atom+xml, application/xml"))
        except (SourceError, ET.ParseError) as exc:
            errors.append(f"{name}: {exc}")
            continue
        for entry in root.findall("./channel/item")[:limit_per_feed]:  # RSS 2.0
            items.append({
                "source": name,
                "title": html.unescape((entry.findtext("title") or "").strip()),
                "url": (entry.findtext("link") or "").strip(),
                "summary": _plain_text(entry.findtext("description"))[:280],
                "published": (entry.findtext("pubDate") or "").strip(),
            })
        for entry in root.findall(f"{ATOM}entry")[:limit_per_feed]:  # Atom
            link = entry.find(f"{ATOM}link")
            items.append({
                "source": name,
                "title": html.unescape((entry.findtext(f"{ATOM}title") or "").strip()),
                "url": link.get("href", "") if link is not None else "",
                "summary": _plain_text(entry.findtext(f"{ATOM}content"))[:280],
                "published": (entry.findtext(f"{ATOM}published") or "").strip(),
            })
    return items, errors


def greenhouse_jobs(company: CompanySeed) -> list[Job]:
    token = urllib.parse.quote(company.slug.strip(), safe="")
    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    payload = _get_json(url)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise SourceError(f"Greenhouse returned an unexpected response for {company.name}.")
    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        jobs.append(
            Job(
                source=f"{company.name} (Greenhouse)",
                source_job_id=_source_id(item.get("id")),
                company=company.name,
                title=str(item.get("title") or ""),
                url=str(item.get("absolute_url") or ""),
                location=str((item.get("location") or {}).get("name") or ""),
                description=_plain_text(item.get("content")),
                published_at=str(item.get("updated_at") or ""),
                workplace_type="",
                job_type="",
                apply_url=str(item.get("absolute_url") or ""),
            )
        )
    return jobs


def lever_jobs(company: CompanySeed) -> list[Job]:
    site = urllib.parse.quote(company.slug.strip(), safe="")
    try:
        payload = _get_json(f"https://api.lever.co/v0/postings/{site}?mode=json")
    except SourceError:  # EU-hosted Lever accounts live on a separate host
        payload = _get_json(f"https://api.eu.lever.co/v0/postings/{site}?mode=json")
    if not isinstance(payload, list):
        raise SourceError(f"Lever returned an unexpected response for {company.name}.")
    jobs = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        categories = item.get("categories") or {}
        jobs.append(
            Job(
                source=f"{company.name} (Lever)",
                source_job_id=_source_id(item.get("id")),
                company=company.name,
                title=str(item.get("text") or ""),
                url=str(item.get("hostedUrl") or ""),
                location=str(categories.get("location") or ", ".join(categories.get("allLocations") or [])),
                description=_plain_text(item.get("descriptionPlain") or item.get("description")),
                published_at=str(item.get("createdAt") or ""),
                workplace_type=str(item.get("workplaceType") or ""),
                job_type=str(categories.get("commitment") or ""),
                apply_url=str(item.get("applyUrl") or item.get("hostedUrl") or ""),
                salary=str(item.get("salaryDescriptionPlain") or ""),
            )
        )
    return jobs


def ashby_jobs(company: CompanySeed) -> list[Job]:
    board = urllib.parse.quote(company.slug.strip(), safe="")
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"
    payload = _get_json(url)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise SourceError(f"Ashby returned an unexpected response for {company.name}.")
    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict) or item.get("isListed") is False:
            continue
        jobs.append(
            Job(
                source=f"{company.name} (Ashby)",
                source_job_id=_source_id(item.get("id")),
                company=company.name,
                title=str(item.get("title") or ""),
                url=str(item.get("jobUrl") or ""),
                location=str(item.get("location") or ""),
                description=_plain_text(item.get("descriptionPlain") or item.get("descriptionHtml")),
                published_at=str(item.get("publishedAt") or ""),
                workplace_type=str(item.get("workplaceType") or ""),
                job_type=str(item.get("employmentType") or ""),
                apply_url=str(item.get("applyUrl") or item.get("jobUrl") or ""),
                salary=json.dumps(item.get("compensation"), ensure_ascii=False) if item.get("compensation") else "",
            )
        )
    return jobs


WORKABLE_AI_TITLE = re.compile(r"(?<![a-z])(ai|ml|machine learning|data scien\w*|llm|computer vision|deep learning|nlp)(?![a-z])", re.I)


def _workable_v3_jobs(company: CompanySeed, account: str) -> list[Job]:
    """Workable's careers-page API. Its list has no descriptions, so only AI/ML-looking titles get a
    second call for theirs; the rest are kept title-only."""
    jobs, token = [], None
    for _ in range(10):  # 10 per page; 100 postings is plenty for one company
        body = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
        if token:
            body["token"] = token
        payload = _get_json(f"https://apply.workable.com/api/v3/accounts/{account}/jobs", body=body)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise SourceError(f"Workable returned an unexpected response for {company.name}.")
        for item in payload["results"]:
            if not isinstance(item, dict) or not item.get("shortcode"):
                continue
            loc = item.get("location") if isinstance(item.get("location"), dict) else {}
            title = str(item.get("title") or "")
            description = ""
            if WORKABLE_AI_TITLE.search(title):
                try:
                    detail = _get_json(f"https://apply.workable.com/api/v2/accounts/{account}/jobs/{item['shortcode']}")
                    if isinstance(detail, dict):
                        description = _plain_text(f"{detail.get('description') or ''} {detail.get('requirements') or ''}")
                except SourceError:
                    pass
            url = f"https://apply.workable.com/{account}/j/{item['shortcode']}/"
            jobs.append(Job(
                source=f"{company.name} (Workable)", source_job_id=str(item["shortcode"]), company=company.name,
                title=title, url=url,
                location=", ".join(str(p) for p in (loc.get("city"), loc.get("country")) if p),
                description=description, published_at=str(item.get("published") or ""),
                workplace_type={"remote": "remote", "hybrid": "hybrid", "on_site": "onsite"}.get(str(item.get("workplace") or ""), ""),
                job_type=str(item.get("type") or ""), apply_url=url,
            ))
        token = payload.get("nextPage")
        if not token:
            break
    return jobs


def workable_jobs(company: CompanySeed) -> list[Job]:
    account = urllib.parse.quote(company.slug.strip(), safe="")
    try:
        payload = _get_json(f"https://apply.workable.com/api/v1/widget/accounts/{account}?details=true")
    except SourceError as exc:
        # The older widget API rate-limits hard (HTTP 429 for hours); the careers-page API still answers.
        if "429" not in str(exc):
            raise
        return _workable_v3_jobs(company, account)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise SourceError(f"Workable returned an unexpected response for {company.name}.")
    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        place = ", ".join(part for part in (item.get("city"), item.get("state"), item.get("country")) if part)
        url = str(item.get("url") or item.get("shortlink") or "")
        jobs.append(Job(
            source=f"{company.name} (Workable)",
            source_job_id=_source_id(item.get("shortcode") or item.get("id")),
            company=company.name,
            title=str(item.get("title") or ""),
            url=url,
            location=place,
            description=_plain_text(item.get("description")),
            published_at=str(item.get("published_on") or item.get("created_at") or ""),
            workplace_type="remote" if item.get("telecommuting") else "",
            job_type=str(item.get("employment_type") or ""),
            apply_url=str(item.get("application_url") or url),
        ))
    return jobs


# SmartRecruiters lists can hold thousands of postings and carry no description, so ask only for AI/ML-ish ones.
SMARTRECRUITERS_QUERIES = ("machine learning", "artificial intelligence", "computer vision", "data scientist", "deep learning")


def smartrecruiters_jobs(company: CompanySeed, queries: tuple[str, ...] = SMARTRECRUITERS_QUERIES) -> list[Job]:
    ident = urllib.parse.quote(company.slug.strip(), safe="")
    found: dict[str, Job] = {}
    for query in queries:
        url = (f"https://api.smartrecruiters.com/v1/companies/{ident}/postings?limit=100&q="
               f"{urllib.parse.quote(query)}")
        payload = _get_json(url)
        if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
            raise SourceError(f"SmartRecruiters returned an unexpected response for {company.name}.")
        for item in payload["content"]:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            job_id = str(item["id"])
            loc = item.get("location") or {}
            place = str(loc.get("fullLocation") or ", ".join(p for p in (loc.get("city"), loc.get("country")) if p))
            link = f"https://jobs.smartrecruiters.com/{ident}/{job_id}"
            found.setdefault(job_id, Job(
                source=f"{company.name} (SmartRecruiters)", source_job_id=job_id, company=company.name,
                title=str(item.get("name") or ""), url=link, location=place,
                published_at=str(item.get("releasedDate") or ""),
                workplace_type="remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else ""),
                job_type=str((item.get("typeOfEmployment") or {}).get("label") or ""), apply_url=link,
            ))
    return list(found.values())


def _recruitee_location(item: dict) -> str:
    # Remote offers say only "Remote job"; the office city and country tell where the hire is employed.
    place = ", ".join(str(p) for p in (item.get("city"), item.get("country")) if p)
    label = str(item.get("location") or "")
    if label and place and place.casefold() not in label.casefold():
        return f"{label}, {place}"
    return label or place


def recruitee_jobs(company: CompanySeed) -> list[Job]:
    sub = urllib.parse.quote(company.slug.strip(), safe="")
    payload = _get_json(f"https://{sub}.recruitee.com/api/offers/")
    if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
        raise SourceError(f"Recruitee returned an unexpected response for {company.name}.")
    jobs = []
    for item in payload["offers"]:
        if not isinstance(item, dict) or item.get("status") not in (None, "published"):
            continue
        url = str(item.get("careers_url") or "")
        jobs.append(Job(
            source=f"{company.name} (Recruitee)", source_job_id=_source_id(item.get("id")), company=company.name,
            title=str(item.get("title") or ""), url=url,
            location=_recruitee_location(item),
            description=_plain_text(f"{item.get('description') or ''} {item.get('requirements') or ''}"),
            published_at=str(item.get("published_at") or item.get("created_at") or ""),
            workplace_type="hybrid" if item.get("hybrid") else ("remote" if item.get("remote") else ""),
            job_type=str(item.get("employment_type_code") or ""),
            apply_url=str(item.get("careers_apply_url") or url),
        ))
    return jobs


def personio_jobs(company: CompanySeed) -> list[Job]:
    sub = urllib.parse.quote(company.slug.strip(), safe="")
    text = ""
    for domain in ("jobs.personio.de", "jobs.personio.com"):
        try:
            text = _fetch_text(f"https://{sub}.{domain}/xml", accept="application/xml")
            break
        except SourceError:
            continue
    if not text:
        raise SourceError(f"Personio board not found for {company.name}.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise SourceError(f"Personio returned invalid XML for {company.name}.") from exc
    jobs = []
    for pos in root.iter("position"):
        def field(tag: str) -> str:
            return (pos.findtext(tag) or "").strip()
        offices = [field("office")] + [(o.text or "").strip() for o in pos.iterfind("additionalOffices/office")]
        desc = " ".join(_plain_text(sec.findtext("value")) for sec in pos.iterfind("jobDescriptions/jobDescription"))
        url = field("applyUrl") or f"https://{sub}.jobs.personio.de/job/{field('id')}"
        jobs.append(Job(
            source=f"{company.name} (Personio)", source_job_id=field("id"), company=company.name,
            title=field("name"), url=url, location=", ".join(o for o in offices if o), description=desc,
            published_at=field("createdAt"), job_type=field("employmentType"), apply_url=url,
        ))
    return jobs


def teamtailor_jobs(company: CompanySeed) -> list[Job]:
    sub = urllib.parse.quote(company.slug.strip(), safe="")
    text = _fetch_text(f"https://{sub}.teamtailor.com/jobs.rss", accept="application/rss+xml")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise SourceError(f"Teamtailor returned invalid XML for {company.name}.") from exc
    jobs = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        place = ", ".join(p.strip() for p in (item.findtext("{https://teamtailor.com/locations}locations/"
                          "{https://teamtailor.com/locations}location/{https://teamtailor.com/locations}city") or "",) if p)
        jobs.append(Job(
            source=f"{company.name} (Teamtailor)", source_job_id=(item.findtext("guid") or link).strip(),
            company=company.name, title=(item.findtext("title") or "").strip(), url=link, location=place,
            description=_plain_text(item.findtext("description")), published_at=(item.findtext("pubDate") or "").strip(),
            apply_url=link,
        ))
    return jobs


# VC board listings (Consider, Getro) carry no description. Most link to the employer's Greenhouse, Lever or
# Ashby posting, whose public job-board APIs return the full text, so the search can fill descriptions in for
# its best title matches only. Other employer sites return "" and keep matching on the title.
GREENHOUSE_URL = re.compile(r"^https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?P<board>[\w-]+)/jobs/(?P<id>\d+)")
GREENHOUSE_EMBED = re.compile(r"[?&]for=(?P<board>[\w-]+).*?[?&](?:token|gh_jid)=(?P<id>\d+)|[?&](?:token|gh_jid)=(?P<id2>\d+).*?[?&]for=(?P<board2>[\w-]+)")
LEVER_URL = re.compile(r"^https?://jobs(?:\.eu)?\.lever\.co/(?P<site>[\w.-]+)/(?P<id>[0-9a-f-]{36})")
ASHBY_URL = re.compile(r"^https?://jobs\.ashbyhq\.com/(?P<board>[^/?#]+)/(?P<id>[0-9a-f-]{36})")


def ats_supported(url: str) -> bool:
    url = (url or "").strip()
    return bool(GREENHOUSE_URL.match(url) or ("greenhouse.io" in url and GREENHOUSE_EMBED.search(url))
                or LEVER_URL.match(url) or ASHBY_URL.match(url))


def ats_description(url: str) -> str:
    """Full posting text for a Greenhouse, Lever or Ashby job URL; "" for any other site."""
    url = (url or "").strip()
    if match := GREENHOUSE_URL.match(url):
        board, job_id = match["board"], match["id"]
    elif "greenhouse.io" in url and (match := GREENHOUSE_EMBED.search(url)):
        board, job_id = match["board"] or match["board2"], match["id"] or match["id2"]
    else:
        board = job_id = ""
    if board:
        item = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
        return _plain_text(html.unescape(str(item.get("content") or ""))) if isinstance(item, dict) else ""
    if match := LEVER_URL.match(url):
        item = _get_json(f"https://api.lever.co/v0/postings/{match['site']}/{match['id']}")
        if not isinstance(item, dict):
            return ""
        parts = [str(item.get("descriptionPlain") or _plain_text(item.get("description")))]
        for section in item.get("lists") or []:
            if isinstance(section, dict):
                parts.append(f"{section.get('text') or ''}: {_plain_text(section.get('content'))}")
        parts.append(str(item.get("additionalPlain") or ""))
        return " ".join(part for part in parts if part.strip())
    if match := ASHBY_URL.match(url):
        payload = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{match['board']}")
        for item in (payload.get("jobs") or []) if isinstance(payload, dict) else []:
            if isinstance(item, dict) and match["id"] in str(item.get("jobUrl") or item.get("id") or ""):
                return str(item.get("descriptionPlain") or _plain_text(item.get("descriptionHtml")))
    return ""


ATS_FETCHERS: dict[str, Callable[[CompanySeed], list[Job]]] = {
    "greenhouse": greenhouse_jobs,
    "lever": lever_jobs,
    "ashby": ashby_jobs,
    "workable": workable_jobs,
    "smartrecruiters": smartrecruiters_jobs,
    "recruitee": recruitee_jobs,
    "personio": personio_jobs,
    "teamtailor": teamtailor_jobs,
}


BOARDS_DEADLINE = "Skipped: search time limit reached (will retry next search)"
# Workable answers HTTP 429 when many of its boards are fetched at once (seen at ~48 in parallel).
HOST_LIMITS: dict[str, threading.BoundedSemaphore] = {"workable": threading.BoundedSemaphore(2)}


def fetch_company_boards(companies: list[CompanySeed], workers: int = 32, deadline_seconds: float = 80.0,
                         progress: Callable[[int, int], None] | None = None
                         ) -> list[tuple[CompanySeed, list[Job] | None, str]]:
    """Fetch many company boards in parallel, giving up on stragglers after `deadline_seconds`.

    Returns (company, jobs, error) in the input order; a board cut off by the deadline has error BOARDS_DEADLINE.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def one(company: CompanySeed) -> tuple[list[Job] | None, str]:
        fetcher = ATS_FETCHERS.get(company.platform)
        if not fetcher:
            return None, f"Unsupported platform {company.platform}"
        limit = HOST_LIMITS.get(company.platform)
        try:
            if limit:
                with limit:
                    return fetcher(company), ""
            return fetcher(company), ""
        except SourceError as exc:
            return None, str(exc)
        except Exception as exc:  # one malformed board must not sink the whole search
            return None, f"{type(exc).__name__}: {exc}"

    if not companies:
        return []
    results: list[tuple[CompanySeed, list[Job] | None, str]] = [(c, None, BOARDS_DEADLINE) for c in companies]
    pool = ThreadPoolExecutor(max_workers=max(1, min(workers, len(companies))))
    futures = {pool.submit(one, c): i for i, c in enumerate(companies)}
    done = 0
    try:
        for future in as_completed(futures, timeout=max(1.0, deadline_seconds)):
            i = futures[future]
            jobs, error = future.result()
            results[i] = (companies[i], jobs, error)
            done += 1
            if progress:
                progress(done, len(companies))
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return results


# Boards with no public feed, or whose terms forbid automated collection. Shown as manual links only.
SOURCE_SHORTCUTS = [
    ("Bayt (Jordan AI jobs)", "https://www.bayt.com/en/jordan/jobs/ai-and-tech-jobs-in-amman/", "Biggest MENA job board; browse by hand"),
    ("GulfTalent", "https://www.gulftalent.com/jordan/jobs", "Gulf and Jordan listings; browse by hand"),
    ("YC Work at a Startup", "https://www.workatastartup.com/jobs", "Also searched automatically; applying needs a free YC account"),
    ("YC jobs directory", "https://www.ycombinator.com/jobs", "YC roles also arrive via the HN Jobs feed"),
    ("a16z Portfolio Jobs", "https://jobs.a16z.com/jobs", "Also searched automatically"),
    ("Wellfound (AngelList Talent)", "https://wellfound.com/jobs", "Blocks automated access with a Cloudflare check; search by hand or use its email alerts"),
    ("Career Hound", "https://www.careerhound.io/job-search/all", "Company names and apply links are hidden without a paid plan"),
    ("Top Startups", "https://topstartups.io/jobs/", "Funded-startup board; no public API"),
    ("startup.jobs", "https://startup.jobs/", "No public API"),
    ("Underdog.io", "https://underdog.io/", "Apply once, startups reach out"),
    ("Accel portfolio", "https://jobs.accel.com/jobs", "Also searched automatically"),
    ("General Catalyst portfolio", "https://jobs.generalcatalyst.com/jobs", "Also searched automatically"),
    ("Index Ventures startup jobs", "https://www.indexventures.com/startup-jobs", "No public API"),
]
