"""Configuration loading and validation for Stage 1 LLM infrastructure."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.llm.exceptions import LLMConfigurationError

logger = logging.getLogger(__name__)

ProviderName = Literal["gemini", "groq", "ollama"]
TaskType = Literal["fast", "reasoning"]

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "llm.yaml"

_GEMINI_REQUIRED_MODEL = "gemini-3.5-flash-lite"
_GEMINI_LEGACY_MODEL_ALIASES = frozenset({"gemini-4-hydrogen"})

_DEFAULT_MODELS: dict[ProviderName, dict[TaskType, str]] = {
    "gemini": {
        "fast": _GEMINI_REQUIRED_MODEL,
        "reasoning": _GEMINI_REQUIRED_MODEL,
    },
    "groq": {
        "fast": "openai/gpt-oss-20b",
        "reasoning": "openai/gpt-oss-120b",
    },
    "ollama": {
        "fast": "llama3.2",
        "reasoning": "qwen2.5:14b",
    },
}

_CREDENTIAL_ENV_VARS: dict[ProviderName, str | None] = {
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "ollama": None,
}


def _load_yaml_defaults(config_path: Path) -> dict[str, Any]:
    """Read optional YAML configuration and flatten it to LLMSettings field names."""
    if not config_path.exists():
        return {}

    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise LLMConfigurationError(f"Invalid YAML in {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise LLMConfigurationError(f"Expected mapping at root of {config_path}")

    mapped: dict[str, Any] = {}
    if "primary_provider" in raw:
        mapped["llm_primary_provider"] = raw["primary_provider"]
    if "fallback_provider" in raw:
        mapped["llm_fallback_provider"] = raw["fallback_provider"]

    providers = raw.get("providers") or {}
    if isinstance(providers, dict):
        for provider in ("gemini", "groq", "ollama"):
            pdata = providers.get(provider) or {}
            if not isinstance(pdata, dict):
                continue
            if "fast_model" in pdata:
                mapped[f"llm_{provider}_fast_model"] = pdata["fast_model"]
            if "reasoning_model" in pdata:
                mapped[f"llm_{provider}_reasoning_model"] = pdata["reasoning_model"]
            if provider == "ollama" and "base_url" in pdata:
                mapped["ollama_base_url"] = pdata["base_url"]

    generation = raw.get("generation") or {}
    if isinstance(generation, dict):
        if "temperature" in generation:
            mapped["llm_temperature"] = generation["temperature"]
        if "timeout_seconds" in generation:
            mapped["llm_timeout_seconds"] = generation["timeout_seconds"]

    retry = raw.get("retry") or {}
    if isinstance(retry, dict):
        if "max_retries" in retry:
            mapped["llm_max_retries"] = retry["max_retries"]
        if "min_wait_seconds" in retry:
            mapped["llm_retry_min_wait"] = retry["min_wait_seconds"]
        if "max_wait_seconds" in retry:
            mapped["llm_retry_max_wait"] = retry["max_wait_seconds"]

    cache = raw.get("cache") or {}
    if isinstance(cache, dict):
        if "enabled" in cache:
            mapped["llm_cache_enabled"] = cache["enabled"]
        if "ttl_seconds" in cache:
            mapped["llm_cache_ttl"] = cache["ttl_seconds"]
        if "directory" in cache:
            mapped["llm_cache_dir"] = cache["directory"]
        if "skip_sensitive" in cache:
            mapped["llm_cache_skip_sensitive"] = cache["skip_sensitive"]

    return mapped


def _normalize_legacy_gemini_model(value: str | None) -> str | None:
    """Map retired Gemini aliases to the supported flash-lite model.

    Shell/process environment variables intentionally override YAML, but a stale
    exported ``LLM_GEMINI_*`` value must not silently route production traffic
    to a retired model.
    """
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.lower() in _GEMINI_LEGACY_MODEL_ALIASES:
        logger.warning(
            "Ignoring retired Gemini model '%s'; using '%s' instead.",
            value,
            _GEMINI_REQUIRED_MODEL,
        )
        return _GEMINI_REQUIRED_MODEL
    return cleaned


class LLMSettings(BaseSettings):
    """Validated LLM configuration loaded from environment variables and config/llm.yaml."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Provider credentials (SecretStr prevents accidental logging)
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    ollama_base_url: str = "http://localhost:11434"

    # Provider routing
    llm_primary_provider: ProviderName = "gemini"
    llm_fallback_provider: ProviderName | None = "groq"
    llm_fast_provider: ProviderName | None = None
    llm_reasoning_provider: ProviderName | None = None
    llm_ollama_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("LLM_OLLAMA_ENABLED", "OLLAMA_ENABLED"),
    )
    llm_quota_cooldown_seconds: float = Field(default=120.0, ge=0.0)
    llm_503_max_retries: int = Field(default=1, ge=0, le=5)
    llm_503_cooldown_seconds: float = Field(default=60.0, ge=0.0)

    # Optional overrides applied to the primary provider
    llm_fast_model: str | None = None
    llm_reasoning_model: str | None = None

    # Provider-specific model configuration
    llm_gemini_fast_model: str = _DEFAULT_MODELS["gemini"]["fast"]
    llm_gemini_reasoning_model: str = _DEFAULT_MODELS["gemini"]["reasoning"]
    llm_groq_fast_model: str = _DEFAULT_MODELS["groq"]["fast"]
    llm_groq_reasoning_model: str = _DEFAULT_MODELS["groq"]["reasoning"]
    llm_ollama_fast_model: str = _DEFAULT_MODELS["ollama"]["fast"]
    llm_ollama_reasoning_model: str = _DEFAULT_MODELS["ollama"]["reasoning"]

    # Generation defaults
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_timeout_seconds: float = Field(default=60.0, gt=0.0)

    # Retry settings (Tenacity)
    llm_max_retries: int = Field(default=2, ge=0, le=10)
    llm_retry_min_wait: float = Field(default=1.0, ge=0.0)
    llm_retry_max_wait: float = Field(default=8.0, gt=0.0)

    # Response caching (DiskCache)
    llm_cache_enabled: bool = True
    llm_cache_ttl: int = Field(default=3600, ge=1)
    llm_cache_dir: str = ".llm_cache"
    llm_cache_skip_sensitive: bool = True

    @field_validator(
        "gemini_api_key",
        "groq_api_key",
        "llm_fallback_provider",
        "llm_fast_provider",
        "llm_reasoning_provider",
        "llm_fast_model",
        "llm_reasoning_model",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_retry_bounds(self) -> LLMSettings:
        if self.llm_retry_max_wait < self.llm_retry_min_wait:
            raise ValueError("llm_retry_max_wait must be >= llm_retry_min_wait")
        return self

    @model_validator(mode="after")
    def _normalize_gemini_models(self) -> LLMSettings:
        """Reject a retired Gemini alias even when it came from the shell environment."""
        self.llm_gemini_fast_model = _normalize_legacy_gemini_model(
            self.llm_gemini_fast_model
        ) or _GEMINI_REQUIRED_MODEL
        self.llm_gemini_reasoning_model = _normalize_legacy_gemini_model(
            self.llm_gemini_reasoning_model
        ) or _GEMINI_REQUIRED_MODEL

        # Task-level overrides only apply to the primary provider. If Gemini is
        # primary, normalize those too so a stale shell export cannot select it.
        if self.llm_primary_provider == "gemini":
            self.llm_fast_model = _normalize_legacy_gemini_model(self.llm_fast_model)
            self.llm_reasoning_model = _normalize_legacy_gemini_model(
                self.llm_reasoning_model
            )
        return self

    def get_api_key(self, provider: ProviderName) -> str | None:
        """Return the raw API key for a provider if configured."""
        secret = {
            "gemini": self.gemini_api_key,
            "groq": self.groq_api_key,
            "ollama": None,
        }[provider]
        return secret.get_secret_value() if secret is not None else None

    def validate_provider_credentials(
        self, provider: ProviderName, *, role: str = "primary"
    ) -> None:
        """Ensure required credentials exist for a selected provider."""
        env_var = _CREDENTIAL_ENV_VARS[provider]
        if env_var is None:
            if provider == "ollama" and not self.ollama_base_url.strip():
                raise LLMConfigurationError(
                    "OLLAMA_BASE_URL cannot be empty when 'ollama' is selected."
                )
            return

        if not self.get_api_key(provider):
            hint = (
                f" Set {env_var} in your environment or .env file."
                if role == "primary"
                else f" Set {env_var} in .env, or set LLM_FALLBACK_PROVIDER= to disable fallback."
            )
            raise LLMConfigurationError(
                f"Missing {env_var} for {role} provider '{provider}'.{hint}"
            )

    def get_model_name(self, provider: ProviderName, task: TaskType) -> str:
        """Resolve the configured model name for a provider and task."""
        if provider == self.llm_primary_provider:
            override = self.llm_fast_model if task == "fast" else self.llm_reasoning_model
            if override:
                return override

        field_name = f"llm_{provider}_{task}_model"
        return getattr(self, field_name)

    def get_provider_chain(
        self,
        primary_override: ProviderName | None = None,
        *,
        task: TaskType | None = None,
    ) -> list[ProviderName]:
        """Return ordered providers to attempt for a workload profile."""
        if primary_override is not None:
            return [primary_override]

        if task == "fast":
            primary = self.llm_fast_provider or (
                "ollama" if self.llm_ollama_enabled else self.llm_primary_provider
            )
            chain: list[ProviderName] = [primary]
            if primary == "ollama" and self.llm_primary_provider not in chain:
                chain.append(self.llm_primary_provider)
        elif task == "reasoning":
            primary = self.llm_reasoning_provider or self.llm_primary_provider
            chain = [primary]
        else:
            primary = self.llm_primary_provider
            chain = [primary]

        if self.llm_fallback_provider is not None and self.llm_fallback_provider not in chain:
            chain.append(self.llm_fallback_provider)
        return chain


def load_llm_settings(
    config_path: Path | None = None,
    *,
    load_env_file: bool = True,
) -> LLMSettings:
    """Load LLMSettings combining YAML defaults, .env, and process environment variables."""
    if load_env_file:
        # Never override variables already exported in the shell
        load_dotenv(override=False)

    yaml_defaults = _load_yaml_defaults(config_path or DEFAULT_CONFIG_PATH)
    try:
        # Environment variables and .env take precedence over YAML defaults.
        env_file_arg: str | None = ".env" if load_env_file else None
        settings_from_env = LLMSettings(_env_file=env_file_arg)
        explicit_env_fields = settings_from_env.model_fields_set
        merged_overrides = {
            k: v for k, v in yaml_defaults.items() if k not in explicit_env_fields
        }
        return LLMSettings(_env_file=env_file_arg, **merged_overrides)
    except LLMConfigurationError:
        raise
    except Exception as exc:
        raise LLMConfigurationError(f"Invalid LLM configuration: {exc}") from exc
