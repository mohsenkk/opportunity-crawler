import re
from pathlib import Path

from crawler.files import atomic_write
from crawler.models.profile import CandidateProfile, Degree, NEUTRAL_SKILLS, Preferences
from crawler.profile.parser import read_resume, redact_pii


def build_profile(path: Path, preferences: Preferences, output: Path) -> CandidateProfile:
    resume = redact_pii(read_resume(path))
    skills = [
        skill for skill in NEUTRAL_SKILLS
        if re.search(r"(?<!\w)" + re.escape(skill) + r"(?!\w)", resume,
                     flags=0 if skill == "R" else re.I)
    ]
    degree: Degree | None = preferences.degree_override
    degrees: tuple[tuple[Degree, str], ...] = (
        ("doctorate", r"\b(?:Ph\.?D\.?|doctorate|DPhil)\b"),
        ("master", r"\b(?:master(?:'s|’s)?|M\.?Sc\.?|MBA|M\.?Eng\.?|M\.?A\.)\b"),
        ("bachelor", r"\b(?:bachelor(?:'s|’s)?|B\.?Sc\.?|B\.?Eng\.?|B\.?A\.)\b"),
    )
    if degree is None:
        for label, pattern in degrees:
            if re.search(pattern, resume, flags=re.I):
                degree = label
                break
    years = preferences.years_experience_override
    if years is None:
        matches = re.findall(r"\b(\d{1,2}(?:\.\d+)?)\+?\s+years?\s+(?:of\s+)?(?:(?:professional|relevant|industry|work)\s+)?experience\b", resume, flags=re.I)
        years = max((float(value) for value in matches if float(value) <= 60), default=None)
    profile = CandidateProfile(degree=degree, years_experience=years, skills=skills, preferences=preferences)
    # This cache is a redacted audit of the actual profile used, not a copy of the resume or YAML.
    atomic_write(output, profile.model_dump_json(indent=2, exclude={
        "preferences": {"preferred_skills", "target_intakes", "target_countries"},
    }) + "\n")
    return profile
