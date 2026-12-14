from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from crawler.adapters.work.jobbank_ca import JobBank
from crawler.adapters.work.make_it_in_de import MakeItInGermany
from crawler.config import PortalSettings
from crawler.http import Page

FIXTURES = Path(__file__).parent / "fixtures"


def test_jobbank_foreign_candidate_is_not_visa_sponsorship():
    adapter = JobBank(PortalSettings(filters={"fglo": "0"}))
    url = adapter.search_url("data", 1)
    assert parse_qs(urlsplit(url).query)["fglo"] == ["1"]
    items, next_url = adapter.parse_search(Page(url, (FIXTURES / "jobbank-search.html").read_bytes(), "text/html"))
    assert items[0].url == "https://www.jobbank.gc.ca/jobsearch/jobposting/12345"
    assert next_url and "page=2" in next_url
    detail = adapter.parse_structured(Page(items[0].url, (FIXTURES / "jobbank-detail.html").read_bytes(),
                                           "text/html"), items[0])
    assert detail.facts.international_eligible == "yes"
    assert detail.facts.sponsorship == "unknown"
    assert detail.facts.salary_currency == "CAD"
    assert detail.facts.salary_period == "hour"
    assert detail.facts.deadline == "2027-01-31"


def test_ba_search_and_detail():
    adapter = MakeItInGermany(PortalSettings())
    listing, = adapter.parse_search(Page(adapter.start_url, (FIXTURES / "ba-search.json").read_bytes(),
                                         "application/json"))[0]
    assert listing.url.endswith("/10000-12345-S")
    assert listing.fetch_url and "/jobdetails/" in listing.fetch_url
    result = adapter.parse_structured(Page(listing.fetch_url, (FIXTURES / "ba-detail.json").read_bytes(),
                                          "application/json"), listing)
    assert result.facts.organization == "Sample GmbH"
    assert result.facts.sponsorship == "unknown"
    assert result.application_url == "https://example.org/careers/12345"
