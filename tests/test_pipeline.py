import csv
from pathlib import Path

import httpx

from crawler.http import PortalHTTP
from crawler.pipeline import run

FIXTURES = Path(__file__).parent / "fixtures"


async def test_offline_pipeline_unifies_academic_and_work(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "candidate_preferences.yaml").write_text("requires_sponsorship: true\n", encoding="utf-8")
    (cfg / "search_filters.yaml").write_text(
        "cache_ttl_hours: 1\nportals:\n  daad_de: {max_pages: 1, max_records: 1}\n"
        "  jobbank_ca: {max_pages: 1, max_records: 1}\n", encoding="utf-8")
    resume = tmp_path / "resume.txt"
    resume.write_text("Jane Example\nBSc Mathematics\nPython, SQL\n", encoding="utf-8")
    requested = []

    def fixture(request):
        requested.append(request.url.path)
        paths = {
            "/deutschland/studienangebote/international-programmes/api/solr/en/search.json": "daad-search.json",
            "/deutschland/studienangebote/international-programmes/en/detail/4770/": "daad-detail.html",
            "/jobsearch/jobsearch": "jobbank-search.html",
            "/jobsearch/jobposting/12345": "jobbank-detail.html",
        }
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        file = paths.get(request.url.path)
        if file:
            content_type = "application/json" if file.endswith("json") else "text/html"
            return httpx.Response(200, content=(FIXTURES / file).read_bytes(), headers={"content-type": content_type})
        return httpx.Response(404)

    async def no_wait(self, host, interval):
        pass

    real_client = httpx.AsyncClient
    monkeypatch.setattr(PortalHTTP, "pace", no_wait)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(
        **kwargs, transport=httpx.MockTransport(fixture)))
    report, count = await run(tmp_path, resume, set(), None, True)
    assert count == 3 and report["status"] == "ok"
    with (tmp_path / "data/output/opportunities.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert {row["opportunity_type"] for row in rows} == {"academic", "work"}
    assert len({row["opportunity_id"] for row in rows}) == 3
    assert {row["intake"] for row in rows if row["opportunity_type"] == "academic"} == {
        "Winter semester", "Summer semester",
    }
    work = next(row for row in rows if row["opportunity_type"] == "work")
    assert work["sponsorship"] == "unknown"
    assert requested.count("/jobsearch/jobposting/12345") == 1
    next_report, next_count = await run(tmp_path, resume, set(), None, True)
    assert next_count == count
    assert next_report["portals"]["jobbank_ca"]["raw_cache_hits"] == 1
    assert requested.count("/jobsearch/jobposting/12345") == 1
