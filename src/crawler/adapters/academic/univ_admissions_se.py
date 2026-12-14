import json
import re
from collections.abc import AsyncIterator
from urllib.parse import urlencode

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, clean, number
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import AcademicFacts, Intake

_HOST = "https://www.universityadmissions.se"
_API = _HOST + "/intl/api/sok"


def response_json(page: Page) -> dict:
    text = page.content.decode("utf-8-sig")
    if text.startswith(")]}',\n"):
        text = text[6:]
    return as_dict(json.loads(text))


class UniversityAdmissions(BasePortalAdapter):
    name = "univ_admissions_se"
    kind = "academic"
    country = "SE"
    start_url = _API
    detail_pattern = r"/intl/search/public"

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        seen: set[str] = set()
        for query in self.settings.queries:
            for index in range(1, self.settings.max_pages + 1):
                payload = {"fritext": query, "sida": index,
                           "sokfilter": {"kurs": False, "program": True, "avanceradNiva": True}}
                if term := self.settings.filters.get("period"):
                    payload["termin"] = term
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
        result = response_json(page)
        if not isinstance(result.get("sokresultatItems"), list):
            raise FetchError("unrecognized University Admissions Sweden results")
        records = []
        for record in result["sokresultatItems"]:
            entry = as_dict(as_dict(record).get("anmalningsalternativ"))
            identifier = clean(entry.get("anmalningskod"))
            code = clean(entry.get("anmalningsalternativKod"))
            period = clean(record.get("terminsId"))
            title = clean(entry.get("titel")) or ""
            if entry.get("program") is not True or entry.get("utbildningsniva") != "adv":
                continue
            if not (identifier and code and period):
                continue
            parts = urlencode({"period": period, "id": code})
            records.append(Listing(identifier, _HOST + "/intl/search/public?" + parts, title,
                                   clean(entry.get("organisation"), 250), clean(entry.get("studieort"), 250),
                                   metadata=record))
        return records, None

    async def download_detail(self, http: PortalHTTP, listing: Listing) -> Page:
        # The public search response already contains the full structured admission record.
        return Page(listing.url, json.dumps(listing.metadata, ensure_ascii=False).encode(), "application/json")

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        data = response_json(page)
        entry = as_dict(data.get("anmalningsalternativ"))
        if not entry or entry.get("program") is not True:
            raise FetchError("University Admissions program record is missing")
        year = str(entry.get("ar", ""))
        round_code = str(entry.get("antagningsomgangKod", ""))
        term = "Autumn" if "HT" in round_code else "Spring" if "VT" in round_code else None
        name = f"{term} {year}" if term and re.fullmatch(r"20\d{2}", year) else None
        requirement = clean(as_dict(entry.get("forkunskapskrav")).get("beskrivning"), 7000)
        subjects = [item for item in entry.get("valdaAmnesNamn", []) if isinstance(item, str)]
        description = ", ".join(subjects)[:3000] or None
        tuition = number(entry.get("studieavgiftTotal"))
        date = clean(data.get("slutdatum"), 30)
        facts = AcademicFacts(
            title=clean(entry.get("titel")) or listing.title, organization=listing.organization,
            location=listing.location, language=clean(entry.get("undervisningssprak"), 125),
            description=description, tuition_amount=tuition,
            tuition_currency="SEK" if tuition is not None else None,
            tuition_period="total" if tuition is not None else "unknown",
            intakes=[Intake(name=name, deadline=date)] if name else [], deadline=date,
        )
        text = "\n\n".join(value for value in (facts.title, facts.organization, description, requirement) if value)
        return ParsedDetail(facts, text, browser_url(listing.url, entry.get("anmalanUrl")))
