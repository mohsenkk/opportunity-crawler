from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail
from crawler.http import FetchError, Page
from crawler.models.extraction import WorkFacts


class GovUKJobs(BasePortalAdapter):
    name = "govuk_jobs"
    kind = "work"
    country = "GB"
    start_url = "https://findajob.dwp.gov.uk/search?loc=86383"
    detail_pattern = r"/details/(?P<id>\d+)/?$"
    query_param = "q"
    page_param = "page"
    reject_empty_shell = True
    content_selector = "main, #main, article"

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        parsed = super().parse_structured(page, listing)
        if not isinstance(parsed.facts, WorkFacts) or (not parsed.facts.description and not parsed.text):
            raise FetchError("Find a Job posting content not found")
        return parsed
