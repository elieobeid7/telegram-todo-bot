from __future__ import annotations

from ..config import Config
from .base import LLMError, LLMProvider

__all__ = ["LLMError", "LLMProvider", "make_provider"]


def make_provider(cfg: Config) -> LLMProvider:
    if cfg.llm_provider == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider(cfg.anthropic_api_key, cfg.anthropic_model, cfg.anthropic_effort)
    from .openai_provider import OpenAIProvider

    return OpenAIProvider(cfg.openai_api_key, cfg.openai_model, cfg.openai_base_url)
