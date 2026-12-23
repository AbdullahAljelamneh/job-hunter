"""Read local CV-derived profiles without putting personal profile data in source control."""

import json
from copy import deepcopy
from pathlib import Path


PROFILE_PATH = Path("data/profiles.json")
FALLBACK_PROFILES = {
    "ai_engineer": {
        "profile_id": "ai_engineer",
        "name": "AI Engineer",
        "target_roles": [],
        "skills": [],
        "industries": [],
        "excluded_terms": [],
        "min_score": 40,
    },
    "medical_imaging_ml": {
        "profile_id": "medical_imaging_ml",
        "name": "ML Engineer - Medical Imaging",
        "target_roles": [],
        "skills": [],
        "industries": [],
        "excluded_terms": [],
        "min_score": 40,
    },
}


def load_profiles() -> dict:
    if not PROFILE_PATH.exists():
        return deepcopy(FALLBACK_PROFILES)
    try:
        data = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data:
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return deepcopy(FALLBACK_PROFILES)


def profile_defaults(profile_id: str, profiles: dict | None = None) -> dict:
    catalog = profiles or load_profiles()
    return deepcopy(catalog[profile_id])
