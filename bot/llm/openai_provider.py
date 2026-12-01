from __future__ import annotations

import json
import logging

import openai

from .base import MAX_TOOL_ROUNDS, LLMError, ToolRunner

log = logging.getLogger(__name__)


class OpenAIProvider:
    """Chat Completions with function calling. Works with OpenAI and with
    OpenAI-compatible servers (set OPENAI_BASE_URL)."""

    def __init__(self, api_key: str, model: str, base_url: str = ""):
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url or None,
                                         timeout=90.0, max_retries=2)
        self.model = model

    @staticmethod
    def _tools(tools: list[dict]) -> list[dict]:
        return [
            {"type": "function",
             "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in tools
        ]

    async def run(self, system: str, messages: list[dict], tools: list[dict], run_tool: ToolRunner) -> str:
        msgs: list[dict] = [{"role": "system", "content": system}, *[dict(m) for m in messages]]
        api_tools = self._tools(tools)

        for _ in range(MAX_TOOL_ROUNDS):
            try:
                resp = await self.client.chat.completions.create(
                    model=self.model, messages=msgs, tools=api_tools,
                )
            except openai.AuthenticationError as exc:
                raise LLMError("The OpenAI API key was rejected. Check OPENAI_API_KEY.") from exc
            except openai.RateLimitError as exc:
                raise LLMError("Rate limited by OpenAI, try again in a minute.") from exc
            except openai.APIStatusError as exc:
                log.exception("OpenAI API error")
                raise LLMError(f"OpenAI API error ({exc.status_code}).") from exc
            except openai.APIConnectionError as exc:
                raise LLMError("Could not reach the OpenAI API.") from exc

            msg = resp.choices[0].message
            calls = msg.tool_calls or []
            if not calls:
                return (msg.content or "").strip() or "Done."

            msgs.append({
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.function.name, "arguments": c.function.arguments}}
                    for c in calls
                ],
            })
            for c in calls:
                try:
                    args = json.loads(c.function.arguments or "{}")
                    content, _ = await run_tool(c.function.name, args)
                except json.JSONDecodeError:
                    content = json.dumps({"error": "arguments were not valid JSON"})
                msgs.append({"role": "tool", "tool_call_id": c.id, "content": content})

        raise LLMError("That took too many steps. Try a simpler request.")
