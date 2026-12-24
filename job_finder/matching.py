import json
import re
from functools import lru_cache
from datetime import datetime, timezone

from .models import SearchProfile


# Staleness limits (days). A posting with a date is dropped once it is older than MAX_POSTING_AGE_DAYS.
# A posting without a usable date is dropped when no fetch has seen it for MAX_UNSEEN_DAYS.
MAX_POSTING_AGE_DAYS = 60
MAX_UNSEEN_DAYS = 14

# Points taken off the rule score for locations the user cannot realistically take.
OUTSIDE_REGION_PENALTY = 15.0
REMOTE_UNVERIFIED_PENALTY = 5.0
OTHER_REGION_PENALTY = 6.0
EUROPE_NO_VISA_PENALTY = 12.0
LOCATION_POINTS = {"worldwide_remote": 20.0, "jordan": 20.0, "gulf": 18.0, "europe": 15.0,
                   "remote_unverified": 8.0, "remote_restricted": 0.0, "other": 0.0}
# Jobs a Jordan-based candidate cannot take: citizenship, clearance or export-control requirements.
CITIZENSHIP_RE = re.compile(
    r"(?<!\w)(?:security clearance|ts sci|top secret|secret clearance|active clearance|itar|"
    r"u\.?s\.? persons?|u\.?s\.? citizens?(?:hip)?|citizenship (?:is )?required|"
    r"eligible (?:for|to obtain) (?:a )?(?:security )?clearance|export control(?:led)?)(?!\w)", re.I)

GULF_PLACES = {
    "bahrain", "kuwait", "oman", "qatar", "saudi arabia", "saudi", "uae",
    "united arab emirates", "dubai", "abu dhabi", "sharjah", "riyadh", "jeddah", "doha",
    "manama", "muscat", "kuwait city", "gcc", "middle east", "mena", "levant",
}
EUROPE_PLACES = {
    "albania", "andorra", "austria", "belarus", "belgium", "bosnia", "bulgaria",
    "croatia", "cyprus", "czechia", "czech republic", "denmark", "estonia", "finland",
    "france", "germany", "greece", "hungary", "iceland", "ireland", "italy", "kosovo",
    "latvia", "liechtenstein", "lithuania", "luxembourg", "malta", "moldova", "monaco",
    "montenegro", "netherlands", "north macedonia", "norway", "poland", "portugal",
    "romania", "russia", "san marino", "serbia", "slovakia", "slovenia", "spain",
    "sweden", "switzerland", "uk", "united kingdom", "england", "scotland", "wales",
    "ukraine", "vatican", "europe", "european", "eu", "european union", "emea",
    "great britain", "gb",
}
# Big European cities. Ignored when the location also carries a US state code ("Dublin, CA", "Paris, TX").
EUROPE_CITIES = {
    "london", "berlin", "paris", "amsterdam", "munich", "madrid", "barcelona", "lisbon", "dublin",
    "zurich", "stockholm", "copenhagen", "oslo", "helsinki", "vienna", "warsaw", "prague",
    "budapest", "tallinn", "vilnius", "kaunas", "bucharest",
}
JORDAN_PLACES = {"jordan", "amman", "irbid", "zarqa", "aqaba"}
# Places a remote job can be limited to that the user (living in Jordan) cannot take.
BLOCKED_REGIONS = {
    "united states", "united states of america", "usa", "us", "u s", "u s a", "america", "americas",
    "north america", "canada", "latin america", "latam", "south america", "central america",
    "mexico", "brazil", "argentina", "chile", "colombia", "peru", "uruguay", "ecuador", "venezuela",
    "costa rica", "panama", "puerto rico", "india", "pakistan", "bangladesh", "sri lanka", "nepal",
    "philippines", "indonesia", "vietnam", "thailand", "malaysia", "singapore", "japan", "china",
    "hong kong", "taiwan", "korea", "south korea", "asia", "apac", "asia pacific", "oceania",
    "australia", "new zealand", "africa", "nigeria", "kenya", "south africa", "egypt", "morocco",
    "ghana", "israel", "turkey", "turkiye", "nicaragua", "guatemala", "honduras", "el salvador",
    "bolivia", "paraguay", "dominican republic", "jamaica", "cuba", "haiti", "cambodia", "laos",
    "myanmar", "mongolia", "kazakhstan", "uzbekistan", "georgia", "armenia", "azerbaijan", "iran",
    "iraq", "syria", "lebanon", "libya", "algeria", "tunisia", "sudan", "ethiopia", "tanzania",
    "uganda", "rwanda", "senegal", "cameroon", "zimbabwe", "zambia", "namibia",
    # cities and states that show up as the only location of a remote job
    "san francisco", "new york", "new york city", "nyc", "los angeles", "seattle", "boston", "austin",
    "chicago", "denver", "atlanta", "miami", "washington dc", "palo alto", "mountain view",
    "san jose", "san diego", "redmond", "bay area", "silicon valley", "california", "texas",
    "florida", "massachusetts", "colorado", "washington", "virginia", "new jersey", "pennsylvania",
    "oregon", "toronto", "vancouver", "montreal", "ontario", "british columbia",
    "islamabad", "lahore", "karachi", "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad",
    "gurugram", "pune", "chennai", "manila", "jakarta", "sao paulo", "buenos aires", "bogota",
    "lima", "santiago", "mexico city", "sydney", "melbourne", "tokyo", "seoul", "shanghai",
    "beijing", "tel aviv", "lagos", "nairobi", "cairo", "johannesburg", "cape town", "kuala lumpur",
    "taipei", "bangkok", "ho chi minh", "hanoi", "dhaka", "colombo", "kathmandu", "auckland",
    "wellington", "brisbane", "perth", "istanbul", "ankara", "tbilisi", "yerevan", "baku", "tashkent",
    "almaty", "beirut", "baghdad", "tehran", "tunis", "algiers", "casablanca",
}
# US state codes written in capitals after a comma or slash, as in "Austin, TX". DE is left out on purpose.
_US_STATE_CODES = (
    "AL AK AZ AR CA CO CT FL GA IL IA KS KY MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
    "ND OH PA RI SC SD TN TX UT VT VA WA WV WI WY DC SF NYC"
).split()
# Codes that are also ordinary words ("Remote, OR hybrid") only count when they end the item.
_US_AMBIGUOUS_CODES = "HI ID IN LA ME OK OR".split()
_US_CODE_RE = re.compile(
    r"(?:^|[,/(&|])\s*(?:(?:" + "|".join(_US_STATE_CODES) + r")(?=$|[\s,/()&|\-])"
    r"|(?:" + "|".join(_US_AMBIGUOUS_CODES) + r")\s*(?=$|[,/)&|\-]))"
)


@lru_cache(maxsize=512)  # the same posting text is normalised once per term otherwise; the result is unchanged
def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).strip()


def _term_in(term: str, text: str) -> bool:
    needle = _normalize(term)
    # Normalised text is lowercase words separated by single spaces, so a padded substring test is the
    # same as a whole-word match and far faster than a regex over long descriptions.
    return bool(needle) and f" {needle} " in f" {_normalize(text)} "


def _terms_regex(terms) -> re.Pattern:
    parts = sorted({_normalize(term) for term in terms if _normalize(term)}, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(part) for part in parts) + r")(?!\w)")


_GULF_RE = _terms_regex(GULF_PLACES)
_EUROPE_RE = _terms_regex(EUROPE_PLACES)
_EUROPE_CITY_RE = _terms_regex(EUROPE_CITIES)
_JORDAN_RE = _terms_regex(JORDAN_PLACES)
_BLOCKED_RE = _terms_regex(BLOCKED_REGIONS)
# Names that contain a region word but are somewhere else.
_FALSE_FRIENDS_RE = re.compile(r"(?<!\w)(?:new england|new south wales|new mexico)(?!\w)")

GLOBAL_REMOTE_MARKERS = (
    "worldwide remote", "remote worldwide", "globally remote", "remote globally",
    "work from anywhere", "anywhere in the world", "remote anywhere",
    "any country", "open to applicants worldwide", "worldwide applicants",
    "candidates worldwide", "anywhere worldwide",
)
# Words that make a location text say "remote" outright.
_REMOTE_WORD_RE = re.compile(r"(?<!\w)(?:remote|remotely|work from home|wfh|telecommute|distributed)(?!\w)")
# Words that say "any country"; they only count as remote when no stated place contradicts them.
_WORLDWIDE_RE = re.compile(
    r"(?<!\w)(?:worldwide|world wide|global|globally|anywhere|any country|all countries)(?!\w)"
)
_US_NAMES = r"(?:usa|u s a|u s|us|united states(?: of america)?)"
_ANYWHERE_US_RE = re.compile(r"(?<!\w)anywhere (?:in )?(?:the )?" + _US_NAMES + r"(?!\w)")
# The description says the job is remote when the location field does not.
_DESCRIPTION_REMOTE_RE = re.compile(
    r"(?<!\w)(?:fully remote|100 remote|remote first|work remotely|remote position|remote role|remote job)(?!\w)"
)
# Phrases in a description that tie the job to the US or Canada even if the location just says "Remote".
_DESCRIPTION_RESTRICTION_RES = (
    re.compile(r"(?<!\w)(?:usa|u s a|u s|us|united states|canada|uk) only(?!\w)"),
    re.compile(r"(?<!\w)(?:us|u s|usa|united states) (?:based|citizens?|residents?|candidates only)(?!\w)"),
    re.compile(r"(?<!\w)(?:must|need to|required to|have to) (?:\w+ ){0,3}(?:located|based|reside|resident|live) "
               r"(?:in|within) (?:the )?" + _US_NAMES + r"(?!\w)"),
    re.compile(r"(?<!\w)(?:authori[sz]ed|eligible|legally entitled|legal right|permitted|right) to work in (?:the )?"
               + _US_NAMES + r"(?!\w)"),
)
# Descriptions that make a "remote" flag wrong. Plain "hybrid" is left out: "hybrid model" is ML vocabulary.
_HYBRID_RE = re.compile(
    r"(?<!\w)(?:hybrid (?:work|working|role|position|schedule|setup|set up|arrangement|policy|model of work|workplace|office)"
    r"|(?:remote|remotely|remotly) hybrid|hybrid remote|hybrid on ?site|on ?site hybrid"
    r"|\d (?:days?|times) (?:a|per|each) week (?:in|at|from) (?:the |our )?office"
    r"|in (?:the )?office \d (?:days?|times)|in office (?:at least )?\d)(?!\w)"
)
_ONLY_RE = re.compile(r"(?<!\w)[a-z]+ only(?!\w)")
_TITLE_WORLDWIDE_RE = re.compile(
    r"(?<!\w)(?:remote (?:\w+ )?worldwide|worldwide remote|remote (?:\w+ )?global(?:ly)?|global(?:ly)? remote"
    r"|remote anywhere|anywhere in the world)(?!\w)"
)
_VISA_SUPPORT_RE = re.compile(
    r"(?<!\w)(?:visa sponsorship|sponsor (?:your |a |work )?visas?|visa support|relocation (?:support|package|assistance|bonus)"
    r"|relocate you|help (?:you )?relocate|we sponsor|sponsorship (?:is )?available)(?!\w)"
)
# Older names kept for callers that still import them.
REMOTE_MARKERS = ("remote", "work from home", "distributed", "anywhere", "worldwide")
REMOTE_RESTRICTION_MARKERS = tuple(sorted(BLOCKED_REGIONS))


def description_restricts_to_us(description: str) -> bool:
    text = _normalize(description)
    return any(pattern.search(text) for pattern in _DESCRIPTION_RESTRICTION_RES)


# "Hiring GMT-8 to GMT+2", "UTC-5 to UTC+1": a time-zone window for remote hires. Jordan is UTC+3.
_TZ_RANGE_RE = re.compile(r"(?:gmt|utc)\s*([+\-\u2212]\s*\d{1,2})?\s*(?:to|-|\u2013|and)\s*(?:gmt|utc)?\s*([+\-\u2212]\s*\d{1,2})", re.I)
JORDAN_UTC_OFFSET = 3


def outside_jordan_hours(text: str) -> bool:
    for match in _TZ_RANGE_RE.finditer(text or ""):
        def offset(part):
            return int(re.sub(r"\s", "", (part or "+0").replace("\u2212", "-")))
        low, high = sorted((offset(match.group(1)), offset(match.group(2))))
        if not low <= JORDAN_UTC_OFFSET <= high:
            return True
    return False


def says_hybrid(description: str) -> bool:
    return bool(_HYBRID_RE.search(_normalize(description)))


def location_bucket(location: str, workplace_type: str = "", description: str = "", title: str = "") -> str:
    """Where the job sits for a candidate living in Jordan. Matches whole words only
    ("romania" is not Gulf, "milwaukee" is not Europe). A remote job tied to a country or region the
    candidate cannot take is `remote_restricted`, even when its description sounds worldwide."""
    raw = location or ""
    loc = _FALSE_FRIENDS_RE.sub(" ", _normalize(raw))
    wt = _normalize(workplace_type)
    # A board's "remote" flag loses to a description that says the job is hybrid or in the office.
    hybrid = wt == "hybrid" or says_hybrid(description)
    if hybrid:
        wt = "hybrid"
        loc = _REMOTE_WORD_RE.sub(" ", loc)
    text = f"{loc} {wt}".strip()
    blocked = bool(_BLOCKED_RE.search(loc)) or bool(_US_CODE_RE.search(raw))
    # "UK Only", "EU only": limited to a place that is not Jordan or the Gulf.
    if _ONLY_RE.search(loc) and not _JORDAN_RE.search(loc) and not _GULF_RE.search(loc):
        return "remote_restricted"
    # "AI Researcher (100% remote - Worldwide)": the title can settle it.
    # It beats an office city (Recruitee lists one per clone), but not an explicit "US only" in the text.
    if not hybrid and _TITLE_WORLDWIDE_RE.search(_normalize(title)) and not description_restricts_to_us(description):
        return "worldwide_remote"
    loc_for_worldwide = _ANYWHERE_US_RE.sub(" usa ", loc)
    worldwide = bool(_WORLDWIDE_RE.search(f"{loc_for_worldwide} {wt}"))
    is_remote = not hybrid and (bool(_REMOTE_WORD_RE.search(text)) or (worldwide and not blocked))
    if not hybrid and not is_remote and not loc and _DESCRIPTION_REMOTE_RE.search(_normalize(description)):
        is_remote = True

    if is_remote and outside_jordan_hours(f"{raw} {description}"):
        return "remote_restricted"
    if is_remote and worldwide:
        return "worldwide_remote"
    if _JORDAN_RE.search(loc):
        return "jordan"
    if _GULF_RE.search(loc):
        return "gulf"
    if _EUROPE_RE.search(loc) or (not _US_CODE_RE.search(raw) and _EUROPE_CITY_RE.search(loc)):
        return "europe"
    if not is_remote:
        return "other"
    if blocked:
        return "remote_restricted"
    # Remote with no place named: the description may settle it, in either direction.
    if description_restricts_to_us(description):
        return "remote_restricted"
    desc = _normalize(description)
    if any(_normalize(term) in desc for term in GLOBAL_REMOTE_MARKERS):
        return "worldwide_remote"
    return "remote_unverified"


def parse_datetime(value) -> datetime | None:
    """Parse an ISO-style date or timestamp into an aware UTC datetime; None when it cannot be read."""
    if not value:
        return None
    text = str(value).strip()
    if re.fullmatch(r"\d{9,13}", text):
        # Unix time, in seconds or milliseconds (some boards send createdAt this way).
        number = int(text)
        return datetime.fromtimestamp(number / 1000 if number > 10**11 else number, tz=timezone.utc)
    try:
        # Recruitee writes "2026-05-19 11:51:58 UTC"; unparsed, those dates never went stale.
        text = re.sub(r"\s*(?:UTC|GMT)$", "+00:00", str(value).strip(), flags=re.I)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# Longer limit for a job its employer's own board still lists. Equal to MAX_POSTING_AGE_DAYS means no
# exception: everything over 60 days is dropped and deleted. Raise it (it was 120) to keep those jobs.
MAX_BOARD_LISTED_AGE_DAYS = 60
_BOARD_SOURCE_RE = re.compile(r"\((?:ashby|greenhouse|lever|personio|recruitee|smartrecruiters|teamtailor|workable)\)$", re.I)


def _listed_on_board(job: dict, now: datetime) -> bool:
    last_seen = parse_datetime(job.get("last_seen"))
    return bool(_BOARD_SOURCE_RE.search(str(job.get("source") or "").strip())
                and last_seen and (now - last_seen).days <= 2)


def stale_reason(job: dict, now: datetime | None = None) -> str:
    """Why a posting is too old to recommend, or "" when it is fine.

    With a published date: older than MAX_POSTING_AGE_DAYS is stale. Without a usable date: stale when
    the job was last seen in a fetch more than MAX_UNSEEN_DAYS ago."""
    now = now or datetime.now(timezone.utc)
    published = parse_datetime(job.get("published_at"))
    if published:
        age = (now - published).days
        if age > MAX_POSTING_AGE_DAYS and not (age <= MAX_BOARD_LISTED_AGE_DAYS and _listed_on_board(job, now)):
            return f"Posted {age} days ago (limit {MAX_POSTING_AGE_DAYS})."
        return ""
    last_seen = parse_datetime(job.get("last_seen"))
    if last_seen:
        unseen = (now - last_seen).days
        if unseen > MAX_UNSEEN_DAYS:
            return f"No posting date, and not seen in any fetch for {unseen} days (limit {MAX_UNSEEN_DAYS})."
    return ""


def is_expired(job: dict, now: datetime | None = None) -> bool:
    """Whether a listing is old enough to delete: posted too long ago or, when it has no usable date,
    not seen in any fetch for MAX_POSTING_AGE_DAYS."""
    now = now or datetime.now(timezone.utc)
    if parse_datetime(job.get("published_at")):
        return bool(stale_reason(job, now))
    last_seen = parse_datetime(job.get("last_seen"))
    return bool(last_seen and (now - last_seen).days > MAX_POSTING_AGE_DAYS)


SENIOR_TITLE = re.compile(
    r"(?<![a-z0-9])(senior|sr|staff|principal|lead|head|director|manager|vp|vice president|architect|"
    r"distinguished|fellow|chief)(?![a-z0-9])", re.I)
MAX_YEARS_REQUIRED = 5
# The first number is the minimum asked: "2-4 years" and "0–2 years" (en dash) mean 2 and 0.
YEARS_REQUIRED = re.compile(r"(\d{1,2})\s*(?:\+|[-\u2013\u2014]\s*\d{1,2}|to\s*\d{1,2})?\s*\+?\s*(?:years|yrs)\b", re.I)


def seniority_reason(job: dict) -> str:
    """Why a job is too senior for a junior/mid-level search, or '' if it is not."""
    title = job.get("title", "") or ""
    hit = SENIOR_TITLE.search(title)
    if hit:
        return f"senior-level title ({hit.group(1)})"
    years = required_years(job.get("description", "") or "")
    if years >= MAX_YEARS_REQUIRED:
        return f"asks for {years}+ years of experience"
    return ""


INTERN_TITLE = re.compile(r"(?<![a-z0-9])(intern|internship|working student|werkstudent|co-?op|trainee|apprentice)(?![a-z0-9])", re.I)
PHD_RE = re.compile(r"(?<![a-z0-9])(?:ph\.? ?d\.?|doctorate|doctoral degree)(?![a-z0-9])", re.I)
_PREFERRED_RE = re.compile(r"prefer|nice to have|a plus|is a plus|bonus|ideally|desirable|advantage|or equivalent", re.I)
# Points off when a job asks a bit more than the CV has; far more than that is not recommended at all.
PHD_PREFERRED_PENALTY = 20.0
_RESEARCH_TITLE_RE = re.compile(r"(?<![a-z])(research|researcher|scientist)(?![a-z])", re.I)
EXTRA_YEARS_PENALTY = 12.0


def required_years(description: str) -> int:
    """Largest "N+ years ... experience" the posting asks for (0 when none is stated)."""
    text = re.sub(r"\s+", " ", description or "")
    found = 0
    for match in YEARS_REQUIRED.finditer(text):
        context = text[max(0, match.start() - 60): match.end() + 60].casefold()
        years = int(match.group(1))
        if "experience" in context and years <= 15:
            found = max(found, years)
    return found


def phd_ask(description: str) -> str:
    """'required', 'preferred' or '' for how the posting mentions a PhD."""
    text = re.sub(r"\s+", " ", description or "")
    kinds = set()
    for match in PHD_RE.finditer(text):
        context = text[max(0, match.start() - 80): match.end() + 80]
        kinds.add("preferred" if _PREFERRED_RE.search(context) else "required")
    return "required" if "required" in kinds else ("preferred" if kinds else "")


def qualification_check(job: dict, profile: SearchProfile) -> tuple[float, str, list[str]]:
    """Compare what the posting asks for with the CV: (points off, reason it is not recommended, notes)."""
    if profile.years_experience is None and not profile.degree:
        return 0.0, "", []
    title = job.get("title", "") or ""
    description = job.get("description", "") or ""
    penalty, notes = 0.0, []
    intern = INTERN_TITLE.search(title)
    if intern and (profile.years_experience or 0) >= 0.5:
        return 0.0, f"internship-level role ({intern.group(1)}); you already work as an engineer", []
    if profile.degree.casefold() != "phd":
        ask = phd_ask(f"{title} {description}")
        if ask == "required":
            return 0.0, "asks for a PhD", []
        if ask and _RESEARCH_TITLE_RE.search(title):
            return 0.0, "research role that looks for a PhD", []
        if ask == "preferred":
            penalty += PHD_PREFERRED_PENALTY
            notes.append(f"Prefers a PhD (you have a {profile.degree or 'different degree'}): -{PHD_PREFERRED_PENALTY:.0f}")
    if profile.years_experience is not None:
        asked = required_years(description)
        have = profile.years_experience
        if asked > have + 2 and asked >= 3:
            return 0.0, f"asks for {asked}+ years of experience (you have about {have:g})", []
        if asked > have + 1:
            penalty += EXTRA_YEARS_PENALTY
            notes.append(f"Asks for {asked}+ years (you have about {have:g}): -{EXTRA_YEARS_PENALTY:.0f}")
    return penalty, "", notes


def score_job(job: dict, profile: SearchProfile) -> dict:
    title = job.get("title", "")
    description = job.get("description", "")
    searchable = f"{title} {description} {job.get('company', '')}"
    matched_roles = [role for role in profile.target_roles if _term_in(role, searchable)]
    matched_title_roles = [role for role in profile.target_roles if _term_in(role, title)]
    matched_skills = [skill for skill in profile.skills if _term_in(skill, description)]
    matched_industries = [item for item in profile.industries if _term_in(item, searchable)]

    role_score = 40.0 if matched_title_roles else (16.0 if matched_roles else 0.0)
    if len(matched_title_roles) > 1:
        role_score = min(45.0, role_score + 3.0 * (len(matched_title_roles) - 1))
    skill_score = 40.0 * min(1.0, len(matched_skills) / max(1, min(6, len(profile.skills))))
    industry_score = 5.0 if matched_industries else 0.0

    bucket = location_bucket(
        job.get("location", ""), job.get("workplace_type", ""), description, title
    )
    # Realistic-for-a-Jordan-based-candidate first: visas are far easier in Europe and the Gulf than the US.
    location_score = LOCATION_POINTS.get(bucket, 0.0)

    # Hard rule: remote limited to a place the user cannot take, or onsite outside the priority regions,
    # is never recommended. The score is still stored (and lowered) so the reason is visible.
    raw_location = job.get("location", "") or ""
    # Onsite in the US, Asia, Latin America etc. needs a work visa a Jordan-based junior candidate rarely gets.
    onsite_far = bucket == "other" and (
        bool(_BLOCKED_RE.search(_FALSE_FRIENDS_RE.sub(" ", _normalize(raw_location)))) or bool(_US_CODE_RE.search(raw_location)))
    location_blocked = bucket == "remote_restricted" or onsite_far
    europe_no_visa = bucket == "europe" and not _VISA_SUPPORT_RE.search(_normalize(description))
    penalty = 0.0
    if bucket == "remote_restricted":
        penalty = OUTSIDE_REGION_PENALTY
    elif bucket == "other":
        penalty = OTHER_REGION_PENALTY
    elif bucket == "remote_unverified":
        penalty = REMOTE_UNVERIFIED_PENALTY
    elif europe_no_visa:
        # Europe usually means living there (EU work permit); only roles that offer visa help keep full points.
        penalty = EUROPE_NO_VISA_PENALTY
    qualification_penalty, qualification_block, qualification_notes = qualification_check(job, profile)
    penalty += qualification_penalty
    score = round(max(0.0, min(100.0, role_score + skill_score + industry_score + location_score - penalty)), 1)

    text = f"{title} {description} {job.get('location', '')}"
    excluded_hits = [term for term in profile.excluded_terms if _term_in(term, text)]
    seniority = qualification_block or seniority_reason(job)
    citizenship = CITIZENSHIP_RE.search(f"{title} {description}")
    if citizenship and not seniority:
        seniority = f"needs citizenship or a security clearance ({citizenship.group(0).strip()})"
    notes = []
    if matched_title_roles:
        notes.append("Role title matched: " + ", ".join(matched_title_roles[:4]))
    elif matched_roles:
        notes.append("Role appears in description: " + ", ".join(matched_roles[:4]))
    if matched_skills:
        notes.append("CV skills found: " + ", ".join(matched_skills[:8]))
    if matched_industries:
        notes.append("Industry fit: " + ", ".join(matched_industries[:3]))
    notes.append({
        "worldwide_remote": "Location priority: worldwide remote; confirm the posting accepts applicants based in Jordan.",
        "jordan": "Location priority: Jordan.",
        "gulf": "Location priority: Gulf.",
        "europe": "Location priority: Europe.",
        "remote_unverified": "Remote is listed, but eligible countries are unspecified. Confirm whether applicants based in Jordan are eligible.",
        "remote_restricted": "Remote is limited to a stated country or region that does not include Jordan.",
        "other": "Elsewhere in the world (you are open to relocating).",
    }[bucket])
    notes.extend(qualification_notes)
    if onsite_far:
        notes.append("Not recommended: onsite in a country that would need a work visa you are unlikely to get.")
    elif location_blocked:
        notes.append("Not recommended: remote only for a country or region you cannot take (for example US or Canada only).")
    elif europe_no_visa:
        notes.append(f"Europe with no visa or relocation support mentioned: -{EUROPE_NO_VISA_PENALTY:.0f}")
    elif bucket == "remote_unverified":
        notes.append("Ranked lower because the eligible countries are not stated.")
    if excluded_hits:
        notes.append("Excluded term found: " + ", ".join(excluded_hits))
    if seniority:
        notes.append("Not recommended: " + seniority)

    return {
        "seniority_blocked": bool(seniority),
        "score": score,
        "location_bucket": bucket,
        "location_blocked": location_blocked,
        "matched_roles": matched_roles,
        "matched_skills": matched_skills,
        "notes": notes,
        "excluded_hits": excluded_hits,
    }


def parse_json_field(row: dict, key: str, default=None):
    try:
        return json.loads(row.get(key) or "null") or default
    except (TypeError, json.JSONDecodeError):
        return default


def format_posted(value: str) -> str:
    if not value:
        return "Date not provided"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.strftime("%Y-%m-%d")
    except ValueError:
        return value[:10]
