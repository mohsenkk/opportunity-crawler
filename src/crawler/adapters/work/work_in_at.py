import json
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from urllib.parse import urlencode, urlsplit

from markdownify import markdownify

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, clean, json_objects
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import WorkFacts

_PUBLIC = "https://www.workinaustria.com"
_API = "https://api.workinaustria.com"


class WorkInAustria(BasePortalAdapter):
    name = "work_in_at"
    kind = "work"
    country = "AT"
    start_url = (_API + "/en/employees/jobs?tx_solr%5Baction%5D=results&tx_solr%5Bcontroller%5D=Search"
                 "&tx_solr%5Bcuid%5D=38224&type=7383&tx_solr%5BresultsPerPage%5D=25")
    additional_hosts = frozenset({"www.workinaustria.com"})
    detail_pattern = r"/en/employees/jobs/jobdetail/(?P<id>\d+)/[^/?]+/?$"
    query_param = "tx_solr[q]"
    page_param = "tx_solr[page]"

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        try:
            await http.permission(self.start_url, self.hosts)
        except FetchError:
            # The public site embeds direct posting links in its own server response.
            # If the separate API host disallows crawling, only use those public links.
            seen: set[str] = set()
            count = 0
            for index in range(1, self.settings.max_pages + 1):
                params = urlencode({"tx_solr[page]": index, **self.settings.filters})
                page = await http.get(_PUBLIC + "/en/employees/jobs?" + params, self.hosts)
                embedded = page.content.decode("utf-8", "replace")
                matches = re.findall(r'url:("(?:[^"\\]|\\.)+")', embedded)
                listings = [self.listing(page.url, json.loads(match)) for match in matches
                            if "jobdetail" in match]
                found = False
                for listing in listings:
                    if listing is None or listing.record_id in seen:
                        continue
                    found = True
                    seen.add(listing.record_id)
                    slug = urlsplit(listing.url).path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
                    if any(all(term in slug for term in query.casefold().split()) for query in self.settings.queries):
                        yield replace(listing, title=slug)
                        count += 1
                        if count >= self.settings.max_records:
                            return
                if not found:
                    break
            if not seen:
                raise FetchError("Talent Hub API disallowed and no public HTML listing links found") from None
            return
        async for listing in super().discover(http):
            yield listing

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        result = as_dict(json.loads(page.content))
        if not isinstance(result.get("searchResults"), list):
            raise FetchError("unrecognized Talent Hub Solr results")
        records = []
        for value in result["searchResults"]:
            item = as_dict(value)
            if item.get("type") != "tx_jobs_domain_model_job":
                continue
            listing = self.listing(_PUBLIC, str(item.get("url") or ""), clean(item.get("title")) or "")
            if listing:
                records.append(replace(
                    listing, organization=clean(item.get("businessCompanyName_textS"), 250),
                    location=clean(item.get("businessCity_stringS"), 250),
                    fetch_url=_API + urlsplit(listing.url).path, metadata=item,
                ))
        return records, None

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        if "json" not in page.content_type:
            detail = super().parse_structured(page, listing)
            if not isinstance(detail.facts, WorkFacts) or not detail.facts.description:
                raise FetchError("Talent Hub HTML job description missing")
            return detail
        payload = json.loads(page.content)
        detail = next((as_dict(as_dict(node.get("content")).get("data")) for node in json_objects(payload)
                       if node.get("type") == "jobs_jobdetail"), {})
        description = detail.get("description")
        if not isinstance(description, str) or not description.strip():
            raise FetchError("Talent Hub job description missing")
        summary = detail.get("abstract")
        html = (summary if isinstance(summary, str) else "") + description
        text = markdownify(html, strip=["img", "a"], heading_style="ATX").strip()
        employer = as_dict(detail.get("company") or detail.get("business"))
        facts = WorkFacts(
            title=clean(detail.get("title")) or listing.title,
            organization=listing.organization or clean(employer.get("companyName") or employer.get("name"), 250),
            location=listing.location, description=clean(html, 3000),
        )
        return ParsedDetail(facts, text, browser_url(listing.url, detail.get("applicationUrl") or detail.get("applyUrl")))
