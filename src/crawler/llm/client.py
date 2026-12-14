import json
import logging
import re
from collections import Counter
from time import monotonic
from typing import TypeVar

import httpx
from openai import AsyncOpenAI, OpenAIError
from pydantic import BaseModel, ValidationError

from crawler.config import GatewaySettings, SearchSettings
from crawler.db import State, digest

T = TypeVar("T", bound=BaseModel)
_JSON_FENCE = re.compile(r"\s*```(?:json)?\s*(.*?)\s*```\s*", re.IGNORECASE | re.DOTALL)
logger = logging.getLogger(__name__)


def structured_schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema(mode="validation")

    def normalize(node: object) -> None:
        if isinstance(node, dict):
            # Keep the transport schema within the widely supported subset.
            # Field bounds and patterns remain enforced by Pydantic on receipt.
            for constraint in ("default", "minLength", "maxLength", "pattern", "minimum",
                               "maximum", "minItems", "maxItems"):
                node.pop(constraint, None)
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for value in node.values():
                normalize(value)
        elif isinstance(node, list):
            for value in node:
                normalize(value)

    normalize(schema)
    return schema


class Gateway:
    def __init__(self, settings: GatewaySettings | None, limits: SearchSettings, state: State) -> None:
        self.settings = settings
        self.limits = limits
        self.state = state
        self.metrics: Counter[str] = Counter()
        self.client = AsyncOpenAI(
            api_key=settings.api_key.get_secret_value(), base_url=str(settings.base_url), max_retries=0,
            http_client=httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=40),
        ) if settings is not None else None

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()

    async def complete(
        self, stage: str, output: type[T], instructions: str, payload: str, completion_limit: int,
    ) -> T | None:
        if self.client is None or self.settings is None:
            return None
        model = self.settings.scoring_model if stage == "rubric" else self.settings.extraction_model
        schema = structured_schema(output)
        if self.settings.schema_in_prompt:
            schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
            instructions += (
                "\nReturn only one JSON object. No Markdown or prose. Follow this exact JSON Schema, "
                "including property names and nesting. Use null or unknown for unconfirmed fields when allowed. "
                "Schema:\n" + schema_text
            )
        wire = json.dumps([model, instructions, payload, schema], ensure_ascii=False, sort_keys=True)
        cache_key = digest(str(self.settings.base_url) + "\n" + stage + "\n" + wire)
        cached = self.state.get_llm(cache_key, output)
        if cached is not None:
            self.metrics[f"{stage}_cache_hits"] += 1
            logger.debug("LLM cache hit stage=%s", stage)
            return cached
        # UTF-8 bytes conservatively bound ordinary text tokenization; include schema,
        # message overhead and the requested output allowance. This is not gateway billing.
        estimate = len(wire.encode()) + 256 + completion_limit
        if (self.metrics["calls"] >= self.limits.max_llm_calls_per_run or
                self.metrics["reserved_estimated_tokens"] + estimate > self.limits.max_estimated_tokens_per_run):
            self.metrics[f"{stage}_budget_skips"] += 1
            logger.debug("LLM skipped for run budget stage=%s estimated_tokens=%d", stage, estimate)
            return None
        # No await precedes this reservation, so parallel tasks cannot overbook.
        self.metrics["calls"] += 1
        self.metrics[f"{stage}_calls"] += 1
        self.metrics["reserved_estimated_tokens"] += estimate
        started = monotonic()
        logger.debug("LLM call started stage=%s completion_limit=%d", stage, completion_limit)
        try:
            response = await self.client.chat.completions.create(
                model=model, temperature=0, max_completion_tokens=completion_limit,
                messages=[{"role": "system", "content": instructions},
                          {"role": "user", "content": payload}],
                response_format={"type": "json_schema", "json_schema": {
                    "name": output.__name__, "strict": True, "schema": schema,
                }},
            )
            if response.usage:
                self.metrics["reported_tokens"] += response.usage.total_tokens
            choice = response.choices[0] if response.choices else None
            if (choice is None or choice.finish_reason != "stop" or
                    choice.message.refusal or not choice.message.content):
                self.metrics[f"{stage}_invalid_responses"] += 1
                logger.debug("LLM completion unusable stage=%s has_choice=%s truncated=%s refused=%s elapsed_s=%.2f",
                             stage, choice is not None, bool(choice and choice.finish_reason == "length"),
                             bool(choice and choice.message.refusal), monotonic() - started)
                return None
            content = choice.message.content
            if self.settings.schema_in_prompt and (fenced := _JSON_FENCE.fullmatch(content)):
                content = fenced.group(1)
            value = output.model_validate_json(content)
        except (OpenAIError, ValidationError, ValueError) as error:
            # Never include upstream messages; gateways can echo request data.
            self.metrics[f"{stage}_errors"] += 1
            logger.debug("LLM call failed stage=%s error_type=%s http_status=%s elapsed_s=%.2f",
                         stage, type(error).__name__, getattr(error, "status_code", None), monotonic() - started)
            return None
        self.state.put_llm(cache_key, value)
        logger.debug("LLM call finished stage=%s elapsed_s=%.2f", stage, monotonic() - started)
        return value
