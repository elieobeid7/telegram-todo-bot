from __future__ import annotations

import json
import logging

import anthropic

from .base import MAX_TOOL_ROUNDS, LLMError, ToolRunner

log = logging.getLogger(__name__)

# Models that accept the server-side refusal fallback (re-runs a declined
# request on another model inside the same call).
_FALLBACK_MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    def __init__(self, api_key: str, model: str, effort: str = "low"):
        self.client = anthropic.AsyncAnthropic(api_key=api_key, timeout=90.0, max_retries=2)
        self.model = model
        self.effort = effort
        self.use_fallback = model.startswith(_FALLBACK_MODELS)

    @staticmethod
    def _tools(tools: list[dict]) -> list[dict]:
        return [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in tools
        ]

    async def _create(self, **kw):
        if self.use_fallback:
            return await self.client.beta.messages.create(
                betas=[_FALLBACK_BETA], fallbacks="default", **kw
            )
        return await self.client.messages.create(**kw)

    async def run(self, system: str, messages: list[dict], tools: list[dict], run_tool: ToolRunner) -> str:
        msgs: list[dict] = [dict(m) for m in messages]
        api_tools = self._tools(tools)
        # cache the static system prompt + tools across requests
        system_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

        for _ in range(MAX_TOOL_ROUNDS):
            try:
                resp = await self._create(
                    model=self.model,
                    max_tokens=16000,
                    system=system_blocks,
                    tools=api_tools,
                    output_config={"effort": self.effort},
                    messages=msgs,
                )
            except anthropic.AuthenticationError as exc:
                raise LLMError("The Anthropic API key was rejected. Check ANTHROPIC_API_KEY.") from exc
            except anthropic.RateLimitError as exc:
                raise LLMError("Rate limited by Anthropic, try again in a minute.") from exc
            except anthropic.APIStatusError as exc:
                log.exception("Anthropic API error (request id %s)", getattr(exc, "request_id", None))
                raise LLMError(f"Anthropic API error ({exc.status_code}).") from exc
            except anthropic.APIConnectionError as exc:
                raise LLMError("Could not reach the Anthropic API.") from exc

            if resp.stop_reason == "refusal":
                return "Sorry, I can't help with that one."

            # pass the full content (incl. thinking blocks) back unchanged
            msgs.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason == "pause_turn":
                continue

            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            if not tool_uses:
                text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
                return text or "Done."

            results = []
            for block in tool_uses:
                args = block.input if isinstance(block.input, dict) else json.loads(block.input or "{}")
                content, is_error = await run_tool(block.name, args)
                result = {"type": "tool_result", "tool_use_id": block.id, "content": content}
                if is_error:
                    result["is_error"] = True
                results.append(result)
            msgs.append({"role": "user", "content": results})

        raise LLMError("That took too many steps. Try a simpler request.")
