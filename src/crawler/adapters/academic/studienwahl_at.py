import re

from crawler.adapters.academic.daad_de import definition_labels, definition_text
from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail
from crawler.http import FetchError, Page
from crawler.models.extraction import AcademicFacts
from bs4 import BeautifulSoup


class Studienwahl(BasePortalAdapter):
    name = "studienwahl_at"
    kind = "academic"
    country = "AT"
    start_url = "https://www.studienwahl.at/studies/?language=english&per-page=50"
    detail_pattern = r"/studies/.+/(?P<id>\d+)-[^/]+\.en\.html"
    query_param = None
    content_selector = "#course"
    required_content = "#course"

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        soup = BeautifulSoup(page.content, "lxml")
        listings, next_url = super().parse_search(page)
        if not soup.select_one("#results, #courses"):
            raise FetchError("Studienwahl study results container not found")
        masters = set()
        for node in soup.select("#courses a[href]"):
            context = node.find_parent(class_="kurzinfo") or node.parent
            if context and re.search(r"\b(?:master|magister|diplomingenieur)", context.get_text(" ", strip=True), re.I):
                row = self.listing(page.url, str(node["href"]))
                if row:
                    masters.add(row.record_id)
        return [row for row in listings if row.record_id in masters], next_url

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        soup = BeautifulSoup(page.content, "lxml")
        course = soup.select_one("#course")
        if course is None:
            raise FetchError("Studienwahl program details not found")
        labels = definition_labels(course)
        level = definition_text(labels, "type") or ""
        if not re.search(r"\bmaster", level, re.I):
            raise FetchError("Studienwahl record does not verify a master's degree")
        description = course.select_one(".inhalt p")
        parsed = super().parse_structured(page, listing)
        return ParsedDetail(AcademicFacts(
            title=definition_text(labels, "degree programme", 300) or listing.title,
            organization=definition_text(labels, "higher education institution", 250),
            description=description.get_text(" ", strip=True)[:3000] if description else None,
            language=definition_text(labels, "languages of instruction", 125),
        ), parsed.text, parsed.application_url)
