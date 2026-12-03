# LLM Infrastructure Guide (Stage 1)

This guide explains how RagQuest's provider-independent LLM layer works so any developer on the team can call LLMs without hardcoding Gemini, Groq, or Ollama details.

## 1. Architecture Overview

All Stage 1 LLM logic lives under `core/llm/`:

- `core/llm/config.py`: Loads `config/llm.yaml` defaults plus `.env` and environment variables into a validated `LLMSettings` model (`pydantic-settings`).
- `core/llm/exceptions.py`: Defines `LLMError` subclasses and maps provider-specific SDK errors into uniform retryable vs. non-retryable categories.
- `core/llm/cache.py`: Implements `LLMResponseCache` using `diskcache` with SHA-256 keys and sensitive-input/output filtering.
- `core/llm/factory.py`: Exposes `get_llm(task=...)`, returning a LangChain-compatible `ResilientChatModel` (`BaseChatModel` subclass) wired with Tenacity retries, controlled provider fallback, and disk caching.

## 2. How to Call `get_llm()`

```python
from core.llm.factory import get_llm

# Low-latency / cheaper tasks (routing, extraction, quick summaries)
fast_llm = get_llm(task="fast")
response = fast_llm.invoke("Explain what RAG means.")
print(response.content)

# Complex synthesis / multi-step reasoning
reasoning_llm = get_llm(task="reasoning")
analysis = reasoning_llm.invoke("Compare two conflicting timeline claims.")
print(analysis.content)
```

Optional keyword arguments on `get_llm()`:
- `provider="gemini" | "groq" | "ollama"`: Force a single provider (skips fallback).
- `temperature=0.2`: Override the default generation temperature (`0.0`).
- `use_cache=False`: Disable disk caching for that model instance.

To bypass caching for a single sensitive call while keeping caching enabled on the model:

```python
response = fast_llm.invoke("Sensitive prompt...", cache=False)
```

## 3. Configuring Gemini, Groq, and Ollama

Defaults are defined in `config/llm.yaml`, and any variable in `.env` (or the shell environment) overrides the YAML value.

| Variable | Purpose | Default |
|---|---|---|
| `GEMINI_API_KEY` | Google Gemini API key (required when `gemini` is active) | empty |
| `GROQ_API_KEY` | Groq API key (required when `groq` is active) | empty |
| `OLLAMA_BASE_URL` | Local Ollama server URL (no key required) | `http://localhost:11434` |
| `LLM_PRIMARY_PROVIDER` | Primary provider (`gemini`, `groq`, `ollama`) | `gemini` |
| `LLM_FALLBACK_PROVIDER` | Fallback provider (leave blank to disable fallback) | `groq` |
| `LLM_FAST_MODEL` | Optional override for primary provider's `fast` model | empty |
| `LLM_REASONING_MODEL` | Optional override for primary provider's `reasoning` model | empty |
| `LLM_GEMINI_FAST_MODEL` / `LLM_GEMINI_REASONING_MODEL` | Gemini models per task | `gemini-3.5-flash-lite` / `gemini-3.5-flash-lite` |
| `LLM_GROQ_FAST_MODEL` / `LLM_GROQ_REASONING_MODEL` | Groq models per task | `openai/gpt-oss-20b` / `openai/gpt-oss-120b` |
| `LLM_OLLAMA_FAST_MODEL` / `LLM_OLLAMA_REASONING_MODEL` | Ollama models per task | `llama3.2` / `qwen2.5:14b` |
| `LLM_TEMPERATURE` | Default sampling temperature | `0.0` |
| `LLM_TIMEOUT_SECONDS` | Per-request timeout in seconds | `60` |
| `LLM_MAX_RETRIES` | Tenacity retry attempts per provider | `2` |
| `LLM_RETRY_MIN_WAIT` / `LLM_RETRY_MAX_WAIT` | Exponential backoff bounds in seconds | `1.0` / `8.0` |
| `LLM_CACHE_ENABLED` | Enable or disable DiskCache | `true` |
| `LLM_CACHE_TTL` | Cache entry lifetime in seconds | `3600` |
| `LLM_CACHE_DIR` | Local cache directory | `.llm_cache` |
| `LLM_CACHE_SKIP_SENSITIVE` | Skip caching inputs/outputs matching secret patterns | `true` |

> **Note:** Model availability and rate limits depend on your provider account and region. Verify configured model IDs against your Gemini, Groq, or Ollama setup before production or demo runs.

### Using Ollama Locally (Optional)

A local Ollama installation is **not** required to use Gemini or Groq. If you want to test offline with Ollama:

```env
LLM_PRIMARY_PROVIDER=ollama
LLM_FALLBACK_PROVIDER=
OLLAMA_BASE_URL=http://localhost:11434
LLM_OLLAMA_FAST_MODEL=llama3.2
```

## 4. Retry & Fallback Behavior

1. **Retries (Tenacity):** Each provider attempt uses Tenacity with `1 + LLM_MAX_RETRIES` total attempts and exponential backoff with jitter (`LLM_RETRY_MIN_WAIT` to `LLM_RETRY_MAX_WAIT`). Only transient errors (timeouts, connection errors, 5xx responses) and rate limits (HTTP 429) are retried. Underlying SDK auto-retries are set to `0` so retry counts remain predictable.
2. **Fallback:** If the primary provider fails with a retryable/transient or rate-limit error after exhausting retries, a warning is logged and the configured fallback provider is tried next.
3. **Fail-fast errors:** Missing credentials (`LLMConfigurationError`), invalid API keys / permissions (`LLMAuthenticationError`), and invalid requests (`LLMRequestError`) are **not** retried and do **not** silently fall back to another provider, so configuration bugs surface immediately.
4. **Exhausted providers:** If both primary and fallback fail, `LLMProviderExhaustedError` is raised with both underlying errors included.

## 5. Response Caching & Limitations

- **Cache key:** Built from `provider`, `model`, canonicalized message list (`messages_to_dict`), `temperature`, `stop` sequences, and tool-binding metadata, hashed with SHA-256.
- **Safety:** Failed requests are never cached. By default (`LLM_CACHE_SKIP_SENSITIVE=true`), prompts or responses matching common credential/token patterns (e.g., `AIza...`, `gsk_...`, `sk-...`, `Bearer ...`, `api_key=...`, private keys) are skipped. Callers can also pass `cache=False` on `.invoke(..., cache=False)`.
- **Limitations:**
  - Exact-match only: minor wording changes or different `temperature` values create cache misses (this is not a semantic cache).
  - Local disk only: `diskcache` lives in `.llm_cache/` on one machine, not shared across containers or teammates.
  - Heuristic sensitive-content check: regex patterns catch common secrets/keys, not arbitrary domain PII — pass `cache=False` whenever handling confidential investigation records.
  - Non-deterministic outputs when `temperature > 0`: caching returns the stored response for identical inputs until `LLM_CACHE_TTL` expires.

## 6. Adding Another Provider Later

1. Add the provider name to `ProviderName` and default models in `core/llm/config.py`.
2. Add a builder function `_build_<provider>(model_name, settings, temperature)` returning a LangChain `BaseChatModel` and register it in `_PROVIDER_BUILDERS` in `core/llm/factory.py`.
3. Update `.env.example` and `config/llm.yaml` with the new provider's credentials/models.
