import json
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from markdownify import markdownify

from crawler.config import PortalSettings
from crawler.db import State, digest
from crawler.http import FetchError, MAX_BODY, Page, PortalHTTP, allowed_url
from crawler.models.extraction import AcademicFacts, WorkFacts
from crawler.models.opportunity import Kind


@dataclass(frozen=True)
class Listing:
    record_id: str
    url: str
    title: str = ""
    organization: str | None = None
    location: str | None = None
    fetch_url: str | None = None
    metadata: dict = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class ParsedDetail:
    facts: AcademicFacts | WorkFacts
    text: str
    application_url: str | None = None
    country: str | None = None


def page_markup(page: Page) -> BeautifulSoup:
    content_type = page.content_type.partition(";")[0].strip().lower()
    declared_xml = page.content.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<?xml")
    parser = "lxml-xml" if declared_xml or content_type.endswith(("/xml", "+xml")) else "lxml"
    return BeautifulSoup(page.content, parser)


def clean(value: object, limit: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(BeautifulSoup(value, "lxml").stripped_strings)[:limit] or None


def localized(value: object, limit: int = 300) -> str | None:
    if isinstance(value, dict):
        value = value.get("en") or value.get("fi") or value.get("sv")
    return clean(value, limit)


def canonical_url(base: str, href: str) -> str:
    split = urlsplit(urljoin(base, href))
    query = [(key, value) for key, value in parse_qsl(split.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in {"source", "ref", "fbclid", "gclid"}]
    path = re.sub(r";jsessionid=[^/?]*", "", split.path, flags=re.I)
    return urlunsplit((split.scheme, split.netloc.lower(), path, urlencode(sorted(query)), ""))


def browser_url(base: str, value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        url = canonical_url(base, value)
        split = urlsplit(url)
        if split.scheme in {"http", "https"} and split.hostname and split.username is None:
            return url
    return None


def json_objects(data: object) -> Iterator[dict]:
    if isinstance(data, dict):
        yield data
        for value in data.values():
            yield from json_objects(value)
    elif isinstance(data, list):
        for value in data:
            yield from json_objects(value)


def json_ld(soup: BeautifulSoup) -> Iterator[dict]:
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            yield from json_objects(json.loads(script.string or script.get_text()))
        except (ValueError, RecursionError):
            continue


def has_type(value: dict, expected: str) -> bool:
    types = value.get("@type", [])
    if isinstance(types, str):
        types = [types]
    return isinstance(types, list) and any(
        isinstance(kind, str) and kind.rsplit("/", 1)[-1] == expected for kind in types
    )


def as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)  # type: ignore[arg-type]
        return parsed if 0 <= parsed < float("inf") else None
    except (ValueError, TypeError, OverflowError):
        return None


class BasePortalAdapter:
    name: ClassVar[str]
    kind: ClassVar[Kind]
    country: ClassVar[str]
    start_url: ClassVar[str]
    detail_pattern: ClassVar[str]
    additional_hosts: ClassVar[frozenset[str]] = frozenset()
    query_param: ClassVar[str | None] = "q"
    page_param: ClassVar[str | None] = None
    required_content: ClassVar[str | None] = None
    browser_only_when_empty: ClassVar[bool] = False
    supports_program_levels: ClassVar[bool] = False
    next_selector: ClassVar[str] = 'a[rel="next"], .pagination a.next, .pagination .next a'
    content_selector: ClassVar[str] = "main, [role=main], article"
    reject_empty_shell: ClassVar[bool] = False

    def __init__(self, settings: PortalSettings) -> None:
        self.settings = settings
        self.hosts = self.additional_hosts | {urlsplit(self.start_url).hostname or ""}
        if settings.browser and not self.browser_only_when_empty:
            raise ValueError(f"{self.name} does not use a browser fallback")
        if settings.program_levels and not self.supports_program_levels:
            raise ValueError(f"{self.name} does not support degree-level filtering")

    def search_url(self, query: str, page: int) -> str:
        split = urlsplit(self.start_url)
        params = dict(parse_qsl(split.query))
        params.update(self.settings.filters)
        if self.query_param and query:
            params[self.query_param] = query
        if self.page_param:
            params[self.page_param] = str(page)
        return split._replace(query=urlencode(params)).geturl()

    def listing(self, base: str, href: str, title: str = "") -> Listing | None:
        url = canonical_url(base, href)
        if not allowed_url(url, self.hosts):
            return None
        split = urlsplit(url)
        match = re.search(self.detail_pattern, split.path + ("?" + split.query if split.query else ""), re.I)
        if not match:
            return None
        record_id = match.groupdict().get("id") or digest(url)[:24]
        return Listing(record_id, url, title[:300])

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        soup = BeautifulSoup(page.content, "lxml")
        results = []
        for element in soup.select("a[href]"):
            item = self.listing(page.url, str(element["href"]), " ".join(element.stripped_strings))
            if item:
                results.append(item)
        link = soup.select_one(self.next_selector)
        href = str(link.get("href", "")) if link else ""
        return results, canonical_url(page.url, href) if href and href != "#" else None

    def matches_query(self, item: Listing, query: str) -> bool:
        if self.query_param or not query:
            return True
        title = item.title.casefold()
        return all(word in title for word in query.casefold().split())

    async def discover(self, http: PortalHTTP) -> AsyncIterator[Listing]:
        seen: set[str] = set()
        visited: set[str] = set()
        for query in self.settings.queries:
            url: str | None = self.search_url(query, 1)
            for page_no in range(1, self.settings.max_pages + 1):
                if not url or url in visited:
                    break
                visited.add(url)
                page = await http.get(url, self.hosts)
                records, next_url = self.parse_search(page)
                if (not records and self.settings.browser and self.browser_only_when_empty
                        and "html" in page.content_type):
                    page = await self.render(http, page.url, self.required_content or "main a[href]")
                    records, next_url = self.parse_search(page)
                if not records:
                    if self.reject_empty_shell and page_no == 1:
                        text = " ".join(BeautifulSoup(page.content, "lxml").stripped_strings).casefold()
                        if not re.search(r"no (?:jobs|results|vacancies|programmes|programs|matches)|0 (?:results|vacancies|jobs)", text):
                            raise FetchError("no recognizable results or empty-result marker")
                    if next_url and next_url not in visited:
                        url = next_url
                        continue
                    break
                for item in records:
                    local_queries = [query] if self.query_param else self.settings.queries
                    if item.record_id not in seen and any(self.matches_query(item, value) for value in local_queries):
                        seen.add(item.record_id)
                        yield item
                        if len(seen) >= self.settings.max_records:
                            return
                url = next_url or (self.search_url(query, page_no + 1) if self.page_param else None)

    async def fetch_detail(self, http: PortalHTTP, state: State, listing: Listing, ttl: float) -> tuple[Page, bool]:
        url = listing.fetch_url or listing.url
        cached = state.cached_page(self.name, listing.record_id, url, ttl)
        if cached is not None:
            content, content_type, effective_url = cached
            return Page(effective_url, content, content_type), True
        page = await self.download_detail(http, listing)
        if (self.settings.browser and self.required_content and "html" in page.content_type
                and not self.parse_structured(page, listing).text):
            page = await self.render(http, page.url, self.required_content)
        state.store_page(self.name, listing.record_id, url, page.content, page.content_type, effective_url=page.url)
        return page, False

    async def download_detail(self, http: PortalHTTP, listing: Listing) -> Page:
        return await http.get(listing.fetch_url or listing.url, self.hosts)

    async def render(self, http: PortalHTTP, url: str, selector: str) -> Page:
        try:
            from playwright.async_api import Error as BrowserError, async_playwright
        except ImportError:
            raise FetchError("install the browser extra and Chromium to render this portal") from None
        await http.permission(url, self.hosts)
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    context = await browser.new_context(
                        user_agent=http.settings.user_agent, service_workers="block", accept_downloads=False,
                    )

                    async def route_request(route) -> None:
                        request = route.request
                        if not allowed_url(request.url, self.hosts) or request.resource_type in {
                            "image", "font", "media", "websocket",
                        }:
                            await route.abort()
                            return
                        try:
                            interval = await http.permission(request.url, self.hosts)
                        except (FetchError, OSError, httpx.HTTPError):
                            await route.abort()
                            return
                        await http.pace(urlsplit(request.url).hostname or "", interval)
                        response = await route.fetch(max_redirects=0)
                        if 300 <= response.status < 400 and response.headers.get("location"):
                            await route.abort()
                            return
                        await route.fulfill(response=response)

                    await context.route("**/*", route_request)
                    page = await context.new_page()
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                    if response is None or response.status >= 400 or not allowed_url(page.url, self.hosts):
                        raise FetchError("portal did not permit browser navigation")
                    await page.locator(selector).first.wait_for(timeout=15000)
                    content = (await page.content()).encode()
                    if len(content) > MAX_BODY:
                        raise FetchError("rendered response exceeds the body limit")
                    return Page(page.url, content, "text/html")
                finally:
                    await browser.close()
        except BrowserError:
            raise FetchError("Chromium failed to render this portal's listing content") from None

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        soup = page_markup(page)
        expected = "JobPosting" if self.kind == "work" else "EducationalOccupationalProgram"
        structured = next((value for value in json_ld(soup) if has_type(value, expected)), {})
        scope = soup.select_one(self.content_selector)
        title = (scope.select_one("h1") if scope else None) or soup.select_one("h1")
        site_title = clean(title.get_text(" ", strip=True)) if title else None
        parts = {
            "title": clean(structured.get("title") or structured.get("name")) or site_title or listing.title or None,
            "organization": clean(as_dict(structured.get("hiringOrganization") or structured.get("provider")).get("name"))
                            or listing.organization,
            "location": listing.location,
            "description": clean(structured.get("description"), 3000),
        }
        app = browser_url(page.url, structured.get("applicationUrl"))
        if scope is None and self.required_content is None:
            scope = soup.body
        text = ""
        if scope:
            for node in scope.select(
                "nav, footer, header, aside, script, style, form, noscript, iframe, svg, "
                "[hidden], [aria-hidden=true], [role=navigation], .breadcrumb, .cookie-banner"
            ):
                node.decompose()
            text = markdownify(str(scope), strip=["a", "img"], heading_style="ATX").strip()
        if self.kind == "academic":
            language = structured.get("inLanguage")
            fields = AcademicFacts(**parts, language=clean(language, 125) if isinstance(language, str) else None)
            return ParsedDetail(fields, text, app)
        location = structured.get("jobLocation")
        if isinstance(location, list):
            location = next(iter(location), {})
        address = as_dict(as_dict(location).get("address"))
        parts["location"] = ", ".join(filter(None, (clean(address.get("addressLocality")), clean(address.get("addressRegion"))))) or listing.location
        salary = as_dict(structured.get("baseSalary"))
        rate = as_dict(salary.get("value"))
        unit = str(rate.get("unitText", "")).lower()
        period = {"hour": "hour", "day": "day", "week": "week", "month": "month", "year": "annual"}.get(unit, "unknown")
        currency = salary.get("currency")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            currency = None
        country = address.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name")
        fields = WorkFacts(
            **parts, deadline=clean(structured.get("validThrough"), 50),
            employment_type=clean(structured.get("employmentType"), 125),
            remote="yes" if structured.get("jobLocationType") == "TELECOMMUTE" else "unknown",
            salary_min=number(rate.get("minValue", rate.get("value"))),
            salary_max=number(rate.get("maxValue", rate.get("value"))),
            salary_currency=currency, salary_period=period,
        )
        return ParsedDetail(fields, text, app, clean(country, 100))
