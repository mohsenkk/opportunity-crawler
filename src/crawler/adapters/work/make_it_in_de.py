import base64
import json
import re
from collections.abc import AsyncIterator
from urllib.parse import quote, urlencode

import httpx

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, clean
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import WorkFacts

_PUBLIC_BA = "https://www.arbeitsagentur.de/jobsuche/suche"
_SEARCH = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobs"
_DETAIL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/"
_BA = "https://www.arbeitsagentur.de/jobsuche/jobdetail/"
_HEADERS = {"X-API-Key": "jobboerse-jobsuche", "Accept": "application/json"}


class MakeItInGermany(BasePortalAdapter):
    name = "make_it_in_de"
    kind = "work"
    country = "DE"
    start_url = _SEARCH
    additional_hosts = frozenset({"www.make-it-in-germany.com", "www.arbeitsagentur.de"})
    detail_pattern = r"/(?:jobsuche/jobdetail|job-listings/job)/(?P<id>[A-Za-z0-9_.-]+)/?$"
    page_param = "page"
    query_param = "was"

    def search_url(self, query: str, page: int) -> str:
        url = super().search_url(query, page)
        size = min(self.settings.max_records, 25)
        return f"{url}&size={size}" if "size" not in self.settings.filters else url

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        seen: set[str] = set()
        try:
            for query in self.settings.queries:
                for index in range(1, self.settings.max_pages + 1):
                    page = await http.get(self.search_url(query, index), self.hosts, headers=_HEADERS)
                    listings, _ = self.parse_search(page)
                    if not listings or all(item.record_id in seen for item in listings):
                        break
                    for listing in listings:
                        if listing.record_id in seen:
                            continue
                        seen.add(listing.record_id)
                        yield listing
                        if len(seen) == self.settings.max_records:
                            return
        except (httpx.HTTPStatusError, FetchError) as error:
            if seen or (isinstance(error, httpx.HTTPStatusError)
                        and error.response.status_code not in {401, 403, 404, 410}):
                raise
            # BA also publishes a separate, server-rendered public job exchange.
            # It is a broader source, not a sponsorship or international-eligibility signal.
            for query in self.settings.queries:
                options = {**self.settings.filters, "angebotsart": "1", "was": query}
                for index in range(1, self.settings.max_pages + 1):
                    options["page"] = str(index)
                    page = await http.get(_PUBLIC_BA + "?" + urlencode(options), self.hosts)
                    listings, _ = super().parse_search(page)
                    if not listings and index == 1:
                        if b"keine stellenangebote" not in page.content.lower():
                            raise FetchError("BA public search did not return recognizable listing links") from None
                    if not listings or all(item.record_id in seen for item in listings):
                        break
                    for listing in listings:
                        if listing.record_id in seen:
                            continue
                        seen.add(listing.record_id)
                        yield listing
                        if len(seen) == self.settings.max_records:
                            return

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        payload = json.loads(page.content)
        if not isinstance(payload, dict) or not isinstance(payload.get("stellenangebote"), list):
            raise FetchError("unrecognized BA job search response")
        results = []
        for record in payload["stellenangebote"]:
            if not isinstance(record, dict):
                continue
            ref = record.get("refnr")
            if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{3,100}", ref):
                continue
            encoded = base64.urlsafe_b64encode(ref.encode()).decode().rstrip("=")
            place = as_dict(record.get("arbeitsort"))
            results.append(Listing(
                ref, _BA + quote(ref), clean(record.get("titel")) or "",
                clean(record.get("arbeitgeber"), 250), clean(place.get("ort"), 250),
                _DETAIL + encoded, record,
            ))
        return results, None

    async def download_detail(self, http: PortalHTTP, listing: Listing) -> Page:
        if listing.fetch_url is None:
            return await super().download_detail(http, listing)
        try:
            return await http.get(listing.fetch_url, self.hosts, headers=_HEADERS)
        except httpx.HTTPStatusError as error:
            if error.response.status_code not in {401, 403, 404, 410}:
                raise
            return await http.get(listing.url, self.hosts)

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        if "json" not in page.content_type:
            return super().parse_structured(page, listing)
        value = json.loads(page.content)
        data = as_dict(value)
        if isinstance(data.get("stellenangebot"), dict):
            data = data["stellenangebot"]
        content = clean(data.get("stellenbeschreibung") or data.get("beschreibung"), 24000)
        if not content:
            raise FetchError("BA job description missing")
        place = as_dict(data.get("arbeitsort"))
        facts = WorkFacts(
            title=clean(data.get("titel")) or listing.title,
            organization=clean(data.get("arbeitgeber"), 250) or listing.organization,
            location=clean(place.get("ort"), 250) or listing.location, description=content[:3000],
            employment_type=clean(data.get("arbeitszeitmodelle") or data.get("befristung"), 125),
            deadline=clean(data.get("bewerbungsfrist") or data.get("angebotsende"), 40),
        )
        url = browser_url(listing.url, data.get("bewerbungUrl") or data.get("externeUrl"))
        return ParsedDetail(facts, content, url)
