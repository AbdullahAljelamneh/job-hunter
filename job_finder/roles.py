"""Positions the user can pick, each expanded to the other names employers use for the same job.

The user chooses positions (e.g. "AI Engineer"); the search matches every title variant, so nobody
has to type keywords. Skills come from the chosen CV profile.
"""

ROLE_FAMILIES: dict[str, list[str]] = {
    "AI Engineer": [
        "AI Engineer", "Artificial Intelligence Engineer", "Applied AI Engineer", "AI Software Engineer",
        "AI/ML Engineer", "AI Developer", "Generative AI Engineer", "GenAI Engineer",
        "AI Solutions Engineer", "AI Platform Engineer", "AI Research Engineer",
        "AI Forward Engineer", "Forward Deployed AI Engineer", "AI Forward Deployed Engineer",
    ],
    "LLM / Agent Engineer": [
        "LLM Engineer", "Large Language Model Engineer", "AI Agent Engineer", "Agentic AI Engineer",
        "NLP Engineer", "Natural Language Processing Engineer", "Prompt Engineer", "Conversational AI Engineer",
    ],
    "Machine Learning Engineer": [
        "Machine Learning Engineer", "ML Engineer", "Applied Machine Learning Engineer",
        "Applied ML Engineer", "Machine Learning Developer", "Machine Learning Software Engineer",
        "ML Software Engineer", "MLOps Engineer", "ML Platform Engineer", "ML Infrastructure Engineer",
        "Machine Learning Research Engineer",
    ],
    "Data Scientist / Applied Scientist": [
        "Data Scientist", "Applied Scientist", "Machine Learning Scientist", "Research Scientist",
        "Applied Research Scientist", "Applied Researcher",
    ],
    "Computer Vision Engineer": [
        "Computer Vision Engineer", "Computer Vision Scientist", "Computer Vision Researcher",
        "Deep Learning Engineer", "Deep Learning Researcher", "Vision Engineer",
        "Image Processing Engineer", "CV Engineer",
    ],
    "Medical Imaging ML Engineer": [
        "Medical Imaging ML Engineer", "Medical Imaging Engineer", "Medical Imaging Scientist",
        "Medical Image Analysis Engineer", "Medical AI Engineer", "Clinical ML Engineer",
        "Clinical AI Engineer", "Healthcare AI Engineer", "Healthcare Machine Learning Engineer",
        "Radiology AI Engineer", "Imaging Research Engineer", "Imaging AI Engineer",
        "Imaging Scientist", "Digital Pathology Engineer", "Biomedical Imaging Engineer",
    ],
}

# Which positions each CV starts with (by profile_id); anything else starts from its own saved titles.
DEFAULT_POSITIONS: dict[str, list[str]] = {
    "ai_engineer": ["AI Engineer", "LLM / Agent Engineer", "Machine Learning Engineer"],
    "medical_imaging_ml": ["Medical Imaging ML Engineer", "Computer Vision Engineer", "Machine Learning Engineer"],
}


def expand_positions(positions: list[str]) -> list[str]:
    """Every title variant for the chosen positions, de-duplicated, order kept.
    A name that is not a known position is kept as a title of its own."""
    seen: set[str] = set()
    out: list[str] = []
    for position in positions:
        for title in ROLE_FAMILIES.get(position, [position]):
            key = title.casefold()
            if key not in seen:
                seen.add(key)
                out.append(title)
    return out
