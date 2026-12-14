import json
import re
from collections import defaultdict

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, browser_url, localized, number
from crawler.http import FetchError, Page, PortalHTTP
from crawler.models.extraction import AcademicFacts, Intake

_HOST = "https://opintopolku.fi"
_OID = re.compile(r"1\.2\.246\.562\.\d+(?:\.\d+)+")


def is_master(data: dict) -> bool:
    names = [localized(data.get("nimi"))]
    for key in ("tutkintonimikkeet", "koulutukset", "eqf"):
        names.extend(localized(as_dict(value).get("nimi")) for value in (data.get(key) or []))
    return any(re.search(r"\b(?:master|maisteri|ylempi|högre YH|magister|Level 7)", name or "", re.I)
               for name in names)


def window_date(value: object) -> str | None:
    return value[:10] if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value) else None


class Studyinfo(BasePortalAdapter):
    name = "studyinfo_fi"
    kind = "academic"
    country = "FI"
    start_url = _HOST + "/konfo-backend/search/koulutukset?lng=en&size=30"
    detail_pattern = r"/konfo/en/koulutus/(?P<id>[\d.]+)"
    page_param = "page"
    query_param = "keyword"

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        result = as_dict(json.loads(page.content))
        if not isinstance(result.get("hits"), list):
            raise FetchError("unrecognized Studyinfo search payload")
        rows = []
        for record in result["hits"]:
            record = as_dict(record)
            oid = record.get("oid")
            if not isinstance(oid, str) or not _OID.fullmatch(oid) or not is_master(record):
                continue
            provider = as_dict(record.get("toteutustenTarjoajat"))
            rows.append(Listing(
                oid, _HOST + "/konfo/en/koulutus/" + oid, localized(record.get("nimi")) or "",
                localized(provider.get("nimi"), 250), fetch_url=_HOST + "/konfo-backend/koulutus/" + oid,
                metadata=record,
            ))
        return rows, None

    async def download_detail(self, http: PortalHTTP, listing: Listing) -> Page:
        page = await super().download_detail(http, listing)
        data = as_dict(json.loads(page.content))
        implementations = []
        for item in (data.get("toteutukset") or [])[:10]:
            oid = as_dict(item).get("oid")
            if isinstance(oid, str) and _OID.fullmatch(oid):
                response = await http.get(_HOST + "/konfo-backend/toteutus/" + oid, self.hosts)
                implementations.append(json.loads(response.content))
        return Page(page.url, json.dumps({"program": data, "implementations": implementations},
                                        ensure_ascii=False).encode(), "application/json")

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        envelope = as_dict(json.loads(page.content))
        data = as_dict(envelope.get("program", envelope))
        if not data or not (is_master(data) or is_master(listing.metadata)):
            raise FetchError("Studyinfo record does not verify a master's degree")
        meta = as_dict(data.get("metadata"))
        description = localized(meta.get("kuvaus") or listing.metadata.get("kuvaus"), 24000)
        if not description:
            raise FetchError("Studyinfo detail description missing")
        fees = set()
        languages = set()
        intake_dates: defaultdict[str, list[str | None]] = defaultdict(list)
        links = set()
        excerpts = [description]
        for implementation in envelope.get("implementations", []):
            teaching = as_dict(as_dict(implementation.get("metadata")).get("opetus"))
            for language in teaching.get("opetuskieli") or []:
                if label := localized(as_dict(language).get("nimi"), 50):
                    languages.add(label)
            for fee in teaching.get("maksut") or []:
                if as_dict(fee).get("maksullisuustyyppi") == "lukuvuosimaksu":
                    if (amount := number(fee.get("maksunMaara"))) is not None:
                        fees.add(amount)
            for admission in implementation.get("hakutiedot") or []:
                for option in admission.get("hakukohteet") or []:
                    term = as_dict(option.get("koulutuksenAlkamiskausi") or admission.get("koulutuksenAlkamiskausi"))
                    season = localized(as_dict(term.get("koulutuksenAlkamiskausi")).get("nimi"), 30)
                    year = str(term.get("koulutuksenAlkamisvuosi", ""))
                    qualification = localized(option.get("pohjakoulutusvaatimusTarkenne"), 2500)
                    if qualification and qualification not in excerpts:
                        excerpts.append(qualification)
                    if not season or not re.fullmatch(r"20\d{2}", year):
                        continue
                    deadlines = [window_date(as_dict(window).get("paattyy")) for window in (option.get("hakuajat") or [])]
                    intake_dates[f"{season} {year}"].extend(deadlines or [None])
                    if url := browser_url(listing.url, as_dict(option.get("hakulomakeLinkki")).get("en")):
                        links.add(url)
        facts = AcademicFacts(
            title=localized(data.get("nimi")) or listing.title, organization=listing.organization,
            description=description[:3000], language=", ".join(sorted(languages))[:125] or None,
            tuition_amount=next(iter(fees)) if len(fees) == 1 else None,
            tuition_currency="EUR" if len(fees) == 1 else None,
            tuition_period="annual" if len(fees) == 1 else "unknown",
            intakes=[Intake(name=name, deadline=max(date for date in deadlines if date)
                            if all(deadlines) else None) for name, deadlines in sorted(intake_dates.items())[:20]],
        )
        return ParsedDetail(facts, "\n\n".join(excerpts), next(iter(links)) if len(links) == 1 else None)
