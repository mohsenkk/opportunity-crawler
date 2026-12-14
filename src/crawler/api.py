"""Local HTTP API for request-scoped opportunity searches."""

import argparse
import logging
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field, StringConstraints, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from crawler.adapters.registry import REGISTRY
from crawler.config import PortalSettings, SearchSettings, StrictModel, load_config, load_preferences
from crawler.models.opportunity import Kind
from crawler.models.profile import Degree, Preferences
from crawler.observability import configure_logging, run_log_context
from crawler.pipeline import run, select_portals
from crawler.profile.parser import TRANSCRIPT_FILENAMES, embedded_transcript, find_resume
from crawler.profile.transcript import TranscriptMetadata


Mode = Literal["academic", "work", "both"]
Country = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
ResumeFilename = Annotated[str, StringConstraints(min_length=1, max_length=255, pattern=r"^[^/\\:\x00-\x1f]+$")]
CollectionId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
logger = logging.getLogger("crawler.api")


class SearchOverrides(StrictModel):
    queries: list[str] | None = Field(default=None, min_length=1, max_length=50)
    max_pages: int | None = Field(default=None, ge=1, le=50)
    max_records: int | None = Field(default=None, ge=1, le=3000)


class PortalOverrides(SearchOverrides):
    filters: dict[str, str] | None = Field(
        default=None, description="Source-specific parameters; replaces its default filter map.",
    )
    browser: bool | None = None
    program_levels: list[Degree] | None = Field(default=None, min_length=1, max_length=3,
                                                description="DAAD only; defaults to master.")


class RunDetails(SearchOverrides):
    portals: dict[str, PortalOverrides] = Field(default_factory=dict, description="Overrides for selected portal IDs only.")
    preferences: Preferences = Field(default_factory=Preferences, description="Overrides for scoring, not source filters.")
    cache_ttl_hours: float | None = Field(default=None, ge=0, le=720)
    max_llm_calls_per_run: int | None = Field(default=None, ge=0)
    max_estimated_tokens_per_run: int | None = Field(default=None, ge=0)
    title_contains: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=20, description="Keep listings with any of these phrases in the advertised title.",
    )


class RunRequest(StrictModel):
    mode: Mode = "both"
    countries: list[Country] = Field(
        default_factory=list, description="ISO country codes. Omit or leave empty for all countries.",
    )
    portals: list[str] = Field(
        default_factory=list, description="Explicit portal IDs. May include disabled sources matching the selection.",
    )
    resume: ResumeFilename | None = Field(
        default=None, description="Filename in data/input. Optional if there is exactly one resume.",
    )
    use_llm: bool = False
    details: RunDetails = Field(default_factory=RunDetails)
    transcript: ResumeFilename | None = Field(default=None, description="PDF transcript filename in data/input.")
    transcript_metadata: TranscriptMetadata | None = Field(default=None, description="Optional local corrections for OCR/scale/degree field.")
    collection_id: CollectionId | None = Field(default=None, description="Append results to this collection without updating existing rows.")
    batch_size: int | None = Field(default=None, ge=1, le=3000, description="Maximum new listings per collection request; defaults to 100.")
    enrich_academic: bool = True


class PortalInfo(StrictModel):
    id: str
    mode: Kind
    country: Country
    enabled: bool
    supports_browser: bool


class RunResult(StrictModel):
    run_id: UUID
    status: Literal["ok", "partial"]
    rows_exported: int
    portals: list[str]
    csv_path: str
    report_path: str
    csv_url: str
    report_url: str
    collection_id: CollectionId | None = None
    collection_csv_path: str | None = None
    collection_csv_url: str | None = None
    collection_rows_added: int | None = None
    collection_listings_added: int | None = None


def configured_search(root: Path) -> SearchSettings:
    try:
        return load_config(root / "config/search_filters.yaml", SearchSettings)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise HTTPException(500, "Could not load config/search_filters.yaml") from error


def resolve_transcript(root: Path, filename: str | None, academic: bool) -> Path | None:
    if filename is None and not academic:
        return None
    folder = (root / "data/input").resolve()
    if filename is None:
        available = [name for name in TRANSCRIPT_FILENAMES if (folder / name).is_file()]
        if not available:
            return None
        if len(available) > 1:
            raise HTTPException(422, "Specify transcript explicitly when multiple default transcript files exist")
        filename = available[0]
    path = (folder / filename).resolve()
    if not path.is_relative_to(folder) or not path.is_file() or path.suffix.lower() != ".pdf":
        raise HTTPException(422, "Transcript must be a PDF inside data/input")
    return path


def resolve_resume(root: Path, filename: str | None, transcript: Path | None = None) -> Path:
    folder = (root / "data/input").resolve()
    try:
        resume = find_resume(root, folder / filename if filename is not None else None, transcript).resolve()
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if not resume.is_relative_to(folder):
        raise HTTPException(422, "Resume must be inside data/input")
    if resume == transcript:
        raise HTTPException(422, "Resume and transcript must be separate files")
    return resume


def search_for_request(
    settings: SearchSettings, request: RunRequest, kind: Kind | None, countries: frozenset[str],
) -> SearchSettings:
    try:
        matches = select_portals(settings, set(request.portals), kind, countries)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    unmatched_portals = (set(request.portals) | request.details.portals.keys()) - matches.keys()
    if unmatched_portals:
        raise HTTPException(422, f"Portals outside the selected search: {', '.join(sorted(unmatched_portals))}")
    unmatched_countries = countries - {REGISTRY[name].country for name in matches}
    if unmatched_countries:
        raise HTTPException(422, f"No matching portal for countries: {', '.join(sorted(unmatched_countries))}")

    details = request.details
    common = details.model_dump(include=set(SearchOverrides.model_fields), exclude_none=True)
    portals = {}
    for name, defaults in matches.items():
        override = details.portals.get(name)
        values = override.model_dump(exclude_none=True) if override is not None else {}
        collection_defaults = {"max_pages": 50, "max_records": request.batch_size or 100} if request.collection_id else {}
        options = PortalSettings.model_validate(defaults.model_dump() | collection_defaults | common | values)
        if options.browser and not REGISTRY[name].browser_only_when_empty:
            raise HTTPException(422, f"Portal {name} does not support a browser fallback")
        if options.program_levels and not REGISTRY[name].supports_program_levels:
            raise HTTPException(422, f"Portal {name} does not support degree-level filtering")
        portals[name] = options
    overrides = details.model_dump(include={"cache_ttl_hours", "max_llm_calls_per_run",
                                            "max_estimated_tokens_per_run"}, exclude_none=True)
    return settings.model_copy(update={"portals": portals, **overrides})


def create_app(root: Path = Path(".")) -> FastAPI:
    root = root.resolve()
    runs = root / "data/output/api"
    collections = root / "data/output/collections"
    app = FastAPI(title="Opportunity Crawler API", version="1.0.0")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def log_run_request(request: Request, call_next):
        if request.method != "POST" or request.url.path != "/v1/runs":
            return await call_next(request)
        run_id = request.state.run_id = uuid4()
        started = monotonic()
        with run_log_context(run_id):
            logger.info("Run request received")
            try:
                response = await call_next(request)
            except Exception as error:
                logger.error("Run request failed error_type=%s elapsed_s=%.2f", type(error).__name__, monotonic() - started)
                raise
            logger.info("Run request finished http_status=%d elapsed_s=%.2f", response.status_code, monotonic() - started)
            return response

    @app.get("/v1/portals")
    def list_portals(mode: Mode = "both", country: Annotated[Country | None, Query()] = None) -> list[PortalInfo]:
        settings = configured_search(root)
        return [
            PortalInfo(id=name, country=adapter.country, mode=adapter.kind, enabled=settings.portals[name].enabled,
                       supports_browser=adapter.browser_only_when_empty)
            for name, adapter in REGISTRY.items()
            if name in settings.portals and (mode == "both" or mode == adapter.kind)
            and (country is None or country == adapter.country)
        ]

    @app.post("/v1/runs", status_code=201, response_model_exclude_none=True)
    async def create_run(request: RunRequest, http_request: Request) -> RunResult:
        kind = None if request.mode == "both" else request.mode
        countries = frozenset(request.countries)
        if request.batch_size is not None and request.collection_id is None:
            raise HTTPException(422, "batch_size requires collection_id")
        settings = search_for_request(configured_search(root), request, kind, countries)
        has_academic = any(REGISTRY[name].kind == "academic" for name in settings.portals)
        transcript = resolve_transcript(root, request.transcript, False)
        resume = resolve_resume(root, request.resume, transcript)
        try:
            bundled = has_academic and transcript is None and embedded_transcript(resume) is not None
        except (OSError, ValueError) as error:
            raise HTTPException(422, "Could not read the Markdown resume or its transcript section") from error
        if transcript is None and not bundled:
            transcript = resolve_transcript(root, None, has_academic)
            if resume == transcript:
                raise HTTPException(422, "Resume and transcript must be separate files or one structured Markdown file")
        if request.transcript_metadata is not None and (not has_academic or (transcript is None and not bundled)):
            raise HTTPException(422, "transcript_metadata requires an academic search with a transcript")
        try:
            defaults = load_preferences(root)
            preferences = Preferences.model_validate(
                defaults.model_dump() | request.details.preferences.model_dump(exclude_unset=True)
            )
        except (OSError, ValueError, yaml.YAMLError) as error:
            raise HTTPException(500, "Could not load config/candidate_preferences.yaml") from error

        run_id = http_request.state.run_id
        directory = runs / str(run_id)
        collection = collections / f"collection-{request.collection_id}.csv" if request.collection_id else None
        try:
            report, count = await run(
                root, resume, set(request.portals), kind, not request.use_llm,
                settings=settings, preferences=preferences, output_directory=directory, countries=countries,
                transcript_path=transcript, enrich_academic=request.enrich_academic,
                transcript_metadata=request.transcript_metadata,
                collection=collection, batch_size=request.batch_size or 100,
                title_contains=tuple(request.details.title_contains),
            )
        except (ValidationError, yaml.YAMLError) as error:
            raise HTTPException(422, "Invalid local crawler configuration") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            raise HTTPException(500, "Could not read local inputs or write run outputs") from error
        csv_path = (directory / "opportunities.csv").relative_to(root).as_posix()
        report_path = (directory / "run_report.json").relative_to(root).as_posix()
        return RunResult(
            run_id=run_id, status=report["status"], rows_exported=count, portals=list(report["portals"]),
            csv_path=csv_path, report_path=report_path,
            csv_url=f"/v1/runs/{run_id}/csv", report_url=f"/v1/runs/{run_id}/report",
            collection_id=request.collection_id,
            collection_csv_path=collection.relative_to(root).as_posix() if collection else None,
            collection_csv_url=f"/v1/collections/{request.collection_id}/csv" if collection else None,
            collection_rows_added=report.get("collection_rows_added"),
            collection_listings_added=report.get("collection_listings_added"),
        )

    @app.get("/v1/collections/{collection_id}/csv", response_class=FileResponse,
             responses={200: {"content": {"text/csv": {}}}})
    def download_collection(collection_id: CollectionId) -> FileResponse:
        path = collections / f"collection-{collection_id}.csv"
        if not path.is_file():
            raise HTTPException(404, "Collection not found")
        return FileResponse(path, filename=path.name, media_type="text/csv")

    def output(run_id: UUID, filename: str, media_type: str) -> FileResponse:
        directory = runs / str(run_id)
        if not (directory / "opportunities.csv").is_file() or not (directory / "run_report.json").is_file():
            raise HTTPException(404, "Completed run not found")
        return FileResponse(directory / filename, filename=filename, media_type=media_type)

    @app.get("/v1/runs/{run_id}/csv", response_class=FileResponse, responses={200: {"content": {"text/csv": {}}}})
    def download_csv(run_id: UUID) -> FileResponse:
        return output(run_id, "opportunities.csv", "text/csv")

    @app.get("/v1/runs/{run_id}/report", response_class=FileResponse,
             responses={200: {"content": {"application/json": {}}}})
    def download_report(run_id: UUID) -> FileResponse:
        return output(run_id, "run_report.json", "application/json")

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Serve the local Opportunity Crawler API.")
    parser.add_argument("--root", type=Path, default=Path("."), help="Project directory containing config and data")
    parser.add_argument("--port", type=int, default=8000, help="Local HTTP port (default: 8000)")
    args = parser.parse_args()
    try:
        configure_logging(args.root)
    except ValueError as error:
        parser.error(str(error))
    uvicorn.run(create_app(args.root), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
