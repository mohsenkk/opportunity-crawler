import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from crawler.adapters.academic.daad_de import DAAD
from crawler.config import PortalSettings
from crawler.http import Page

FIXTURES = Path(__file__).parent / "fixtures"


def test_daad_facts_and_distinct_intakes():
    adapter = DAAD(PortalSettings(max_records=5))
    url = adapter.search_url("math", 1)
    assert parse_qs(urlsplit(url).query)["degree[]"] == ["2"]
    records, _ = adapter.parse_search(Page(url, (FIXTURES / "daad-search.json").read_bytes(),
                                           "application/json"))
    assert [record.record_id for record in records] == ["4770"]
    detail = adapter.parse_structured(Page(records[0].url, (FIXTURES / "daad-detail.html").read_bytes(),
                                           "text/html"), records[0])
    assert detail.facts.tuition_amount == 0
    assert detail.facts.ielts_minimum == 6.5
    assert detail.facts.degree_required == "bachelor"
    assert [item.deadline for item in detail.facts.intakes] == ["2027-07-15", None]
    assert detail.application_url == "https://example.edu/apply/math"
    assert "Navigation not part" not in detail.text


def test_daad_degree_selection_survives_pagination():
    adapter = DAAD(PortalSettings(max_records=5, program_levels=["bachelor", "master"]))
    url = adapter.search_url("math", 1)
    payload = json.loads((FIXTURES / "daad-search.json").read_bytes())
    payload["numResults"] = 3
    records, next_url = adapter.parse_search(Page(url, json.dumps(payload).encode(), "application/json"))
    assert [item.record_id for item in records] == ["4770", "4771"]
    assert next_url is not None
    params = parse_qs(urlsplit(next_url).query)
    assert params["degree[]"] == ["1", "2"] and params["offset"] == ["2"]
    bachelor = (FIXTURES / "daad-detail.html").read_bytes().replace(b"Master of Science", b"Bachelor of Science")
    assert adapter.parse_structured(Page(records[1].url, bachelor, "text/html"), records[1]).facts.program_level == "bachelor"
