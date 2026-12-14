from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from crawler.adapters.base import ParsedDetail
from crawler.config import GatewaySettings, SearchSettings
from crawler.db import State
from crawler.llm.client import Gateway
from crawler.llm.extractor import verified
from crawler.models.extraction import Evidence, Rubric, RubricDimension, WorkFacts


async def test_gateway_budget_cache_and_environment_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "environment-secret-not-for-gateway")
    assert GatewaySettings.from_dotenv(tmp_path) is None
    (tmp_path / ".env").write_text(
        "LLM_API_KEY=local-file-only\nLLM_BASE_URL=https://example.org/v1\n"
        "LLM_EXTRACTION_MODEL=fact-model-v1\nLLM_SCORING_MODEL=score-model-v1\n", encoding="utf-8")
    settings = GatewaySettings.from_dotenv(tmp_path)
    assert settings is not None
    assert settings.api_key.get_secret_value() == "local-file-only"
    state = State(tmp_path / "state.db", tmp_path / "raw")
    gateway = Gateway(settings, SearchSettings(portals={}, max_llm_calls_per_run=1), state)
    dimension = RubricDimension(score=3, rationale="Insufficient evidence")
    answer = Rubric(subject_fit=dimension, preparation=dimension, goals_fit=dimension)
    assert gateway.client is not None
    create = AsyncMock(return_value=SimpleNamespace(
        usage=None, choices=[SimpleNamespace(finish_reason="stop",
                                             message=SimpleNamespace(refusal=None, content=answer.model_dump_json()))],
    ))
    monkeypatch.setattr(gateway.client.chat.completions, "create", create)
    try:
        assert await gateway.complete("rubric", Rubric, "rubric instructions", "inputs", 300) == answer
        assert await gateway.complete("rubric", Rubric, "rubric instructions", "inputs", 300) == answer
        assert await gateway.complete("rubric", Rubric, "rubric instructions", "other inputs", 300) is None
    finally:
        await gateway.close()
    create.assert_awaited_once()
    request = create.call_args.kwargs
    assert request["model"] == "score-model-v1" and request["temperature"] == 0
    assert request["response_format"]["json_schema"]["strict"]
    assert gateway.metrics["rubric_cache_hits"] == 1
    assert gateway.metrics["rubric_budget_skips"] == 1


async def test_gateway_schema_hint_preserves_strict_validation(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "LLM_API_KEY=local-file-only\nLLM_BASE_URL=https://example.org/v1\n"
        "LLM_EXTRACTION_MODEL=fact-model-v1\nLLM_SCORING_MODEL=score-model-v1\n"
        "LLM_SCHEMA_IN_PROMPT=true\n", encoding="utf-8",
    )
    settings = GatewaySettings.from_dotenv(tmp_path)
    assert settings is not None and settings.schema_in_prompt
    gateway = Gateway(settings, SearchSettings(portals={}), State(tmp_path / "state.db", tmp_path / "raw"))
    assert gateway.client is not None
    dimension = RubricDimension(score=3, rationale="Evidence")
    answer = Rubric(subject_fit=dimension, preparation=dimension, goals_fit=dimension)
    message = SimpleNamespace(refusal=None, content=f"```json\n{answer.model_dump_json()}\n```")
    create = AsyncMock(return_value=SimpleNamespace(
        usage=None, choices=[SimpleNamespace(finish_reason="stop", message=message)],
    ))
    monkeypatch.setattr(gateway.client.chat.completions, "create", create)
    try:
        assert await gateway.complete("rubric", Rubric, "instructions", "payload", 550) == answer
        request = create.call_args.kwargs
        assert '"subject_fit"' in request["messages"][0]["content"]
        assert request["response_format"]["json_schema"]["strict"] is True
        message.content = '```json\n{"subject_fit":3}\n```'
        assert await gateway.complete("rubric", Rubric, "instructions", "new payload", 550) is None
        assert gateway.metrics["rubric_errors"] == 1
    finally:
        await gateway.close()


def test_claims_require_quotes_for_the_correct_field():
    detail = ParsedDetail(WorkFacts(title="Example"), "We cannot sponsor. Salary is EUR 70000 per year.")
    proposed = WorkFacts(
        sponsorship="yes", salary_min=70000, salary_currency="EUR", salary_period="annual",
        evidence=[Evidence(field="sponsorship", quote="We cannot sponsor."),
                  Evidence(field="salary", quote="Salary is EUR 70000 per year.")],
    )
    facts = verified(detail, proposed)
    assert facts.sponsorship == "unknown"
    assert facts.salary_min == 70000
    assert facts.salary_period == "annual"


def test_seen_bounds_and_raw_cache(tmp_path):
    state = State(tmp_path / "state.db", tmp_path / "raw")
    now = datetime(2026, 12, 13, tzinfo=UTC)
    old = datetime(2025, 12, 13, tzinfo=UTC)
    url = "https://example.org/a"
    assert state.seen("demo", "record", url, now) == (now, now)
    assert state.seen("demo", "record", url, old) == (old, now)
    final_url = "https://example.org/canonical"
    state.store_page("demo", "record", url, b"{}", "application/json", effective_url=final_url)
    assert state.cached_page("demo", "record", url, 1) == (b"{}", "application/json", final_url)
    assert state.cached_page("demo", "record", url, 0) is None
