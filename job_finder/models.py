from dataclasses import dataclass, field


@dataclass
class Job:
    source: str
    source_job_id: str
    company: str
    title: str
    url: str
    location: str = ""
    description: str = ""
    published_at: str = ""
    workplace_type: str = ""
    job_type: str = ""
    apply_url: str = ""
    salary: str = ""


@dataclass
class CompanySeed:
    name: str
    platform: str
    slug: str
    website: str = ""


@dataclass
class SearchProfile:
    profile_id: str
    name: str
    target_roles: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    industries: list[str] = field(default_factory=list)
    excluded_terms: list[str] = field(default_factory=list)
    min_score: float = 40.0
    # From the CV. Empty / None means "not given": then only the old 5+ years rule applies.
    degree: str = ""  # "bachelor", "master" or "phd"
    years_experience: float | None = None
    location_priority: list[str] = field(
        default_factory=lambda: [
            "worldwide_remote", "jordan", "gulf", "europe",
            "remote_unverified", "remote_restricted", "other",
        ]
    )
