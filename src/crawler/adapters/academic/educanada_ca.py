import json
import re
from collections.abc import AsyncIterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import AcademicFacts


class EduCanada(BasePortalAdapter):
    name = "educanada_ca"
    kind = "academic"
    country = "CA"
    start_url = "https://w05.educanada.ca/index.aspx?action=programsearch-rechercheprogramme&lang=eng"
    additional_hosts = frozenset({"www.educanada.ca", "educanada.ca"})
    detail_pattern = r"(?i)(?:programdetail|programinformation|programinfo|institution|programprofile)[^#]*?(?:programid|program|pid|iid|id)=(?P<id>[0-9]+)"
    query_param = None
    content_selector = "main, #wb-cont, #HorseShoe"

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        seen: set[str] = set()
        for query in self.settings.queries:
            page = await http.get(self.start_url, self.hosts)
            soup = BeautifulSoup(page.content, "lxml")
            form = soup.select_one("form#HorseShoe")
            if form is None:
                raise FetchError("EduCanada program search form not found")
            target = urljoin(page.url, str(form.get("action") or self.start_url))
            data = {str(node["name"]): str(node.get("value", "")) for node in form.select("input[type=hidden][name]")}
            for select in form.select("select[name]"):
                option = select.select_one("option[selected]") or select.select_one("option")
                if option is not None:
                    data[str(select["name"])] = str(option.get("value", ""))
            data.update(self.settings.filters)
            data.update({
                "EducationLevel": "36,11,27", "Provinces": data.get("Provinces", "14"),
                "HomeTab$Home$TextBoxKeyword": query, "HomeTab$Home$Submit": "Display a List of Programs",
            })
            page = await http.get(target, self.hosts, form=data)
            for index in range(self.settings.max_pages):
                listings, _ = self.parse_search(page)
                for listing in listings:
                    if listing.record_id in seen:
                        continue
                    seen.add(listing.record_id)
                    yield listing
                    if len(seen) == self.settings.max_records:
                        return
                if index + 1 == self.settings.max_pages:
                    break
                soup = BeautifulSoup(page.content, "lxml")
                form = soup.select_one("#HorseShoe")
                button = form.select_one('input[title="Next Page"][name]:not([disabled])') if form else None
                if form is None or button is None:
                    break
                values = {str(node["name"]): str(node.get("value", "")) for node in form.select("input[type=hidden][name]")}
                values[str(button["name"])] = str(button.get("value", "Next Page"))
                endpoint = urljoin(page.url, str(form.get("action") or page.url))
                page = await http.get(endpoint, self.hosts, form=values)

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        soup = BeautifulSoup(page.content, "lxml")
        listings = []
        for checkbox in soup.select('#HorseShoe input[name="selectedProgramId"][value]'):
            row = checkbox.find_parent("li")
            if row is None:
                continue
            label = row.select_one("label")
            institution = row.select_one("a[href]")
            title = label.get_text(" ", strip=True) if label else ""
            if not re.search(r"\bmaster(?:s|['’]s)?\b|\bma[iî]trise\b", title, re.I):
                continue
            place = institution.get_text(" ", strip=True) if institution else ""
            name, _, location = place.partition(",")
            program_url = browser_url(page.url, institution.get("href")) if institution else None
            identifier = str(checkbox["value"])
            if identifier.isdecimal():
                listings.append(Listing(identifier, program_url or self.start_url, title[:300],
                                        name[:250] or None, location.strip()[:250] or None,
                                        metadata={"portal_url": page.url, "title": title, "institution": place}))
        if not soup.select_one('#HorseShoe input[name="selectedProgramId"]'):
            heading = soup.select_one("main h1, h1")
            if not heading or not re.search(r"search\s*results", heading.get_text(" ", strip=True), re.I):
                raise FetchError("EduCanada returned an unrecognized program results page")
        return listings, None

    async def download_detail(self, http: PortalHTTP, listing: Listing) -> Page:
        # The catalogue links directly to the university rather than an EduCanada detail.
        # Keep the verified public listing payload; don't crawl unrelated external hosts.
        return Page(str(listing.metadata.get("portal_url", self.start_url)),
                    json.dumps(listing.metadata, ensure_ascii=False).encode(), "application/json")

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        item = as_dict(json.loads(page.content))
        title = item.get("title")
        if not isinstance(title, str):
            raise FetchError("EduCanada program summary missing")
        text = f"{title}\n{item.get('institution', '')}"
        return ParsedDetail(AcademicFacts(title=title[:300], organization=listing.organization,
                                          location=listing.location), text)
