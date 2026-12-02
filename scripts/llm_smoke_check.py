"""Lightweight Stage 1 smoke check for RagQuest LLM infrastructure."""

from __future__ import annotations

import logging
import sys

from core.llm import LLMConfigurationError, LLMError, get_llm, load_llm_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("llm_smoke_check")


def main() -> int:
    print("=== RagQuest Stage 1: LLM Infrastructure Smoke Check ===")

    # 1. Load configuration
    settings = load_llm_settings()
    print(f"Primary provider : {settings.llm_primary_provider}")
    print(f"Fallback provider: {settings.llm_fallback_provider or 'disabled'}")
    print(
        f"Models ({settings.llm_primary_provider}): "
        f"fast={settings.get_model_name(settings.llm_primary_provider, 'fast')}, "
        f"reasoning={settings.get_model_name(settings.llm_primary_provider, 'reasoning')}"
    )
    print(
        f"Retries          : max_retries={settings.llm_max_retries}, "
        f"backoff={settings.llm_retry_min_wait}s..{settings.llm_retry_max_wait}s"
    )
    print(
        f"Cache            : enabled={settings.llm_cache_enabled}, "
        f"ttl={settings.llm_cache_ttl}s, dir={settings.llm_cache_dir}"
    )

    # 2. Verify optional local Ollama factory construction (requires no API key)
    ollama_llm = get_llm(task="fast", provider="ollama", settings=settings, use_cache=False)
    print(f"Ollama factory OK: chain={ollama_llm.provider_chain}")
    ollama_llm.close()

    # 3. Construct configured fast & reasoning models
    try:
        fast_llm = get_llm(task="fast", settings=settings)
        reasoning_llm = get_llm(task="reasoning", settings=settings)
    except LLMConfigurationError as exc:
        print(f"\n[SKIPPED LIVE CALL] Configuration incomplete: {exc}")
        print(
            "Action needed: copy .env.example to .env and set the missing API key(s) "
            "(or set LLM_PRIMARY_PROVIDER=ollama and LLM_FALLBACK_PROVIDER= for local testing)."
        )
        return 0

    print(f"Fast chain       : {fast_llm.provider_chain}")
    print(f"Reasoning chain  : {reasoning_llm.provider_chain}")
    reasoning_llm.close()

    # 4. Run live invocation + cache reuse check if credentials are configured
    prompt = "Reply with the exact phrase: RAGQUEST_SMOKE_OK"
    try:
        first = fast_llm.invoke(prompt)
        print(
            f"\n[LIVE CALL 1] provider={first.response_metadata.get('ragquest_provider')}, "
            f"cached={first.response_metadata.get('ragquest_cached')}, "
            f"content={first.content!r}"
        )

        if settings.llm_cache_enabled:
            second = fast_llm.invoke(prompt)
            print(
                f"[LIVE CALL 2] provider={second.response_metadata.get('ragquest_provider')}, "
                f"cached={second.response_metadata.get('ragquest_cached')}, "
                f"content={second.content!r}"
            )
            if not second.response_metadata.get("ragquest_cached"):
                logger.warning("Expected second identical invocation to hit cache.")
    except LLMError as exc:
        print(f"\n[LIVE CALL FAILED] {type(exc).__name__}: {exc}")
        return 1
    finally:
        fast_llm.close()

    print("\nSmoke check completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
