import csv
import io
import json
import logging
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from crawler.academic import Translation
from crawler.http import Page, PortalHTTP
from crawler.llm.client import Gateway
from crawler.profile.transcript import AcademicRequirements, Requirement

pytest.importorskip("fastapi", reason="install the api extra to test HTTP endpoints")
from crawler.api import create_app


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def project(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "search_filters.yaml").write_text(
        'portals:\n  daad_de: {queries: ["default"], max_pages: 1}\n'
        '  jobbank_ca: {}\n  govuk_jobs: {enabled: false}\n', encoding="utf-8",
    )
    (config / "candidate_preferences.yaml").write_text("ielts_current: 6.0\n", encoding="utf-8")
    folder = tmp_path / "data/input"
    folder.mkdir(parents=True)
    (folder / "resume.txt").write_text("BSc Mathematics\nPython, SQL\n", encoding="utf-8")
    return tmp_path


async def test_api_crawl_writes_and_serves_independent_runs(project, monkeypatch, caplog):
    search_requests = []
    caplog.set_level(logging.DEBUG, logger="crawler")

    async def get(self, url, hosts, **kwargs):
        request = httpx.URL(url)
        assert request.host == "www2.daad.de"
        if request.path.endswith("search.json"):
            search_requests.append((request.params["q"], request.params["limit"]))
            fixture, media_type = "daad-search.json", "application/json"
        else:
            assert request.path.endswith("/detail/4770/")
            fixture, media_type = "daad-detail.html", "text/html"
        return Page(url, (FIXTURES / fixture).read_bytes(), media_type)

    monkeypatch.setattr(PortalHTTP, "get", get)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(project)),
                                 base_url="http://127.0.0.1") as client:
        response = await client.post("/v1/runs", json={
            "mode": "academic", "countries": ["DE"], "resume": "resume.txt",
            "details": {
                "queries": ["shared"], "max_records": 5,
                "portals": {"daad_de": {"queries": ["statistics"], "filters": {"limit": "7"}}},
                "preferences": {"ielts_current": 7.0},
            },
        })
        assert response.status_code == 201, response.text
        first = response.json()
        assert first["status"] == "ok" and first["portals"] == ["daad_de"] and first["rows_exported"] == 2
        assert search_requests == [("statistics", "7")]
        csv_response = await client.get(first["csv_url"])
        assert csv_response.headers["content-type"].startswith("text/csv")
        assert csv_response.content == (project / first["csv_path"]).read_bytes()
        rows = list(csv.DictReader(io.StringIO(csv_response.text)))
        assert {row["opportunity_type"] for row in rows} == {"academic"}
        assert {row["country"] for row in rows} == {"DE"}
        report_response = await client.get(first["report_url"])
        assert report_response.content == (project / first["report_path"]).read_bytes()
        assert report_response.json()["llm"]["enabled"] is False
        profile = (project / first["csv_path"]).with_name("profile.json")
        assert '"ielts_current": 7.0' in profile.read_text(encoding="utf-8")

        second = (await client.post("/v1/runs", json={"mode": "academic", "countries": ["DE"]})).json()
        assert second["csv_path"] != first["csv_path"]
        assert search_requests == [("statistics", "7"), ("default", "50")]
        assert (project / first["csv_path"]).read_bytes() == csv_response.content
        assert (project / "config/candidate_preferences.yaml").read_text(encoding="utf-8") == "ielts_current: 6.0\n"
        assert not (project / "data/output/opportunities.csv").exists()

    crawler_logs = [record for record in caplog.records if record.name.startswith("crawler.")]
    info = [record.getMessage() for record in crawler_logs if record.levelno == logging.INFO]
    assert info.count("Run request received") == 2
    assert any("Portal discovery finished portal=daad_de selected=1" in message for message in info)
    assert any("Crawl finished status=ok rows=2" in message for message in info)
    assert any(record.levelno == logging.DEBUG and "Parsing and scoring listing" in record.getMessage()
               for record in crawler_logs)
    assert all("statistics" not in record.getMessage() and "resume.txt" not in record.getMessage() for record in crawler_logs)


async def test_api_validates_selection_and_contract(project):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(project)),
                                 base_url="http://127.0.0.1") as client:
        portals = (await client.get("/v1/portals?mode=work&country=CA")).json()
        assert [portal["id"] for portal in portals] == ["jobbank_ca"]
        assert (await client.get("/v1/portals?country=Canada")).status_code == 422
        for request in (
            {"mode": "invalid"},
            {"mode": "academic", "countries": ["DE", "CA"]},
            {"mode": "academic", "portals": ["daad_de", "jobbank_ca"]},
            {"countries": ["GB"]},
            {"mode": "work", "details": {"portals": {"daad_de": {"queries": ["science"]}}}},
            {"details": {"portals": {"jobbank_ca": {"filters": {"sort": 5}}}}},
            {"resume": "../resume.txt"},
            {"resume": "not-here.txt"},
            {"collection_id": "../other"},
            {"batch_size": 100},
            {"transcript": "resume.txt"},
        ):
            response = await client.post("/v1/runs", json=request)
            assert response.status_code == 422, (request, response.text)
        assert not (project / "data/output/api").exists()
        assert (await client.get(f"/v1/runs/{uuid4()}/csv")).status_code == 404


def pdf_with_lines(lines):
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=700)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                             NameObject("/Subtype"): NameObject("/Type1"),
                                             NameObject("/BaseFont"): NameObject("/Helvetica")}),
    })})
    stream = DecodedStreamObject()
    content = "\n".join(f"BT /F1 12 Tf 40 {650 - i * 20} Td ({line}) Tj ET" for i, line in enumerate(lines))
    stream.set_data(content.encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


async def test_collection_batches_preserve_previous_rows_and_separate_ids(project, monkeypatch):
    first = json.loads((FIXTURES / "daad-search.json").read_bytes())["courses"][0]
    second = {**first, "courseName": "Data Analytics", "link": first["link"].replace("4770", "4772")}
    search = [first, second]

    async def get(self, url, hosts, **kwargs):
        request = httpx.URL(url)
        if request.path.endswith("search.json"):
            offset, limit = int(request.params["offset"]), int(request.params["limit"])
            courses = search[offset:offset + limit]
            return Page(url, json.dumps({"numResults": len(search), "courses": courses}).encode(), "application/json")
        detail = (FIXTURES / "daad-detail.html").read_bytes()
        if request.path.endswith("4772/"):
            detail = detail.replace(b"Computational Mathematics", b"Data Analytics")
        return Page(url, detail, "text/html")

    monkeypatch.setattr(PortalHTTP, "get", get)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(project)),
                                 base_url="http://127.0.0.1") as client:
        request = {"mode": "academic", "countries": ["DE"], "collection_id": "study-de", "batch_size": 1}
        response = await client.post("/v1/runs", json=request)
        assert response.status_code == 201, response.text
        initial = response.json()
        assert initial["collection_listings_added"] == 1 and initial["collection_rows_added"] == 2
        first_bytes = (await client.get(initial["collection_csv_url"])).content
        response = await client.post("/v1/runs", json={**request, "details": {"queries": ["analytics"]}})
        assert response.status_code == 201, response.text
        assert response.json()["collection_listings_added"] == 1
        full = (await client.get(initial["collection_csv_url"])).content
        assert full.startswith(first_bytes)
        assert {row["source_record_id"] for row in csv.DictReader(io.StringIO(full.decode()))} == {"4770", "4772"}
        replay = (await client.post("/v1/runs", json=request)).json()
        assert replay["collection_rows_added"] == 0
        assert (await client.get(initial["collection_csv_url"])).content == full
        separate = (await client.post("/v1/runs", json={
            **request, "collection_id": "another", "details": {"title_contains": ["Data Analytics"]},
        })).json()
        assert separate["collection_listings_added"] == 1
        assert separate["collection_csv_path"] != initial["collection_csv_path"]
        separate_csv = (await client.get(separate["collection_csv_url"])).text
        assert {row["source_record_id"] for row in csv.DictReader(io.StringIO(separate_csv))} == {"4772"}


async def test_academic_run_checks_university_and_reads_transcript_and_public_pdf(project, monkeypatch):
    transcript = pdf_with_lines(["Major: Mathematics", "Cumulative GPA: 17.5/20", "Statistics  |  18  |  3", "Databases  |  16  |  3"])
    (project / "data/input/bachelor_graddes.pdf").write_bytes(transcript)
    university_url = "https://example.edu/program/computational-mathematics"
    requirements_url = "https://example.edu/program/admission-requirements.pdf"
    page = (FIXTURES / "daad-detail.html").read_text(encoding="utf-8").replace(
        "Statistics and machine learning with Python.", "Der Studiengang verbindet Datenanalyse und Statistik.",
    ).replace("</dl>", f'<dt>Course website</dt><dd><a href="{university_url}">Course website</a></dd></dl>')
    official = f'''<?xml version="1.0" encoding="UTF-8"?>
      <html xmlns="http://www.w3.org/1999/xhtml"><body><main><h1>Computational Mathematics</h1>
        <p>Application opens for winter semester: from 1 May 2027.</p>
        <p>Application deadline for winter semester: by 30 July 2027.</p><p>Application fee: 75 EUR.</p>
        <a href="{requirements_url}">Admission requirements PDF</a></main></body></html>'''
    required = "Required subjects: Statistics, Python"
    degree = "Accepted prior degree field: Mathematics"
    grade = "Minimum overall grade: 16 out of 20"
    document = pdf_with_lines([required, degree, grade])

    async def get(self, url, hosts, **kwargs):
        if httpx.URL(url).path.endswith("search.json"):
            return Page(url, (FIXTURES / "daad-search.json").read_bytes(), "application/json")
        return Page(url, page.encode("utf-8"), "text/html")

    async def get_public(self, url):
        if url == university_url:
            return Page(url, official.encode(), "application/xhtml+xml")
        assert url == requirements_url
        return Page(url, document, "application/pdf")

    async def complete(self, stage, output, instructions, payload, completion_limit):
        assert "17.5/20" not in payload and "Databases  |" not in payload
        if stage == "requirements":
            assert required in payload
            return AcademicRequirements(
                subjects=[Requirement(name="Statistics", quote=required), Requirement(name="Python", quote=required)],
                prior_fields=[Requirement(name="Mathematics", quote=degree)], grade_threshold=16,
                grade_scale="out_of_20", grade_quote=grade,
            )
        if stage == "translation":
            return Translation(english="The program combines data analysis and statistics.")
        return None

    monkeypatch.setattr(PortalHTTP, "get", get)
    monkeypatch.setattr(PortalHTTP, "get_public", get_public)
    monkeypatch.setattr(Gateway, "complete", complete)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(project)),
                                 base_url="http://127.0.0.1") as client:
        response = await client.post("/v1/runs", json={"mode": "academic", "countries": ["DE"]})
        assert response.status_code == 201, response.text
        result = response.json()
        downloaded = await client.get(result["csv_url"])
        rows = list(csv.DictReader(io.StringIO(downloaded.text)))
        assert rows and all(row["program_level"] == "master" and row["application_fee_eur"] == "75.0" for row in rows)
        assert all(row["university_check_status"] == "checked" for row in rows)
        assert all(row["requirements_pdf_status"] == "read" for row in rows)
        assert all(row["requirements_match_percent"] == "50" and row["transcript_compatibility"] == "partial" for row in rows)
        assert all("overall-grade threshold met" in row["compatibility_notes"] for row in rows)
        assert all(row["description"].startswith("The program combines") for row in rows)
        winter = next(row for row in rows if row["intake"] == "Winter semester")
        summer = next(row for row in rows if row["intake"] == "Summer semester")
        assert winter["application_open_date"] == "2027-05-01"
        assert winter["application_deadline"] == "2027-07-15" and "2027-07-30" in winter["university_conflicts"]
        assert summer["application_open_date"] == ""


async def test_academic_run_prefers_embedded_markdown_transcript(project, monkeypatch):
    folder = project / "data/input"
    (folder / "bachelor-grades.pdf").write_bytes(b"not a readable PDF")
    (folder / "profile.md").write_text(
        "# CV\n\nBSc Mathematics\n\n## Bachelor's transcript\n\n"
        "- Degree field: Mathematics\n- Overall GPA: 16 out of 20\n\n"
        "| Course title | Credits | Grade | Effect |\n| --- | ---: | --- | --- |\n"
        "| Statistics | 3 | 17 | |\n| Python | 3 | ED | 3 |\n", encoding="utf-8",
    )
    required = "Required subjects: Statistics, Python"
    grade = "Minimum overall grade: 15 out of 20"

    async def get(self, url, hosts, **kwargs):
        if httpx.URL(url).path.endswith("search.json"):
            return Page(url, (FIXTURES / "daad-search.json").read_bytes(), "application/json")
        detail = (FIXTURES / "daad-detail.html").read_text(encoding="utf-8")
        return Page(url, detail.replace("</dl>", f"</dl><p>{required}</p><p>{grade}</p>").encode(), "text/html")

    async def complete(self, stage, output, instructions, payload, completion_limit):
        if stage == "requirements":
            return AcademicRequirements(subjects=[Requirement(name=name, quote=required) for name in ("Statistics", "Python")],
                                        grade_threshold=15, grade_scale="out_of_20", grade_quote=grade)
        return None

    monkeypatch.setattr(PortalHTTP, "get", get)
    monkeypatch.setattr(Gateway, "complete", complete)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(project)),
                                 base_url="http://127.0.0.1") as client:
        response = await client.post("/v1/runs", json={
            "resume": "profile.md", "mode": "academic", "countries": ["DE"], "collection_id": "markdown-study",
        })
        assert response.status_code == 201, response.text
        assert response.json()["collection_listings_added"] == 1
        csv_response = await client.get(response.json()["collection_csv_url"])
        rows = list(csv.DictReader(io.StringIO(csv_response.text)))
        assert rows and all(row["requirements_match_percent"] == "50" for row in rows)
        assert all("overall-grade threshold met" in row["compatibility_notes"] for row in rows)
        profile = (project / response.json()["csv_path"]).with_name("profile.json")
        assert '"skills": []' in profile.read_text(encoding="utf-8")
