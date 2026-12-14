# Local opportunity crawler

A Python 3.11+ crawler with a local HTTP API and CLI. It finds academic programs
and jobs, ranks them against a local resume, and exports CSV for Application Hub.
API runs can also compare a local transcript with published admissions requirements
and append new results to a saved collection.

## Local API: search without editing YAML

Put one resume in `data/input` or pass its filename as `resume` in the request.
From the project directory, with Python 3.11+ and your virtual environment active:

```console
python -m pip install -e ".[api]"
python -m crawler.api
```

The server listens on `127.0.0.1:8000`. Open [the API UI](http://127.0.0.1:8000/docs)
to submit requests or inspect the OpenAPI contract. Use `GET /v1/portals` to list
configured sources; `?mode=work&country=CA` filters that list.

Send the following JSON to `POST /v1/runs` (save it as `search.json` for the
command below):

```json
{
  "mode": "work",
  "countries": ["CA", "NL"],
  "details": {
    "queries": ["data analyst", "business intelligence analyst"],
    "max_pages": 1,
    "max_records": 10,
    "portals": {"eures_nl": {"filters": {"sortSearch": "BEST_MATCH"}}},
    "preferences": {"requires_sponsorship": true}
  }
}
```

```powershell
curl.exe -sS -H "Content-Type: application/json" --data-binary "@search.json" http://127.0.0.1:8000/v1/runs
```

Use `curl` instead of `curl.exe` on macOS/Linux. Modes are `academic`, `work`,
and `both` (default). `countries` uses uppercase two-letter codes (use `GB` for
the UK); omit it for all countries. A top-level `portals` list optionally narrows
the selection or explicitly enables a normally disabled portal for that run.
`details.portals` changes only selected portals: those fields take precedence
over shared `details`, which take precedence over YAML defaults. A portal's
`filters` object accepts string values interpreted by that portal and replaces
its default filter map. `details.preferences` changes scoring preferences, not
which records are fetched. Omitted preferences keep their defaults. Set
`details.cache_ttl_hours` to `0` to refetch listing details. The API defaults to
no LLM; use `"use_llm": true` with a configured gateway to enable it.

The POST waits for the crawl and returns HTTP 201 with the count, status, local
paths and download URLs. `partial` means a portal or model operation reported an
error; the CSV may still contain usable rows. `ok` does not mean that all fields
were available or that the LLM ran. Each run saves its files separately under
`data/output/api/<run_id>/`; `GET /v1/runs/<run_id>/csv` and
`GET /v1/runs/<run_id>/report` download the same files. No YAML files are edited,
and the CLI still writes to its original output paths.

See the [Persian step-by-step guide](user-guide.fa.html#api) for runnable examples.

### Terminal logs

Set `LOG_LEVEL=INFO` in the project `.env` for request progress, local profile
and transcript loading, portal discovery, batch counts, and export summaries.
Use `LOG_LEVEL=DEBUG` for individual listings, cache activity, HTTP status codes,
university and PDF checks, and model-call diagnostics. Restart the API after
changing the level; for the CLI it is read on the next `run`. Each API crawl log
includes the same run ID as the response. These logs don't include API keys,
document contents, or full request/response payloads.

### Academic evidence and accumulating collections

Keep `resume.pdf` and the optional transcript PDF in `data/input/`. Academic API
runs auto-detect `bachelor-grades.pdf`, `bachelor_grades.pdf`, or the older filename
`bachelor_graddes.pdf` if exactly one is present. Send `transcript` with the file
name if using another name or if multiple recognized files are present. The
transcript and its extracted personal data stay local. AI-assisted enrichment
can use the **public** program page and admissions PDFs, not the private transcript.
For scans and PDFs with vector-outlined text, install the optional local OCR
dependencies: `python -m pip install -e ".[api,ocr]"`. The OCR renderer and
recognizer run on the local machine, with no document upload.
If OCR cannot read a value you can verify in your transcript, optional
`transcript_metadata` fields (`degree_field`, `overall_grade`, `grade_scale`)
override just those inputs. Scales are `de`, `gpa4`, `out_of_20`, and `percent`.
To use one Markdown file instead of two PDFs, put the CV first and add a
`## Bachelor's transcript` section at the end. Put the degree field and grade
scale in that section (for example, `Overall GPA: 15 out of 20`) and use tables
with `Course title | Credits | Grade | Effect` headers. For such a file, send
only `"resume": "resume-academic.md"` and omit `transcript`. The server reads
the two sections locally and skips the default transcript PDF and OCR. Grade
table rows without a numeric grade or marked as excluded from counted units
are retained in the source file but are not used as matched courses.
For example, use `"transcript_metadata": {"grade_scale": "out_of_20"}` only if the
transcript's scale is documented as 0–20. A grade threshold is compared only if
both scales are known and match; no conversion is attempted. `requirements_match_percent`
is the share of named prerequisites matched to courses on the transcript. For
example, three matches out of four give 75%; that is not an admission probability.
The percentage is blank when there isn't enough information to compare, not zero.

For academic API runs, program links can be checked on the public university site
(`enrich_academic: false` disables following the university site). The crawler
fills documented missing data, records agreements in `university_verified_fields`,
and shows discrepancies in `university_conflicts` without silently overwriting
catalogue values. `application_open_date` is when applications open;
`application_deadline` is when they close; `start_date` is the program start.
`application_fee_eur` is a documented EUR application fee distinct from tuition
and semester charges. If relevant values aren't public, consistent, or in EUR,
they are left blank. With `use_llm: true`, German descriptions are translated to
English when possible, preserving `original_description` and recording the
translation status. DAAD searches Master's programs by default and accepts
`bachelor`, `master`, and `doctorate` under `details.portals.daad_de.program_levels`.

To build a collection, send `collection_id` and optionally `batch_size` on
`POST /v1/runs`. Save this example as `collection-search.json` if you want to run
the PowerShell commands below. It assumes the AI gateway is configured and uses
the filename `bachelor-grades.pdf`:

```json
{
  "mode": "academic",
  "countries": ["DE"],
  "portals": ["daad_de"],
  "resume": "resume.pdf",
  "transcript": "bachelor-grades.pdf",
  "collection_id": "de-data-analytics",
  "batch_size": 100,
  "use_llm": true,
  "details": {
    "queries": ["Data Analytics"],
    "title_contains": ["Data Analytics", "Data and Analytics"],
    "portals": {"daad_de": {"program_levels": ["master"]}}
  }
}
```

```powershell
$api = 'http://127.0.0.1:8000'
$body = Get-Content -LiteralPath 'collection-search.json' -Raw -Encoding utf8
$run = Invoke-RestMethod -Method Post -Uri "$api/v1/runs" -ContentType 'application/json' -Body $body
$run | Select-Object status, collection_listings_added, collection_rows_added, collection_csv_path
(Invoke-RestMethod "$api$($run.report_url)").llm
```

- **Continue a collection:** Reuse the same ID. You can change keywords or portal
  filters between runs. The crawler skips previously added `(source_name,
  source_record_id)` pairs and leaves every existing row unchanged, including
  scores and `last_seen_at`. For a fresh evaluation of existing listings after
  switching transcripts or models, omit the ID or use a new one.
- **Start a separate file:** Change `collection_id`, for example to `de-work-data`,
  and send `mode: work` with `make_it_in_de` and work-specific filters. Omit the
  transcript and DAAD overrides in that request. IDs are 1–64 characters: lowercase
  letters, digits, `_`, or `-`; the first character must be a letter or digit.
- **Read the counts:** `collection_listings_added` counts source listings and
  `collection_rows_added` includes distinct intakes. `batch_size` defaults to 100
  new listings across selected portals; `details.max_records` caps each portal
  independently. Collection runs default to up to 50 pages per source unless
  `max_pages` is set. Limited results, previously collected listings, or strict
  `details.title_contains` filters can produce smaller batches or none. The
  run report's `title_filtered` portal counter shows how many listings surfaced
  by the portal were excluded by the title filter.
- **Find the output:** `csv_path` is the single-run snapshot;
  `collection_csv_path` is the cumulative CSV at
  `data/output/collections/collection-<id>.csv`. Use `collection_csv_url` or
  `GET /v1/collections/<id>/csv` to download it. A collection uses canonical
  headers (not the Application Hub column aliases) and adds new rows after old
  ones instead of re-sorting the entire file.
- **Check model coverage:** In the run report, check `llm.enabled`, `*_calls`,
  `*_cache_hits`, `*_errors`, `*_invalid_responses`, and `*_budget_skips`. A model
  budget skip is not an error by itself. For a large AI-assisted batch, adjust
  `details.max_llm_calls_per_run` and `details.max_estimated_tokens_per_run` if needed.

| Academic CSV field | Meaning |
| --- | --- |
| `program_level` | `bachelor`, `master`, or `doctorate` for matching DAAD programs. `degree_required` is the **prior** qualification, not the level of the new program. |
| `application_open_date`, `application_deadline`, `start_date` | Opening date for submissions, deadline, and start of the program or intake. |
| `application_fee_eur`, `tuition_amount` | Application fee in EUR and separate tuition. A blank fee is unverified; `0` means the source explicitly said there is no fee or gave a zero fee. |
| `university_check_status`, `university_url` | Whether the linked page was checked, unverified, unavailable, not linked, or not checked. An inaccessible page is not a negative admissions decision. |
| `university_verified_fields`, `university_conflicts` | Fields confirmed or filled from the university page, and conflicting values. The catalogue value is kept on conflict. |
| `requirements_pdf_status`, `requirements_pdf_urls` | Linked documents and read status: `read`, `partial`, `unavailable`, or `not_linked`. A PDF may be unavailable even when the university page was checked. |
| `requirements_match_percent`, `transcript_compatibility`, `compatibility_notes` | Subject coverage, compatibility based on the requirements that could be compared, and the reasons. These do not replace the admissions decision or the separate `score` ranking. |
| `description`, `original_description`, `description_translation_status` | English for a successfully translated German description; otherwise the original description stays in `description`. Check `translated`, `unchanged`, or `unavailable`. |

## Quick start

Install Python 3.11 or newer, then run from the repository root in PowerShell:

~~~powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
New-Item -ItemType Directory -Force data/input,data/reference
# Place one resume PDF, DOCX, Markdown, or TXT file in data/input.
.\.venv\Scripts\python.exe -m crawler.cli profile
.\.venv\Scripts\python.exe -m crawler.cli run --no-llm
~~~

On macOS or Linux, use `python3 -m venv .venv` and `.venv/bin/python`.
If the input folder contains multiple resumes, pass `--resume path/to/resume.pdf`.
PDFs need readable text; perform OCR locally first if needed.

Use `opportunity-crawler portals` to list portal IDs after activating the virtual
environment. Restrict a run with `--kind academic` or `--kind work`. Repeat
`--portal PORTAL_ID` to select individual portals; explicit selections can
include portals disabled in the default configuration.

## Configuration and privacy

- **[Candidate preferences](config/candidate_preferences.yaml):** Set target
  intakes and ISO country codes, annual tuition budgets by currency, current and
  target IELTS scores, and whether sponsorship or a family route is required.
  Check the locally written profile; use the overrides if degree or experience
  was not parsed correctly.
- **[Search filters](config/search_filters.yaml):** Configure terms, portal
  parameters, discovery and listing limits, cache freshness and gateway budgets.
  Portal parameters are source-specific and can change. Portals disabled by
  default can be tested independently before enabling them for all runs.
- **[Hub column map](config/hub_column_map.yaml):** Map canonical field names to
  your app's headers. Canonical fields not listed in the map keep their names;
  the export does not drop unmapped columns. No Application Hub schema or
  Section 4 was supplied, so the defaults are defined in
  [UnifiedOpportunity](src/crawler/models/opportunity.py).
- **Optional gateway:** Copy [.env.example](.env.example) to `.env` and fill in
  the key, base URL and two model IDs. The crawler reads settings from that
  file only, not from shell environment variables. The gateway must
  support Chat Completions with strict JSON Schema, temperature zero, and
  `max_completion_tokens`. Without a key, or with `--no-llm`, native extraction
  and local scoring still run. Failed or limited gateway calls fall back to
  local processing and are counted in the report.

  For gateways that accept `response_format` but do not enforce the schema,
  `LLM_SCHEMA_IN_PROMPT=true` also puts it in the prompt. Strict local validation
  still applies. This option cannot fix an upstream HTTP 502; choose a model
  that can complete requests first.

The raw resume is never sent anywhere or copied into the crawl cache. The
parser redacts common identifiers locally. More importantly, gateway scoring
can see only an allowlisted skill vocabulary, enumerated degree, numeric
experience and IELTS values, and boolean requirements. It cannot see raw
resume excerpts, user-entered preference text, contact data, or file paths.
Extraction requests contain public listing content only. Portal search terms
are sent to the respective portals, not derived from the resume.

## Sources

| Portal ID | Discovery and detail |
| --- | --- |
| `daad_de` | DAAD Solr and official program HTML |
| `studienwahl_at` | Studienwahl English catalogue and program HTML; title keywords matched locally |
| `educanada_ca` | EduCanada public search form and catalogue summaries, with official university links |
| `studyinfo_fi` | Studyinfo search, program and implementation JSON |
| `univ_admissions_se` | University Admissions public admissions search JSON |
| `campusfrance_fr` | Campus France master's catalogue JSON; French subject keywords usually work best |
| `make_it_in_de` | BA Jobsuche API, with separate public BA HTML search when the API is unavailable; BA listings are not proof of sponsorship or inclusion in the Make it in Germany feed |
| `jobbank_ca` | Official foreign-candidate search and Job Bank RDFa details |
| `eures_nl` | Public EURES JSON filtered to Netherlands locations |
| `work_in_at` | Work in Austria Talent Hub Solr and job JSON, or separately permitted links in the public HTML |
| `jobs_ie` | JobsIreland public vacancy JSON, with a local keyword check |
| `govuk_jobs` | DWP Find a Job HTML and structured posting metadata |
| `work_in_fi` | Work in Finland public JSON summaries with links to the full ads |

In live smoke tests, 12 portals yielded records. DWP Find a Job returned HTTP
503 for its robots policy and is disabled by default; its live parsing could
not be verified. No paid gateway was used for the smoke tests.

The crawler honors robots exclusions and server delays. Catalogue discovery uses
configured portal hosts; academic enrichment may also follow public HTTPS links
found in a listing to a university page or admissions PDF. It never logs in or
bypasses a block. Browser rendering is
opt-in and restricted to sources that need it: install `.[browser]`, run
`python -m playwright install chromium`, and set the source's `browser: true`
if a supported client-rendered page does not expose a working public feed.

For optional sponsor hints, place `uk_sponsors.csv` / `nl_sponsors.csv` (or
the corresponding `.json`) in `data/reference`. CSV requires an organization
name column such as `name`, `Organisation Name`, or `Naam`; JSON accepts
a string array or a list of objects with those keys. Normalized exact matches
and conservative fuzzy matches are reported separately. A license match, an
EURES flag, or an invitation to apply internationally is **not** job-specific
visa sponsorship. Keep local register extracts current.

## Output and reruns

- `data/output/opportunities.csv`: default CLI output, UTF-8, one row per posting or academic
  program and documented intake. Includes stable IDs, source and application
  links when known, dates, fees or pay, eligibility, sponsor hints, score,
  rationale, source evidence, and first/last seen times. Lists are JSON within
  cells; unknown numbers/dates are blank. Formula-like text is escaped for
  spreadsheet imports.
- `data/output/run_report.json`: per-portal discovery, detail, coverage and
  errors; deduplication counts, gateway call/token budgets and CSV checksum.
  Exit code 1 means partial coverage; review the report before importing.
  Exit code 2 is a setup or input error.
- `data/state.db`, `data/cache/raw/`, `data/cache/profile.json`: local
  checkpoints, raw public payload versions, content-keyed LLM responses and
  redacted profile. A rerun searches live again and preserves sighting history.
  Set a positive `cache_ttl_hours` to reuse recently fetched details; LLM
  cache hits do not consume budget. A run snapshot includes only its own records;
  a collection keeps earlier results even if they disappear from discovery later.

Scoring combines local skill overlap (45 points), three discrete rubric
dimensions (35 points), and preferences (20 points). When no LLM rubric is
available it uses a neutral rubric baseline. Eligibility caps the score.
Unknown requirements do not imply eligibility. Tuition is compared only
against a matching annual currency budget (or explicit zero tuition); there
is no exchange-rate conversion, fee annualization from incomplete data, or
assumption about living costs. An IELTS target is not treated as an achieved
score.

Install `.[api,test]` and run `python -m pytest` to include the HTTP API fixture
tests. The suite does not call live portals or require a gateway key.
