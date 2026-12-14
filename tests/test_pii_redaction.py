from crawler.models.profile import CandidateProfile, Preferences
from crawler.profile.builder import build_profile
from crawler.profile.parser import redact_pii


def test_redaction_and_safe_gateway_projection(tmp_path):
    resume = """# Jane Example
Email: jane@example.org
Phone: +1 (202) 555-0173
Address: 20 Example Street
Passport: A12345678
ID number: 1234512345
Date of birth: 1990-04-21
BSc Mathematics
6 years of professional experience
Python, SQL, machine learning
"""
    private = ("Jane Example", "jane@example.org", "555-0173", "Example Street",
               "A12345678", "1234512345", "1990-04-21")
    for value in private:
        assert value not in redact_pii(resume)
    path = tmp_path / "resume.md"
    path.write_text(resume, encoding="utf-8")
    output = tmp_path / "profile.json"
    prefs = Preferences(preferred_skills=["jane@example.org"])
    profile = build_profile(path, prefs, output)
    assert profile.degree == "bachelor"
    assert profile.years_experience == 6
    assert profile.gateway_summary()["skills"] == ["Python", "SQL", "machine learning"]
    assert all(value not in output.read_text(encoding="utf-8") for value in private)
    altered = CandidateProfile(skills=["Python", "jane@example.org"], preferences=prefs)
    assert altered.gateway_summary()["skills"] == ["Python"]
