from datetime import date

from crawler.models.extraction import AcademicFacts, Rubric, RubricDimension, WorkFacts
from crawler.models.profile import CandidateProfile, Preferences
from crawler.scoring.engine import score_opportunity
from crawler.scoring.sponsors import SponsorRegisters


def test_confirmed_annual_tuition_and_ielts_target():
    candidate = CandidateProfile(degree="bachelor", skills=["Python"], preferences=Preferences(
        ielts_current=6, ielts_target=7, annual_tuition_budget={"EUR": 12000},
    ))
    facts = AcademicFacts(ielts_minimum=6.5, skills=["python"], degree_required="bachelor",
                          international_eligible="yes", tuition_amount=13000,
                          tuition_currency="EUR", tuition_period="annual")
    result = score_opportunity(facts, candidate, None, "DE", "Autumn 2027", None, date(2026, 12, 31))
    assert result.eligibility == "conditional"
    assert result.budget_status == "over_budget"
    assert result.points <= 65
    result = score_opportunity(facts.model_copy(update={"tuition_period": "semester"}), candidate,
                               None, "DE", None, None, date(2026, 12, 31))
    assert result.budget_status == "unknown"


def test_deterministic_score_and_explicit_gate():
    candidate = CandidateProfile(skills=["SQL"], preferences=Preferences(requires_sponsorship=True))
    facts = WorkFacts(skills=["SQL"], sponsorship="yes", international_eligible="yes")
    excellent = RubricDimension(score=5, rationale="Explicit match")
    rubric = Rubric(subject_fit=excellent, preparation=excellent, goals_fit=excellent)
    end = date(2027, 1, 1)
    assert score_opportunity(facts, candidate, rubric, "CA", None, end, end).points == 100
    blocked = score_opportunity(facts.model_copy(update={"sponsorship": "no"}), candidate, rubric,
                                "CA", None, end, end)
    assert blocked.eligibility == "ineligible"
    assert blocked.points == 20


def test_optional_sponsor_register_does_not_confirm_job_sponsorship(tmp_path):
    (tmp_path / "nl_sponsors.csv").write_text("name\nExample Robotics B.V.\n", encoding="utf-8")
    register = SponsorRegisters(tmp_path)
    assert register.lookup("NL", "Example Robotics").status == "licensed_match"
    assert register.lookup("NL", "Example Robotic").status == "possible_match"
    assert register.lookup("GB", "Example Robotics").status == "not_checked"
