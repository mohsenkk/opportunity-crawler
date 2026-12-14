from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from crawler.models.profile import Degree

Signal = Literal["yes", "no", "unknown"]
EvidenceField = Literal[
    "title", "organization", "location", "description", "language", "degree_required",
    "ielts_minimum", "tuition", "intakes", "deadline", "employment_type", "remote",
    "salary", "skills", "min_years_experience", "sponsorship", "international_eligible",
    "family_route", "application_open_date", "application_fee", "program_level",
]


class FactModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Evidence(FactModel):
    field: EvidenceField
    quote: str = Field(min_length=8, max_length=400)
    source_url: str | None = None


class Intake(FactModel):
    name: str = Field(min_length=2, max_length=100)
    start_date: str | None = None
    deadline: str | None = None
    application_open_date: str | None = None


class Facts(FactModel):
    title: str | None = Field(default=None, max_length=300)
    organization: str | None = Field(default=None, max_length=250)
    location: str | None = Field(default=None, max_length=250)
    description: str | None = Field(default=None, max_length=3000)
    deadline: str | None = None
    application_open_date: str | None = None
    skills: list[str] = Field(default_factory=list, max_length=30)
    international_eligible: Signal = "unknown"
    family_route: Signal = "unknown"
    evidence: list[Evidence] = Field(default_factory=list, max_length=40)


class AcademicFacts(Facts):
    program_level: Degree | None = None
    application_fee_eur: float | None = Field(default=None, ge=0)
    language: str | None = Field(default=None, max_length=125)
    degree_required: Degree | None = None
    ielts_minimum: float | None = Field(default=None, ge=0, le=9)
    tuition_amount: float | None = Field(default=None, ge=0)
    tuition_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    tuition_period: Literal["annual", "semester", "total", "unknown"] = "unknown"
    intakes: list[Intake] = Field(default_factory=list, max_length=20)


class WorkFacts(Facts):
    employment_type: str | None = Field(default=None, max_length=125)
    remote: Signal = "unknown"
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    salary_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    salary_period: Literal["hour", "day", "week", "month", "annual", "unknown"] = "unknown"
    min_years_experience: float | None = Field(default=None, ge=0, le=60)
    sponsorship: Signal = "unknown"


class RubricDimension(FactModel):
    score: Literal[1, 2, 3, 4, 5]
    rationale: str = Field(min_length=1, max_length=240)


class Rubric(FactModel):
    subject_fit: RubricDimension
    preparation: RubricDimension
    goals_fit: RubricDimension
