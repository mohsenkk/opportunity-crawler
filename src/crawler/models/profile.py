from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Degree = Literal["bachelor", "master", "doctorate"]
NEUTRAL_SKILLS = (
    "Python", "R", "SQL", "Excel", "Power BI", "Tableau", "machine learning",
    "deep learning", "data science", "data analysis", "statistics", "econometrics",
    "natural language processing", "computer vision", "PyTorch", "TensorFlow",
    "scikit-learn", "pandas", "Spark", "AWS", "Azure", "GCP", "Docker", "Kubernetes",
    "Git", "Java", "JavaScript", "TypeScript", "C++", "software engineering",
    "project management", "research", "data engineering", "ETL", "Linux",
    "accounting", "finance", "marketing", "nursing", "mechanical engineering",
    "civil engineering", "electrical engineering", "chemistry", "biology",
    "economics", "psychology", "public health", "supply chain", "UX design",
)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    target_intakes: list[str] = Field(default_factory=list)
    target_countries: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    annual_tuition_budget: dict[str, float] = Field(default_factory=dict)
    ielts_current: float | None = Field(default=None, ge=0, le=9)
    ielts_target: float | None = Field(default=None, ge=0, le=9)
    requires_sponsorship: bool = False
    requires_family_route: bool = False
    degree_override: Degree | None = None
    years_experience_override: float | None = Field(default=None, ge=0, le=60)

    @field_validator("annual_tuition_budget")
    @classmethod
    def validate_budget(cls, value: dict[str, float]) -> dict[str, float]:
        if any(len(code) != 3 or not code.isascii() or not code.isalpha()
               or code != code.upper() or amount < 0 for code, amount in value.items()):
            raise ValueError("use uppercase three-letter currency codes and nonnegative budgets")
        return value


class CandidateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    degree: Degree | None = None
    years_experience: float | None = Field(default=None, ge=0, le=60)
    skills: list[str] = Field(default_factory=list)
    preferences: Preferences

    def gateway_summary(self) -> dict:
        # Never pass free-form text, preference strings, identifiers, or resume excerpts.
        return {
            "degree": self.degree,
            "years_experience": self.years_experience,
            "skills": [skill for skill in NEUTRAL_SKILLS if skill in self.skills],
            "ielts_current": self.preferences.ielts_current,
            "ielts_target": self.preferences.ielts_target,
            "requires_sponsorship": self.preferences.requires_sponsorship,
            "requires_family_route": self.preferences.requires_family_route,
        }
