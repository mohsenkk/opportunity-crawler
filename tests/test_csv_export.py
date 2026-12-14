import csv
import json
from datetime import UTC, datetime

import pytest
from pydantic import HttpUrl

from crawler.export.csv_exporter import export, load_column_map
from crawler.models.opportunity import UnifiedOpportunity


def test_unified_csv_mapping_unicode_and_deduplication(tmp_path):
    row = UnifiedOpportunity(
        opportunity_id="same", opportunity_type="academic", title="Économie", organization="=Untrusted",
        country="FR", source_name="campusfrance_fr", source_record_id="42",
        source_url=HttpUrl("https://example.org/program"), score=70, eligibility="unknown",
        budget_status="unknown", score_rationale=["First reason"],
        first_seen_at=datetime(2026, 11, 12, tzinfo=UTC), last_seen_at=datetime(2026, 12, 13, tzinfo=UTC),
    )
    mapping_path = tmp_path / "mapping.yaml"
    mapping_path.write_text("opportunity_type: type\n", encoding="utf-8")
    mapping = load_column_map(mapping_path)
    other = row.model_copy(update={"opportunity_id": "intake2", "intake": "Autumn 2027"})
    assert export(tmp_path, [row, row, other], mapping, {}) == 2
    with (tmp_path / "opportunities.csv").open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        assert len(reader.fieldnames) == len(UnifiedOpportunity.model_fields)
        assert all(result["type"] == "academic" and result["title"] == "Économie" for result in rows)
        assert rows[0]["organization"] == "'=Untrusted"
    report = json.loads((tmp_path / "run_report.json").read_text(encoding="utf-8"))
    assert report["duplicate_rows"] == 1
    assert len(report["csv_sha256"]) == 64


def test_reject_column_alias_collisions(tmp_path):
    path = tmp_path / "mapping.yaml"
    path.write_text("opportunity_type: title\n", encoding="utf-8")
    with pytest.raises(ValueError, match="collide"):
        load_column_map(path)
