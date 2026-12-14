import json
import re
from collections.abc import AsyncIterator
from urllib.parse import quote

from markdownify import markdownify

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, clean, number
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import WorkFacts

_HOME = "https://europa.eu/eures"
_API = _HOME + "/api/jv-searchengine/public"
_POSTING = _HOME + "/portal/jv-se/jv-details/"


class EuresNetherlands(BasePortalAdapter):
    name = "eures_nl"
    kind = "work"
    country = "NL"
    start_url = _API + "/jv-search/search"
    detail_pattern = r"/jv-se/jv-details/(?P<id>[A-Za-z0-9_=-]+)"

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        seen: set[str] = set()
        size = min(50, self.settings.max_records)
        for query in self.settings.queries:
            for index in range(1, self.settings.max_pages + 1):
                payload = {
                    "resultsPerPage": size, "page": index,
                    "sortSearch": self.settings.filters.get("sortSearch", "BEST_MATCH"),
                    "keywords": [{"keyword": query, "specificSearchCode": "EVERYWHERE"}] if query else [],
                    "locationCodes": ["nl"], "requestLanguage": "en",
                }
                page = await http.get(self.start_url, self.hosts, json_body=payload)
                listings, _ = self.parse_search(page)
                if not listings or all(row.record_id in seen for row in listings):
                    break
                for listing in listings:
                    if listing.record_id in seen:
                        continue
                    seen.add(listing.record_id)
                    yield listing
                    if len(seen) == self.settings.max_records:
                        return

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        result = as_dict(json.loads(page.content))
        if not isinstance(result.get("jvs"), list):
            raise FetchError("unrecognized EURES vacancy payload")
        listings = []
        for record in result["jvs"]:
            record = as_dict(record)
            identifier = record.get("id")
            places = as_dict(record.get("locationMap"))
            if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_=-]{3,160}", identifier):
                continue
            if not any(key.upper() == "NL" for key in places):
                continue
            encoded = quote(identifier, safe="")
            listings.append(Listing(
                identifier, _POSTING + encoded + "?lang=en", clean(record.get("title")) or "",
                clean(as_dict(record.get("employer")).get("name"), 250),
                fetch_url=_API + "/jv/id/" + encoded + "?requestLang=en&preferredLang=en", metadata=record,
            ))
        return listings, None

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        result = as_dict(json.loads(page.content))
        profiles = as_dict(result.get("jvProfiles"))
        detail = as_dict(profiles.get("en") or profiles.get(result.get("preferredLanguage"))
                         or next(iter(profiles.values()), None) or result.get("jv") or result)
        translations = as_dict(detail.get("translations"))
        english = as_dict(translations.get("en"))
        description = english.get("description") or detail.get("description") or listing.metadata.get("description")
        if not isinstance(description, str) or not description:
            raise FetchError("EURES vacancy description is unavailable")
        employer = as_dict(detail.get("employer") or listing.metadata.get("employer"))
        schedules = detail.get("positionScheduleCodes") or listing.metadata.get("positionScheduleCodes") or []
        places = [as_dict(place) for place in detail.get("locations") or []]
        city = next((clean(place.get("cityName"), 250) for place in places
                     if str(place.get("countryCode", "")).casefold() == "nl"), None)
        experience = number(detail.get("requiredYearsOfExperience"))
        methods = as_dict(detail.get("applicationMethod"))
        facts = WorkFacts(
            title=clean(english.get("title") or detail.get("title")) or listing.title,
            organization=clean(employer.get("name"), 250) or listing.organization,
            location=city,
            description=clean(description, 3000),
            employment_type=", ".join(value for value in schedules if isinstance(value, str))[:125] or None,
            deadline=clean(detail.get("applicationDeadline") or detail.get("lastApplicationDate"), 50),
            min_years_experience=experience if experience is not None and experience <= 60 else None,
        )
        return ParsedDetail(facts, markdownify(description, strip=["img", "a"]),
                            browser_url(listing.url, detail.get("applicationUrl") or methods.get("url")))
