from pathlib import Path
from typing import TypeVar

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from crawler.models.profile import Degree, Preferences


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid", populate_by_name=True)

    api_key: SecretStr = Field(default=SecretStr(""), alias="LLM_API_KEY")
    base_url: HttpUrl = Field(alias="LLM_BASE_URL")
    extraction_model: str = Field(alias="LLM_EXTRACTION_MODEL")
    scoring_model: str = Field(alias="LLM_SCORING_MODEL")
    schema_in_prompt: bool = Field(default=False, alias="LLM_SCHEMA_IN_PROMPT")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls: type[BaseSettings], init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource, dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)

    @field_validator("base_url")
    @classmethod
    def secure_gateway(cls, value: HttpUrl) -> HttpUrl:
        if value.username or value.password or value.query or value.fragment:
            raise ValueError("gateway URL cannot include credentials, query, or fragment")
        if value.scheme != "https" and value.host not in {"localhost", "127.0.0.1", "[::1]"}:
            raise ValueError("non-local gateways must use HTTPS")
        return value

    @field_validator("extraction_model", "scoring_model")
    @classmethod
    def pinned(cls, value: str) -> str:
        value = value.strip()
        if not value or value.lower().split("/")[-1] in {"auto", "latest"}:
            raise ValueError("set a specific model ID, not an automatic router")
        return value

    @classmethod
    def from_dotenv(cls, root: Path) -> "GatewaySettings | None":
        values = dotenv_values(root / ".env", interpolate=False)
        if not values.get("LLM_API_KEY"):
            return None
        return cls.model_validate({key: values[key] for key in (
            "LLM_API_KEY", "LLM_BASE_URL", "LLM_EXTRACTION_MODEL", "LLM_SCORING_MODEL", "LLM_SCHEMA_IN_PROMPT",
        ) if key in values})


class PortalSettings(StrictModel):
    enabled: bool = True
    queries: list[str] = Field(default_factory=lambda: [""], min_length=1, max_length=50)
    filters: dict[str, str] = Field(default_factory=dict)
    max_pages: int = Field(default=2, ge=1, le=50)
    max_records: int = Field(default=50, ge=1, le=3000)
    browser: bool = False
    program_levels: list[Degree] | None = Field(default=None, min_length=1, max_length=3)


class SearchSettings(StrictModel):
    user_agent: str = Field(default="OpportunityCrawler/0.1", min_length=5)
    min_request_interval_seconds: float = Field(default=2.0, ge=0.5)
    concurrency: int = Field(default=4, ge=1, le=16)
    timeout_seconds: float = Field(default=25, gt=0, le=120)
    cache_ttl_hours: float = Field(default=0, ge=0, le=720)
    max_llm_calls_per_run: int = Field(default=100, ge=0)
    max_estimated_tokens_per_run: int = Field(default=250_000, ge=0)
    max_llm_input_bytes: int = Field(default=12_000, ge=1000, le=30_000)
    portals: dict[str, PortalSettings]


T = TypeVar("T", bound=BaseModel)


def read_yaml(path: Path) -> dict:
    value = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a YAML mapping")
    return value


def load_config(path: Path, model: type[T]) -> T:
    return model.model_validate(read_yaml(path))


def load_preferences(root: Path) -> Preferences:
    return load_config(root / "config/candidate_preferences.yaml", Preferences)
