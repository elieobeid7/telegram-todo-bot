"""Speech to text through any OpenAI-compatible transcription endpoint
(OpenAI by default; Groq and others work via TRANSCRIBE_BASE_URL)."""

from __future__ import annotations

import io
import logging

import openai

from .llm import LLMError

log = logging.getLogger(__name__)


class Transcriber:
    def __init__(self, api_key: str, model: str, base_url: str = ""):
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url or None,
                                         timeout=120.0, max_retries=2)
        self.model = model

    async def transcribe(self, audio: bytes, filename: str = "voice.ogg") -> str:
        buf = io.BytesIO(audio)
        buf.name = filename
        try:
            result = await self.client.audio.transcriptions.create(model=self.model, file=buf)
        except openai.AuthenticationError as exc:
            raise LLMError("The speech-to-text API key was rejected.") from exc
        except openai.APIError as exc:
            log.exception("transcription failed")
            raise LLMError("Could not transcribe that voice message.") from exc
        return (getattr(result, "text", None) or "").strip()
