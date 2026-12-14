import json
import re
from dataclasses import replace
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup, Tag

from crawler.academic import application_fee, application_window
from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, browser_url, clean
from crawler.http import FetchError, Page
from crawler.models.extraction import AcademicFacts, Evidence, Intake
from crawler.models.profile import Degree


_LEVELS: dict[str, Degree] = {"1": "bachelor", "2": "master", "3": "doctorate"}


def definition_labels(scope: BeautifulSoup | Tag) -> dict[str, Tag]:
    result = {}
    for term in scope.select("dt"):
        value = term.find_next_sibling("dd")
        if isinstance(value, Tag):
            result[" ".join(term.stripped_strings).casefold().rstrip(":")] = value
    return result


def definition_text(labels: dict[str, Tag], key: str, limit: int = 3000) -> str | None:
    node = labels.get(key)
    return clean(node.get_text(" ", strip=True), limit) if node else None


class DAAD(BasePortalAdapter):
    name = "daad_de"
    kind = "academic"
    country = "DE"
    start_url = "https://www2.daad.de/deutschland/studienangebote/international-programmes/api/solr/en/search.json"
    detail_pattern = r"/international-programmes/en/detail/(?P<id>\d+)/?$"
    page_param = "offset"
    query_param = "q"
    content_selector = "main, #detail"
    supports_program_levels = True

    def search_url(self, query: str, page: int) -> str:
        # DAAD's public catalogue uses one repeated degree[] parameter per level.
        options = {"limit": str(min(50, self.settings.max_records)), **self.settings.filters}
        options.pop("degree", None)
        options.pop("degree[]", None)
        limit = int(options["limit"])
        if not 1 <= limit <= 100:
            raise ValueError("DAAD limit must be 1–100")
        options.update(offset=str((page - 1) * limit), q=query)
        levels = self.settings.program_levels or ["master"]
        degree_params = [("degree[]", code) for code, name in _LEVELS.items() if name in levels]
        return self.start_url + "?" + urlencode([*options.items(), *degree_params])

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        result = json.loads(page.content)
        if not isinstance(result, dict) or not isinstance(result.get("courses"), list):
            raise FetchError("unrecognized DAAD search payload")
        listings = []
        levels = self.settings.program_levels or ["master"]
        for record in result["courses"]:
            if not isinstance(record, dict) or _LEVELS.get(str(record.get("courseType"))) not in levels:
                continue
            item = self.listing(page.url, str(record.get("link") or ""), clean(record.get("courseName")) or "")
            if item:
                listings.append(replace(
                    item, organization=clean(record.get("academy")), location=clean(record.get("city")),
                    metadata=record,
                ))
        params = parse_qsl(urlsplit(page.url).query, keep_blank_values=True)
        offset = int(dict(params).get("offset", "0")) + len(result["courses"])
        total = result.get("numResults")
        if isinstance(total, int) and offset < total and result["courses"]:
            params = [*(pair for pair in params if pair[0] != "offset"), ("offset", str(offset))]
            return listings, self.start_url + "?" + urlencode(params)
        return listings, None

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        soup = BeautifulSoup(page.content, "lxml")
        heading = soup.select_one(".c-detail-header__title span, .c-detail-header__title")
        if heading is not None:
            heading = heading.select_one("span") or heading
        if not heading:
            raise FetchError("DAAD detail heading not found")
        labels = definition_labels(soup)
        degree_label = definition_text(labels, "degree")
        program_level = _LEVELS.get(str(listing.metadata.get("courseType")))
        if degree_label:
            label = degree_label.casefold()
            if re.search(r"\b(?:ph\.?d\.?|doctorate|doctoral|promotion)\b", label):
                program_level = "doctorate"
            elif re.search(r"\bbachelor\b", label):
                program_level = "bachelor"
            elif re.search(r"\bmaster\b|\bm\.?sc\.?\b", label):
                program_level = "master"
        levels = self.settings.program_levels or ["master"]
        if program_level is None and len(levels) == 1:
            program_level = levels[0]
        if program_level not in levels:
            raise FetchError("DAAD detail degree does not match the selected programme levels")
        title = heading.get_text(" ", strip=True)
        institution = soup.select_one(".c-detail-header__subtitle")
        institution_text = institution.get_text(" ", strip=True).split("•", 1)[0].strip() if institution else None
        text = super().parse_structured(page, listing).text
        selected = definition_text(labels, "description/content")
        fee = definition_text(labels, "tuition fees per semester")
        tuition = None
        evidence = []
        if fee and re.fullmatch(r"none|no tuition fees|tuition[- ]free", fee, re.I):
            tuition = 0.0
        elif fee and (match := re.fullmatch(r"([\d., ]+)\s*(?:EUR|€)", fee)):
            value = match[1].strip()
            value = re.sub(r"[., ](?=\d{3}(?:[.,]|$))", "", value).replace(",", ".")
            tuition = float(value)
        if tuition is not None and fee:
            evidence.append(Evidence(field="tuition", quote=f"Tuition fees per semester: {fee}"[:400]))
        english = definition_text(labels, "english language skills")
        requirement = definition_text(labels, "academic admission requirements")
        minimum = None
        if english and (match := re.search(r"\bIELTS(?: Academic)?[\s:]+([0-9](?:[.,][05])?)\b", english, re.I)):
            value = float(match[1].replace(",", "."))
            if value <= 9:
                minimum = value
                evidence.append(Evidence(field="ielts_minimum", quote=match[0]))
        required_degree: Degree | None = None
        if requirement and re.search(r"\b(?:bachelor|B\.?Sc\.?)\b", requirement, re.I):
            required_degree = "bachelor"
        periods = definition_text(labels, "application periods")
        beginning = definition_text(labels, "beginning") or clean(listing.metadata.get("beginning"))
        intakes = []
        if beginning:
            season = r"(?:winter|summer|spring|autumn|fall)\s+semester"
            for term in dict.fromkeys(re.findall(r"\b" + season + r"\b", beginning, re.I)):
                label = term.capitalize()
                opening = deadline = None
                if periods:
                    matches = re.findall(r"\b" + re.escape(term) + r"\b(?P<window>.*?)(?=\b" + season + r"\b|$)",
                                         periods, re.I)
                    windows = {application_window(value) for value in matches}
                    if len(windows) == 1:
                        opening, deadline = next(iter(windows))
                        if (opening or deadline) and len(matches) == 1:
                            quote = f"{term}{matches[0]}"[:400].strip()
                            if len(quote) >= 8:
                                evidence.append(Evidence(field="intakes", quote=quote, source_url=page.url))
                intakes.append(Intake(name=label, deadline=deadline, application_open_date=opening))
        fallback_period = clean(listing.metadata.get("applicationDeadline"))
        generic_deadline = None
        if len(intakes) == 1 and not intakes[0].deadline and fallback_period:
            match = re.fullmatch(r"(?:Apply|Register) by (\d{1,2} [A-Za-z]+ \d{4})", fallback_period, re.I)
            if match:
                try:
                    generic_deadline = datetime.strptime(match[1], "%d %B %Y").date().isoformat()
                except ValueError:
                    pass
        link = labels.get("submit application via")
        anchor = link.select_one("a[href]") if link else None
        application_values = [f"{label}: {value.get_text(' ', strip=True)}" for label, value in labels.items()
                              if "application fee" in label or "bewerbungsgebühr" in label]
        fees = {fee for value in application_values if (fee := application_fee(value)) is not None}
        application_fee_eur = next(iter(fees)) if len(fees) == 1 else None
        if application_fee_eur is not None:
            evidence.extend(Evidence(field="application_fee", quote=value[:400], source_url=page.url)
                            for value in application_values if application_fee(value) == application_fee_eur)
        generic_opening = None
        if periods and len(intakes) < 2 and not re.search(r"\b(?:winter|summer|spring|autumn|fall)\s+semester\b", periods, re.I):
            generic_opening, closing = application_window(periods)
            generic_deadline = generic_deadline or closing
        facts = AcademicFacts(
            title=title[:300], organization=(listing.organization or institution_text),
            location=definition_text(labels, "course location", 250) or listing.location,
            language=definition_text(labels, "teaching language", 125), degree_required=required_degree,
            ielts_minimum=minimum, tuition_amount=tuition, tuition_currency="EUR" if tuition is not None else None,
            tuition_period="semester" if tuition is not None else "unknown", intakes=intakes[:20],
            deadline=generic_deadline, application_open_date=generic_opening, application_fee_eur=application_fee_eur,
            program_level=program_level, description=selected, evidence=evidence[:40],
            international_eligible="yes" if periods and "applicants from: all countries" in periods.casefold() else "unknown",
        )
        return ParsedDetail(facts, text, browser_url(page.url, anchor.get("href")) if anchor else None)
