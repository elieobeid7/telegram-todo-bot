from __future__ import annotations

from typing import Awaitable, Callable, Protocol

# (tool_name, arguments) -> (result_json, is_error)
ToolRunner = Callable[[str, dict], Awaitable[tuple[str, bool]]]

MAX_TOOL_ROUNDS = 8


class LLMError(Exception):
    """Raised with a message that is safe to show to the user."""


class LLMProvider(Protocol):
    async def run(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict],
        run_tool: ToolRunner,
    ) -> str:
        """Run the tool loop until the model answers in text; return that text.
        `messages` are plain {"role": "user"|"assistant", "content": str} dicts."""
        ...
