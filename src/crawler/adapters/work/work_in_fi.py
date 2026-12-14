import json
from collections.abc import AsyncIterator

import httpx
from bs4 import BeautifulSoup

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, clean
from crawler.db import digest
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import WorkFacts

_PUBLIC = "https://www.workinfinland.com/en/open-jobs/"


class WorkInFinland(BasePortalAdapter):
    name = "work_in_fi"
    kind = "work"
    country = "FI"
    start_url = "https://www.workinfinland.com/api/jobs/?limit=12"
    detail_pattern = r"/en/open-jobs/"
    query_param = "query"
    page_param = "page"
    browser_only_when_empty = True

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        seen: set[str] = set()
        try:
            async for listing in super().discover(http):
                seen.add(listing.record_id)
                yield listing
            return
        except httpx.HTTPStatusError as error:
            if seen or error.response.status_code not in {404, 410}:
                raise
        # The public listing UI can outlive an API route change. Only render
        # that public page if the JSON route is gone, never on a block or outage.
        page = await http.get(_PUBLIC, self.hosts)
        listings = self.html_listings(page)
        if not listings and self.settings.browser:
            page = await self.render(http, _PUBLIC, '[data-testid="job-list"] a[href]')
            listings = self.html_listings(page)
        if not listings:
            raise FetchError("Work in Finland API unavailable and no public job cards found")
        count = 0
        for record in listings:
            if not all(record.metadata.get(key) for key in ("title", "externalUrl")):
                continue
            if record.record_id in seen:
                continue
            seen.add(record.record_id)
            title = record.title.casefold()
            if any(all(term in title for term in query.casefold().split()) for query in self.settings.queries):
                yield record
                count += 1
                if count >= self.settings.max_records:
                    return

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        result = as_dict(json.loads(page.content))
        if not isinstance(result.get("jobs"), list):
            raise FetchError("unrecognized Work in Finland vacancy response")
        records = []
        for record in result["jobs"]:
            record = as_dict(record)
            url = browser_url(_PUBLIC, record.get("externalUrl"))
            title = clean(record.get("title"))
            employer = as_dict(record.get("employer"))
            if title and url:
                records.append(Listing(digest(url)[:24], url, title, clean(employer.get("name"), 250),
                                       clean(employer.get("city"), 250), metadata=record))
        return records, None

    @staticmethod
    def html_listings(page: Page) -> list[Listing]:
        soup = BeautifulSoup(page.content, "lxml")
        records = []
        for link in soup.select('[data-testid="job-list"] a[href]'):
            card = link.find_parent(["article", "li"])
            title = card.select_one("h2, h3, h4") if card else None
            url = browser_url(page.url, link.get("href"))
            if title and url:
                label = title.get_text(" ", strip=True)
                records.append(Listing(digest(url)[:24], url, label[:300],
                                       metadata={"title": label, "externalUrl": url}))
        return records

    async def download_detail(self, http: PortalHTTP, listing: Listing) -> Page:
        # The public feed provides a summary and a link out to the full ad.
        # Avoid crawling arbitrary third-party sites from the feed.
        return Page(_PUBLIC, json.dumps(listing.metadata, ensure_ascii=False).encode(), "application/json")

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        record = as_dict(json.loads(page.content))
        content = clean(record.get("description"), 24000)
        title = clean(record.get("title")) or listing.title
        text = "\n".join(field for field in (title, listing.organization, listing.location, content) if field)
        return ParsedDetail(WorkFacts(
            title=title, description=content[:3000] if content else None, organization=listing.organization,
            location=listing.location, deadline=clean(record.get("expireDate"), 50),
        ), text)
