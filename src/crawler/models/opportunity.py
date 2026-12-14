from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from crawler.models.extraction import Evidence, Signal
from crawler.models.profile import Degree

Kind = Literal["academic", "work"]
Eligibility = Literal["eligible", "ineligible", "conditional", "unknown"]
BudgetStatus = Literal["within_budget", "over_budget", "unknown", "not_applicable"]
SponsorMatch = Literal["licensed_match", "possible_match", "no_match", "not_checked"]


class UnifiedOpportunity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    opportunity_id: str
    opportunity_type: Kind
    title: str = Field(min_length=1)
    organization: str | None = None
    country: str
    location: str | None = None
    source_name: str
    source_record_id: str
    source_url: HttpUrl
    application_url: HttpUrl | None = None
    description: str | None = None
    intake: str | None = None
    start_date: date | None = None
    application_deadline: date | None = None
    application_status: Literal["not_applied"] = "not_applied"
    program_level: Degree | None = None
    teaching_language: str | None = None
    degree_required: Degree | None = None
    ielts_minimum: float | None = None
    tuition_amount: float | None = None
    tuition_currency: str | None = None
    tuition_period: str | None = None
    employment_type: str | None = None
    remote: Signal = "unknown"
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    min_years_experience: float | None = None
    skills: list[str] = Field(default_factory=list)
    international_eligible: Signal = "unknown"
    sponsorship: Signal = "unknown"
    sponsor_register_match: SponsorMatch = "not_checked"
    sponsor_register_name: str | None = None
    family_route: Signal = "unknown"
    score: int = Field(ge=0, le=100)
    eligibility: Eligibility
    budget_status: BudgetStatus
    score_rationale: list[str]
    evidence: list[Evidence] = Field(default_factory=list)
    first_seen_at: datetime
    last_seen_at: datetime
    application_open_date: date | None = None
    application_fee_eur: float | None = None
    university_url: HttpUrl | None = None
    university_check_status: Literal["not_checked", "not_linked", "unavailable", "unverified", "checked"] | None = None
    university_verified_fields: list[str] = Field(default_factory=list)
    university_conflicts: list[str] = Field(default_factory=list)
    requirements_pdf_urls: list[HttpUrl] = Field(default_factory=list)
    requirements_pdf_status: Literal["not_linked", "read", "partial", "unavailable"] | None = None
    requirements_match_percent: int | None = Field(default=None, ge=0, le=100)
    transcript_compatibility: Literal["compatible", "partial", "not_compatible", "unknown"] | None = None
    compatibility_notes: list[str] = Field(default_factory=list)
    original_description: str | None = None
    description_translation_status: Literal["translated", "unchanged", "unavailable"] | None = None
