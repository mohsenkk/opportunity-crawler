from dataclasses import dataclass
from datetime import date

from crawler.models.extraction import AcademicFacts, Rubric, WorkFacts
from crawler.models.opportunity import BudgetStatus, Eligibility
from crawler.models.profile import CandidateProfile

_DEGREES = {"bachelor": 1, "master": 2, "doctorate": 3}


@dataclass(frozen=True)
class Score:
    points: int
    eligibility: Eligibility
    budget_status: BudgetStatus
    rationale: list[str]


def score_opportunity(
    facts: AcademicFacts | WorkFacts, candidate: CandidateProfile, rubric: Rubric | None,
    country: str, intake: str | None, deadline: date | None, today: date,
) -> Score:
    preferences = candidate.preferences
    known = {value.casefold() for value in candidate.skills}
    requested = {value.casefold() for value in facts.skills}
    matched = known & requested
    skill_points = round(45 * len(matched) / len(requested)) if requested else 15
    dimensions = (rubric.subject_fit, rubric.preparation, rubric.goals_fit) if rubric else ()
    rubric_points = sum((entry.score - 1) * weight / 4
                        for entry, weight in zip(dimensions, (15, 12, 8), strict=False)) if rubric else 17.5
    reasons = [f"Skills: {len(matched)} of {len(requested)} documented skills match"
               if requested else "No required skill list documented"]
    reasons.extend(f"Rubric {name}: {item.score}/5 — {item.rationale}"
                   for name, item in zip(("subject", "preparation", "goals"), dimensions, strict=False))
    if not rubric:
        reasons.append("Rubric not available; used neutral baseline")
    goals = 20
    if preferences.target_countries and country.casefold() not in {
        name.casefold() for name in preferences.target_countries
    }:
        goals -= 8
        reasons.append("Outside the preferred countries")
    preferred = {value.casefold() for value in preferences.preferred_skills}
    if preferred and not (preferred & requested):
        goals -= 4
        reasons.append("No preferred skills documented")
    hard: list[str] = []
    conditional: list[str] = []
    unknown: list[str] = []
    checked = 0
    budget: BudgetStatus = "not_applicable"
    if deadline and deadline < today:
        hard.append("Application deadline has passed")
    if facts.international_eligible == "yes":
        checked += 1
    elif facts.international_eligible == "no" and preferences.requires_sponsorship:
        hard.append("Posting excludes candidates who need work authorization or are applying internationally")
    elif facts.international_eligible == "no":
        conditional.append("Posting restricts eligibility; verify the candidate's existing authorization or status")
    else:
        unknown.append("International applicant eligibility not confirmed")
    if preferences.requires_family_route:
        if facts.family_route == "no":
            hard.append("Required family route explicitly unavailable")
        elif facts.family_route == "yes":
            checked += 1
        else:
            unknown.append("Required family route not confirmed")
    if isinstance(facts, AcademicFacts):
        budget = "unknown"
        if preferences.target_intakes and (not intake or intake.casefold() not in {
            value.casefold() for value in preferences.target_intakes
        }):
            goals -= 8
            reasons.append("Intake is unknown or outside the preferred intakes")
        allowed = preferences.annual_tuition_budget.get(facts.tuition_currency or "")
        if allowed is not None and facts.tuition_amount is not None:
            if facts.tuition_amount == 0 or facts.tuition_period == "annual":
                budget = "within_budget" if facts.tuition_amount <= allowed else "over_budget"
        if budget == "over_budget":
            conditional.append("Documented annual tuition exceeds the configured budget")
        elif budget == "unknown" and preferences.annual_tuition_budget:
            unknown.append("No directly comparable annual tuition in a budgeted currency")
        if facts.degree_required:
            if not candidate.degree:
                unknown.append("Candidate degree could not be verified")
            elif _DEGREES[candidate.degree] < _DEGREES[facts.degree_required]:
                hard.append("Candidate degree is below the documented minimum")
            else:
                checked += 1
        if facts.ielts_minimum is not None:
            current, target = preferences.ielts_current, preferences.ielts_target
            if current is not None and current >= facts.ielts_minimum:
                checked += 1
            elif target is not None and target >= facts.ielts_minimum:
                conditional.append("IELTS requirement would be met only if the target score is achieved")
            elif current is None:
                unknown.append("Current IELTS score is unknown")
            else:
                conditional.append("Current IELTS score is below the published minimum; check exemptions or other tests")
    else:
        if preferences.requires_sponsorship:
            if facts.sponsorship == "no":
                hard.append("Posting explicitly does not offer required sponsorship")
            elif facts.sponsorship == "yes":
                checked += 1
            else:
                unknown.append("Required job-specific sponsorship not confirmed")
        if facts.min_years_experience is not None:
            if candidate.years_experience is None:
                unknown.append("Candidate years of experience are unknown")
            elif candidate.years_experience < facts.min_years_experience:
                conditional.append("Candidate years of experience are below the documented minimum")
            else:
                checked += 1
    eligibility: Eligibility = ("ineligible" if hard else "conditional" if conditional
                                else "unknown" if unknown or not checked else "eligible")
    cap = {"ineligible": 20, "conditional": 65, "unknown": 85, "eligible": 100}[eligibility]
    points = max(0, min(cap, round(skill_points + rubric_points + goals)))
    return Score(points, eligibility, budget, reasons + hard + conditional + unknown)
