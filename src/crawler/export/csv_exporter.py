import csv
import hashlib
import io
import json
from pathlib import Path

from crawler.config import read_yaml
from crawler.files import atomic_write
from crawler.models.opportunity import UnifiedOpportunity


def load_column_map(path: Path) -> dict[str, str]:
    mapping = read_yaml(path) if path.is_file() else {}
    fields = UnifiedOpportunity.model_fields
    if set(mapping) - set(fields):
        raise ValueError("column map contains unknown canonical fields")
    if any(not isinstance(value, str) or not value.strip() for value in mapping.values()):
        raise ValueError("column aliases must be nonempty strings")
    headers = [mapping.get(key, key) for key in fields]
    if len({header.strip().casefold() for header in headers}) != len(headers):
        raise ValueError("column aliases collide with another output header")
    return mapping


def safe_cell(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def collection_sources(path: Path) -> set[tuple[str, str]]:
    if not path.is_file():
        return set()
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != list(UnifiedOpportunity.model_fields):
            raise ValueError("Collection CSV headers do not match the current schema")
        sources = set()
        for row in reader:
            if None in row or not row["source_name"] or not row["source_record_id"]:
                raise ValueError("Collection CSV contains a malformed row")
            sources.add((row["source_name"], row["source_record_id"]))
        return sources


def csv_bytes(rows: list[UnifiedOpportunity], headers: list[str] | None = None) -> bytes:
    fields = list(UnifiedOpportunity.model_fields)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    if headers is not None:
        writer.writerow(headers)
    for row in rows:
        values = row.model_dump(mode="json")
        writer.writerow([safe_cell(values[key]) for key in fields])
    return buffer.getvalue().encode("utf-8")


def append_collection(path: Path, rows: list[UnifiedOpportunity]) -> tuple[int, int]:
    # The caller holds the project database write lock across the read and replacement.
    exists = path.is_file()
    seen = collection_sources(path)
    new_rows = [row for row in rows if (row.source_name, row.source_record_id) not in seen]
    if exists:
        content = path.read_bytes()
        if new_rows:
            separator = b"" if content.endswith(b"\n") else b"\r\n"
            atomic_write(path, content + separator + csv_bytes(new_rows))
    else:
        atomic_write(path, csv_bytes(new_rows, list(UnifiedOpportunity.model_fields)))
    return len(new_rows), len({(row.source_name, row.source_record_id) for row in new_rows})


def export(
    directory: Path, rows: list[UnifiedOpportunity], mapping: dict[str, str], report: dict,
    collection: Path | None = None,
) -> int:
    unique: dict[str, UnifiedOpportunity] = {}
    aliases: dict[tuple[str, str, str, str, str, str, str], str] = {}
    for row in sorted(rows, key=lambda x: (x.source_name, x.source_record_id, x.opportunity_id)):
        row = UnifiedOpportunity.model_validate(row.model_dump())
        key = row.opportunity_id
        if row.application_url and row.organization:
            identity = (row.opportunity_type, str(row.application_url), row.title.casefold(),
                        row.organization.casefold(), (row.location or "").casefold(),
                        (row.intake or "").casefold(), str(row.start_date or ""))
            existing_key = aliases.get(identity)
            if existing_key and unique[existing_key].source_name != row.source_name:
                key = existing_key
            else:
                aliases[identity] = key
        current = unique.get(key)
        if current:
            better = max((current, row), key=lambda x: (len(x.evidence), bool(x.description), x.score))
            row = better.model_copy(update={
                "opportunity_id": key,
                "first_seen_at": min(current.first_seen_at, row.first_seen_at),
                "last_seen_at": max(current.last_seen_at, row.last_seen_at),
            })
        unique[key] = row
    fields = list(UnifiedOpportunity.model_fields)
    ordered = sorted(unique.values(), key=lambda row: (-row.score, row.opportunity_type,
                                                       row.title.casefold(), row.opportunity_id))
    payload = csv_bytes(ordered, [mapping.get(key, key) for key in fields])
    report.update(rows_exported=len(ordered), duplicate_rows=len(rows) - len(ordered),
                  csv_sha256=hashlib.sha256(payload).hexdigest())
    atomic_write(directory / "opportunities.csv", payload)
    if collection is not None:
        report["collection_rows_added"], report["collection_listings_added"] = append_collection(collection, ordered)
    atomic_write(directory / "run_report.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return len(ordered)
