from pathlib import Path

import pytest

from crawler.adapters.academic.educanada_ca import EduCanada
from crawler.adapters.academic.univ_admissions_se import UniversityAdmissions
from crawler.adapters.work.work_in_fi import WorkInFinland
from crawler.config import PortalSettings
from crawler.http import Page

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(("adapter_cls", "fixture", "mime", "expected"), [
    (EduCanada, "educanada-results.html", "text/html", "Data Science (Professional Master of Science)"),
    (WorkInFinland, "work-in-finland-jobs.json", "application/json", "Data Scientist"),
    (UniversityAdmissions, "university-admissions-search.json", "application/json",
     "Master’s Programme in Data Science"),
])
async def test_official_summaries_do_not_fetch_external_links(adapter_cls, fixture, mime, expected):
    adapter = adapter_cls(PortalSettings())
    page = Page(adapter.start_url, (FIXTURES / fixture).read_bytes(), mime)
    listings, _ = adapter.parse_search(page)
    listing, = listings
    payload = await adapter.download_detail(None, listing)
    detail = adapter.parse_structured(payload, listing)
    assert detail.facts.title == expected
    assert detail.text
    if isinstance(adapter, UniversityAdmissions):
        assert detail.facts.tuition_period == "total"
        assert detail.facts.intakes[0].name == "Autumn 2027"
    elif isinstance(adapter, WorkInFinland):
        assert detail.facts.deadline == "2027-01-10T18:00:00Z"
        assert detail.facts.sponsorship == "unknown"
