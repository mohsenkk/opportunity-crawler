import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import httpx
from pydantic import HttpUrl, ValidationError

from crawler.academic import AcademicEnrichment, enrich
from crawler.adapters.base import BasePortalAdapter, Listing
from crawler.adapters.registry import REGISTRY
from crawler.config import GatewaySettings, PortalSettings, SearchSettings, load_config, load_preferences
from crawler.db import State, digest
from crawler.export.csv_exporter import collection_sources, export, load_column_map
from crawler.http import FetchError, Page, PortalHTTP
from crawler.llm.client import Gateway
from crawler.llm.extractor import extract, iso_date
from crawler.llm.rubric_evaluator import evaluate
from crawler.models.extraction import AcademicFacts, Intake, WorkFacts
from crawler.models.opportunity import Kind, UnifiedOpportunity
from crawler.models.profile import CandidateProfile, Preferences
from crawler.profile.builder import build_profile
from crawler.profile.parser import embedded_transcript
from crawler.profile.transcript import Transcript, TranscriptMetadata, parse_markdown_transcript, read_transcript
from crawler.scoring.engine import score_opportunity
from crawler.scoring.sponsors import SponsorRegisters


logger = logging.getLogger(__name__)


@dataclass
class Coverage:
    status: str = "ok"
    discovered: int = 0
    fetched: int = 0
    raw_cache_hits: int = 0
    parsed: int = 0
    rows: int = 0
    already_collected: int = 0
    title_filtered: int = 0
    errors: Counter[str] = field(default_factory=Counter)


def failure(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, FetchError):
        return str(error)
    return type(error).__name__


async def rows_for_listing(
    listing: Listing, page: Page, adapter: BasePortalAdapter, candidate: CandidateProfile,
    state: State, sponsors: SponsorRegisters, gateway: Gateway, now: datetime,
    countries: frozenset[str], *, http: PortalHTTP, transcript: Transcript | None = None,
    enrich_academic: bool = False,
) -> list[UnifiedOpportunity]:
    detail = adapter.parse_structured(page, listing)
    if not detail.text and not detail.facts.description:
        raise FetchError("no recognizable detail content")
    raw_country = (detail.country or "").upper()
    country = raw_country if len(raw_country) == 2 and raw_country.isascii() and raw_country.isalpha() else adapter.country
    if country == "UK":
        country = "GB"
    if countries and country not in countries:
        return []
    facts = await extract(detail, gateway)
    if not facts.title or not facts.title.strip():
        raise FetchError("no listing title")
    facts.evidence = [item.model_copy(update={"source_url": item.source_url or page.url}) for item in facts.evidence]
    supplemental = AcademicEnrichment(application_url=detail.application_url)
    if isinstance(facts, AcademicFacts) and (enrich_academic or transcript is not None):
        facts, supplemental = await enrich(facts, detail, page, listing, adapter, http, gateway, transcript, enrich_academic)
    rubric = await evaluate(facts, candidate, gateway)
    first, last = state.seen(adapter.name, listing.record_id, listing.url, now)
    work = isinstance(facts, WorkFacts)
    hit = sponsors.lookup(country, facts.organization) if work else None
    intakes: list[Intake | None] = list(facts.intakes) if isinstance(facts, AcademicFacts) and facts.intakes else [None]
    rows = []
    for intake in intakes:
        name = " ".join(intake.name.split()) if intake else None
        start = iso_date(intake.start_date) if intake else None
        # A generic deadline cannot safely be assigned to multiple admissions windows.
        deadline = iso_date(intake.deadline) if intake else None
        opening = iso_date(intake.application_open_date) if intake else None
        if not deadline and len(intakes) == 1:
            deadline = iso_date(facts.deadline)
        if not opening and len(intakes) == 1:
            opening = iso_date(facts.application_open_date)
        if opening and deadline and opening > deadline:
            opening = None
        score = score_opportunity(facts, candidate, rubric, country, name, deadline, now.date())
        row_key = f"{adapter.name}:{listing.record_id}:{(name or '').casefold()}:{start or ''}"
        rows.append(UnifiedOpportunity(
            opportunity_id=digest(row_key)[:32], opportunity_type=adapter.kind,
            title=facts.title, organization=facts.organization, country=country,
            location=facts.location, source_name=adapter.name, source_record_id=listing.record_id,
            source_url=HttpUrl(listing.url), application_url=HttpUrl(supplemental.application_url) if supplemental.application_url else None,
            description=facts.description, intake=name, start_date=start, application_deadline=deadline,
            program_level=(facts.program_level or "master") if isinstance(facts, AcademicFacts) else None,
            teaching_language=facts.language if isinstance(facts, AcademicFacts) else None,
            degree_required=facts.degree_required if isinstance(facts, AcademicFacts) else None,
            ielts_minimum=facts.ielts_minimum if isinstance(facts, AcademicFacts) else None,
            tuition_amount=facts.tuition_amount if isinstance(facts, AcademicFacts) else None,
            tuition_currency=facts.tuition_currency if isinstance(facts, AcademicFacts) else None,
            tuition_period=facts.tuition_period if isinstance(facts, AcademicFacts) else None,
            employment_type=facts.employment_type if work else None,
            remote=facts.remote if work else "unknown",
            salary_min=facts.salary_min if work else None, salary_max=facts.salary_max if work else None,
            salary_currency=facts.salary_currency if work else None, salary_period=facts.salary_period if work else None,
            min_years_experience=facts.min_years_experience if work else None,
            skills=facts.skills, international_eligible=facts.international_eligible,
            sponsorship=facts.sponsorship if work else "unknown", family_route=facts.family_route,
            sponsor_register_match=hit.status if hit else "not_checked", sponsor_register_name=hit.name if hit else None,
            score=score.points, eligibility=score.eligibility, budget_status=score.budget_status,
            score_rationale=score.rationale, evidence=facts.evidence, first_seen_at=first, last_seen_at=last,
            application_open_date=opening,
            application_fee_eur=facts.application_fee_eur if isinstance(facts, AcademicFacts) else None,
            university_url=HttpUrl(supplemental.university_url) if supplemental.university_url else None,
            university_check_status=supplemental.university_check_status if not work else None,
            university_verified_fields=list(dict.fromkeys(supplemental.university_verified_fields)),
            university_conflicts=supplemental.university_conflicts,
            requirements_pdf_urls=[HttpUrl(url) for url in supplemental.requirements_pdf_urls],
            requirements_pdf_status=supplemental.requirements_pdf_status,
            requirements_match_percent=supplemental.compatibility.percent if supplemental.compatibility else None,
            transcript_compatibility=supplemental.compatibility.status if supplemental.compatibility else None,
            compatibility_notes=list(supplemental.compatibility.notes) if supplemental.compatibility else [],
            original_description=supplemental.original_description,
            description_translation_status=supplemental.description_translation_status,
        ))
    return rows


def select_portals(
    settings: SearchSettings, selected: set[str], kind: Kind | None,
    countries: frozenset[str] = frozenset(),
) -> dict[str, PortalSettings]:
    unknown = (set(settings.portals) | selected) - set(REGISTRY)
    if unknown:
        raise ValueError(f"Unknown portals: {', '.join(sorted(unknown))}")
    matches = {
        name: options for name, options in settings.portals.items()
        if (options.enabled or name in selected) and (not selected or name in selected)
        and (kind is None or REGISTRY[name].kind == kind)
        and (not countries or REGISTRY[name].country in countries)
    }
    if not matches:
        raise ValueError("No matching portals are configured")
    return matches


async def run(
    root: Path, resume: Path, selected: set[str], kind: Kind | None, offline_llm: bool,
    *, settings: SearchSettings | None = None, preferences: Preferences | None = None,
    output_directory: Path | None = None, countries: frozenset[str] = frozenset(),
    transcript_path: Path | None = None, enrich_academic: bool = False,
    transcript_metadata: TranscriptMetadata | None = None,
    collection: Path | None = None, batch_size: int = 100,
    title_contains: tuple[str, ...] = (),
) -> tuple[dict, int]:
    now = datetime.now(UTC)
    started = monotonic()
    if settings is None:
        settings = load_config(root / "config/search_filters.yaml", SearchSettings)
    matches = select_portals(settings, selected, kind, countries)
    collected = collection_sources(collection) if collection is not None else set()
    known_by_source = Counter(source for source, _ in collected)
    column_map = load_column_map(root / "config/hub_column_map.yaml")
    gateway_settings = None if offline_llm else GatewaySettings.from_dotenv(root)
    logger.info("Crawl started mode=%s sources=%d collection=%s llm=%s",
                kind or "both", len(matches), collection is not None, gateway_settings is not None)
    logger.debug("Crawl limits selected_portals=%s countries=%s batch_size=%s title_filters=%d cache_ttl_hours=%s",
                 list(matches), sorted(countries), batch_size if collection is not None else None,
                 len(title_contains), settings.cache_ttl_hours)
    data = root / "data"
    sponsors = SponsorRegisters(data / "reference")
    profile_directory = output_directory if output_directory is not None else data / "cache"
    if preferences is None:
        preferences = load_preferences(root)
    logger.info("Preparing resume profile locally")
    candidate = build_profile(resume, preferences, profile_directory / "profile.json")
    transcript = None
    if any(REGISTRY[name].kind == "academic" for name in matches):
        if transcript_path is not None:
            transcript_started = monotonic()
            logger.info("Reading transcript locally (OCR if needed)")
            transcript = await asyncio.to_thread(read_transcript, transcript_path)
            logger.info("Transcript ready elapsed_s=%.2f", monotonic() - transcript_started)
        elif (bundled := embedded_transcript(resume)) is not None:
            transcript = parse_markdown_transcript(bundled)
            logger.info("Transcript loaded locally from Markdown; PDF and OCR skipped")
        if transcript is not None and transcript_metadata is not None:
            overrides = transcript_metadata.model_dump(exclude_none=True)
            keys = {"degree_field": "degree_field", "overall_grade": "grade", "grade_scale": "scale"}
            transcript = replace(transcript, **{keys[key]: value for key, value in overrides.items()})
    state = State(data / "state.db", data / "cache/raw")
    gateway = Gateway(gateway_settings, settings, state)
    coverage: dict[str, Coverage] = {}
    rows: list[UnifiedOpportunity] = []
    remaining = batch_size
    phrases = tuple(phrase.casefold() for phrase in title_contains)
    try:
        async with httpx.AsyncClient(
            http2=True, timeout=settings.timeout_seconds, trust_env=False,
            headers={"User-Agent": settings.user_agent, "Accept": "text/html, application/json;q=0.9"},
        ) as client:
            http = PortalHTTP(client, settings)
            for name, options in matches.items():
                if collection is not None and remaining <= 0:
                    break
                limit = min(options.max_records, remaining) if collection is not None else options.max_records
                # Scan beyond already collected IDs while keeping the configured page ceiling.
                scan_limit = limit + known_by_source[name]
                # Portal keywords often search descriptions too. Inspect later titles up to the page ceiling.
                if phrases:
                    scan_limit = max(scan_limit, 3000)
                scan = options.model_copy(update={"max_records": scan_limit})
                adapter = REGISTRY[name](scan)
                metrics = coverage[name] = Coverage()
                listings: list[Listing] = []
                portal_started = monotonic()
                logger.info("Portal discovery started portal=%s limit=%d max_pages=%d", name, limit, options.max_pages)
                try:
                    async for listing in adapter.discover(http):
                        if (name, listing.record_id) in collected:
                            metrics.already_collected += 1
                            continue
                        if phrases and not any(phrase in listing.title.casefold() for phrase in phrases):
                            metrics.title_filtered += 1
                            continue
                        listings.append(listing)
                        state.seen(adapter.name, listing.record_id, listing.url, now)
                        if len(listings) >= limit:
                            break
                except (FetchError, httpx.HTTPError, ValueError) as error:
                    metrics.errors["discovery: " + failure(error)] += 1
                    logger.info("Portal discovery incomplete portal=%s reason=%s", name, failure(error))
                metrics.discovered = len(listings)
                logger.info("Portal discovery finished portal=%s selected=%d previously_collected=%d title_filtered=%d elapsed_s=%.2f",
                            name, metrics.discovered, metrics.already_collected, metrics.title_filtered, monotonic() - portal_started)
                for start in range(0, len(listings), settings.concurrency):
                    batch = listings[start:start + settings.concurrency]
                    logger.info("Processing portal batch portal=%s listings=%d-%d total=%d",
                                name, start + 1, start + len(batch), metrics.discovered)
                    pages = await asyncio.gather(*(
                        adapter.fetch_detail(http, state, listing, settings.cache_ttl_hours)
                        for listing in batch
                    ), return_exceptions=True)
                    for listing, result in zip(batch, pages, strict=True):
                        record_id = listing.record_id[:120]
                        if isinstance(result, (FetchError, httpx.HTTPError, ValueError)):
                            metrics.errors["detail: " + failure(result)] += 1
                            logger.debug("Detail failed portal=%s record=%r reason=%s", name, record_id, failure(result))
                            continue
                        if isinstance(result, BaseException):
                            raise result
                        page, cached = result
                        metrics.raw_cache_hits += int(cached)
                        metrics.fetched += int(not cached)
                        detail_started = monotonic()
                        logger.debug("Parsing and scoring listing portal=%s record=%r cached=%s", name, record_id, cached)
                        try:
                            additions = await rows_for_listing(
                                listing, page, adapter, candidate, state, sponsors, gateway, now, countries,
                                http=http, transcript=transcript, enrich_academic=enrich_academic,
                            )
                        except (FetchError, ValidationError, ValueError) as error:
                            metrics.errors["parse: " + failure(error)] += 1
                            logger.debug("Listing failed portal=%s record=%r reason=%s", name, record_id, failure(error))
                            continue
                        metrics.parsed += 1
                        metrics.rows += len(additions)
                        logger.debug("Listing finished portal=%s record=%r rows=%d elapsed_s=%.2f",
                                     name, record_id, len(additions), monotonic() - detail_started)
                        rows.extend(additions)
                        remaining -= bool(additions)
                if metrics.errors:
                    metrics.status = "partial" if metrics.parsed else "failed"
                elif not metrics.discovered:
                    metrics.status = "empty"
                logger.info("Portal finished portal=%s status=%s parsed=%d rows=%d fetched=%d cached=%d errors=%d elapsed_s=%.2f",
                            name, metrics.status, metrics.parsed, metrics.rows, metrics.fetched,
                            metrics.raw_cache_hits, sum(metrics.errors.values()), monotonic() - portal_started)
    finally:
        await gateway.close()
    llm_failed = any(value and key.endswith(("_errors", "_invalid_responses"))
                     for key, value in gateway.metrics.items())
    report = {
        "started_at": now.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "status": "partial" if llm_failed or any(item.errors for item in coverage.values()) else "ok",
        "portals": {name: {
            "status": result.status, "discovered": result.discovered, "fetched": result.fetched,
            "raw_cache_hits": result.raw_cache_hits, "parsed": result.parsed, "rows": result.rows,
            "already_collected": result.already_collected,
            "title_filtered": result.title_filtered,
            "errors": dict(result.errors),
        } for name, result in coverage.items()},
        "llm": {"enabled": gateway_settings is not None, "max_calls": settings.max_llm_calls_per_run,
                "max_estimated_tokens": settings.max_estimated_tokens_per_run, **gateway.metrics},
    }
    logger.info("Writing CSV and run report collection=%s", collection is not None)
    with state.connection() as conn:
        # Serialize output publication across concurrent invocations for the same project.
        conn.execute("BEGIN IMMEDIATE")
        count = export(output_directory if output_directory is not None else data / "output", rows, column_map, report,
                       collection=collection)
    logger.info("Crawl finished status=%s rows=%d collection_rows_added=%s llm_calls=%d llm_issues=%d llm_budget_skips=%d elapsed_s=%.2f",
                report["status"], count, report.get("collection_rows_added"), gateway.metrics["calls"],
                sum(value for key, value in gateway.metrics.items() if key.endswith(("_errors", "_invalid_responses"))),
                sum(value for key, value in gateway.metrics.items() if key.endswith("_budget_skips")), monotonic() - started)
    return report, count
