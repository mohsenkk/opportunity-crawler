import json
import re
from urllib.parse import urlencode

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, clean
from crawler.http import FetchError, Page
from crawler.models.extraction import Signal, WorkFacts

_HOME = "https://jobsireland.ie"
_API = _HOME + "/api/jobs"


class JobsIreland(BasePortalAdapter):
    name = "jobs_ie"
    kind = "work"
    country = "IE"
    start_url = _API
    detail_pattern = r"/search-jobs/description\?.*\bjobId=(?P<id>[0-9a-f]{32})"
    query_param = "positionTitle"
    page_param = "offset"

    def search_url(self, query: str, page: int) -> str:
        limit = min(50, self.settings.max_records * 2)
        params = {**self.settings.filters, "limit": str(limit), "offset": str((page - 1) * limit)}
        if query:
            params["positionTitle"] = query
        return _API + "?" + urlencode(params)

    def matches_query(self, item: Listing, query: str) -> bool:
        # Keep title matching as a guard for API deployments that ignore search parameters.
        title = item.title.casefold()
        return all(word in title for word in query.casefold().split())

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        payload = as_dict(json.loads(page.content))
        if not isinstance(payload.get("data"), list):
            raise FetchError("unrecognized JobsIreland vacancy search results")
        items = []
        for record in payload["data"]:
            record = as_dict(record)
            identifier = record.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", identifier):
                continue
            items.append(Listing(
                identifier, _HOME + "/search-jobs/description?jobId=" + identifier,
                clean(record.get("positionTitle")) or "",
                clean(record.get("companyName"), 250) if not record.get("hideCompanyInformation") else None,
                clean(as_dict(record.get("location")).get("CITY"), 250), _API + "/" + identifier, record,
            ))
        return items, None

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        data = as_dict(json.loads(page.content))
        if data.get("active") is False:
            raise FetchError("JobsIreland vacancy is inactive")
        description = clean(data.get("jobDescription") or data.get("positionDescription") or
                            data.get("description") or as_dict(data.get("extended")).get("jobDescription"), 24000)
        if not description:
            raise FetchError("JobsIreland vacancy description missing")
        eligible: Signal = "yes" if data.get("openForForeignerAndExpatriate") is True else "unknown"
        site = as_dict(data.get("locationType")).get("name")
        facts = WorkFacts(
            title=clean(data.get("positionTitle")) or listing.title,
            organization=(clean(data.get("companyName"), 250) or listing.organization)
            if not data.get("hideCompanyInformation") else None,
            location=clean(as_dict(data.get("location")).get("CITY"), 250) or listing.location,
            description=description[:3000], employment_type=clean(as_dict(data.get("employmentType")).get("name"), 125),
            deadline=clean(data.get("expiration") or data.get("dateClosed") or data.get("closingDate"), 50),
            international_eligible=eligible, remote="yes" if site == "Remote" else "no" if site == "On-site" else "unknown",
        )
        return ParsedDetail(facts, description, browser_url(listing.url, data.get("applicationUrl")))
