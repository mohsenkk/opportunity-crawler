import re

from bs4 import BeautifulSoup, Tag

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, browser_url, clean, number
from crawler.http import FetchError, Page
from crawler.models.extraction import Evidence, Signal, WorkFacts


def rdf(scope: BeautifulSoup | Tag, label: str, limit: int = 300) -> str | None:
    element = scope.select_one(f'[property~="{label}" i]')
    return clean(element.get("content") or element.get("datetime") or element.get_text(" ", strip=True),
                 limit) if element else None


class JobBank(BasePortalAdapter):
    name = "jobbank_ca"
    kind = "work"
    country = "CA"
    start_url = "https://www.jobbank.gc.ca/jobsearch/jobsearch?fglo=1&sort=M"
    detail_pattern = r"/jobsearch/jobposting(?:tfw)?/(?P<id>\d+)/?$"
    query_param = "term"
    page_param = "page"
    content_selector = ".job-posting-details-body, [typeof=JobPosting], main"

    def search_url(self, query: str, page: int) -> str:
        # fglo=1 is Job Bank's filter for postings open to international candidates.
        url = super().search_url(query, page)
        return re.sub(r"([?&])fglo=[^&]*", r"\g<1>fglo=1", url)

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        soup = BeautifulSoup(page.content, "lxml")
        scope = soup.select_one(".job-posting-details-body") or soup.select_one("[typeof=JobPosting]") or soup
        title = rdf(scope, "title")
        fallback = super().parse_structured(page, listing)
        native = fallback.facts
        if not isinstance(native, WorkFacts):
            raise AssertionError("Job Bank produces work facts")
        if title is None and not native.description:
            raise FetchError("Job Bank posting details not found; the ad may be closed")
        employer = scope.select_one('[property="hiringOrganization"]')
        salary = scope.select_one('[property="baseSalary"]')
        location = ", ".join(filter(None, (rdf(scope, "addressLocality"), rdf(scope, "addressRegion"))))
        scope_text = " ".join(scope.stripped_strings)
        eligibility: Signal = "unknown"
        evidence = []
        positive = re.search(r"other candidates[,]? with or without a valid Canadian work permit", scope_text, re.I)
        negative = re.search(r"do not apply if you are not authorized to work in Canada", scope_text, re.I)
        if bool(positive) != bool(negative):
            match = positive or negative
            if match:
                eligibility = "yes" if positive else "no"
                evidence.append(Evidence(field="international_eligible", quote=match[0]))
        currency = rdf(salary, "currency") if salary else native.salary_currency
        unit = (rdf(salary, "unitText") or "").casefold() if salary else ""
        period = {"hourly": "hour", "hour": "hour", "daily": "day", "weekly": "week",
                  "monthly": "month", "annually": "annual", "yearly": "annual", "year": "annual"}.get(unit)
        deadline = rdf(soup, "validThrough")
        deadline_match = re.search(r"\b\d{4}-\d{2}-\d{2}\b", deadline or "")
        facts = WorkFacts(
            title=title or native.title, organization=(rdf(employer, "name", 250) if employer else native.organization),
            location=location or native.location, description=rdf(scope, "description", 3000) or native.description,
            deadline=deadline_match[0] if deadline_match else native.deadline,
            salary_min=number(rdf(salary, "minValue")) if salary else native.salary_min,
            salary_max=number(rdf(salary, "maxValue")) if salary else native.salary_max,
            salary_currency=currency if currency and re.fullmatch(r"[A-Z]{3}", currency) else None,
            salary_period=period or native.salary_period,
            employment_type=rdf(scope, "employmentType", 125) or native.employment_type,
            remote=native.remote, international_eligible=eligibility, evidence=evidence,
        )
        link = soup.select_one('#applynow a[href^="https://"], a[rel="apply"][href]')
        return ParsedDetail(facts, fallback.text or scope_text, browser_url(page.url, link.get("href"))
                            if link else fallback.application_url)
