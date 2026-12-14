import json
import re
from urllib.parse import urlencode

from crawler.adapters.base import BasePortalAdapter, Listing, ParsedDetail, as_dict, clean
from crawler.http import FetchError, Page
from crawler.models.extraction import AcademicFacts

_HOME = "https://cataloguelm.campusfrance.org/master/"
_WS = _HOME + "ws/"


class CampusFrance(BasePortalAdapter):
    name = "campusfrance_fr"
    kind = "academic"
    country = "FR"
    start_url = _WS + "getmasterwkwjson.php"
    detail_pattern = r"/master/ws/cfgetmaster\.php.*\bid=(?P<id>\d+)"
    query_param = "listkeys"

    def parse_search(self, page: Page) -> tuple[list[Listing], str | None]:
        data = as_dict(json.loads(page.content))
        if data.get("op") != 1 or not isinstance(data.get("programs"), list):
            raise FetchError("Campus France catalogue returned an invalid response")
        results = []
        for item in data["programs"]:
            item = as_dict(item)
            identifier = str(item.get("id", ""))
            level = str(item.get("fle", ""))
            if not identifier.isdecimal() or not re.search(r"\bM[12]\b|\bmaster\b", level, re.I):
                continue
            params = urlencode({"id": identifier})
            results.append(Listing(
                identifier, _WS + "cfgetmaster.php?" + params, clean(item.get("fla")) or "",
                clean(item.get("ela"), 250), clean(item.get("cl"), 250),
                _WS + "getmasterformjson.php?" + params, item,
            ))
        return results, None

    def parse_structured(self, page: Page, listing: Listing) -> ParsedDetail:
        data = as_dict(json.loads(page.content))
        if data.get("op") != 1:
            raise FetchError("Campus France program detail no longer available")
        entry = as_dict(data.get("form"))
        institution = as_dict(data.get("etab"))
        title = clean(entry.get("lf")) or listing.title
        organization = clean(institution.get("le"), 250) or listing.organization
        location = clean(institution.get("lv"), 250) or listing.location
        subjects = [clean(as_dict(item).get("laben") or as_dict(item).get("labfr"))
                    for item in data.get("filiere") or []]
        text = "\n".join(value for value in (title, organization, location, *subjects) if value)
        facts = AcademicFacts(
            title=title, organization=organization, location=location,
            description=", ".join(value for value in subjects if value)[:3000] or None,
        )
        # fu is the program information page, not necessarily an application form.
        return ParsedDetail(facts, text)
