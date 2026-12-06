"""Pluggable LLM provider interfaces and HTTP/Mock implementations."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections import deque
from typing import Callable, Protocol


class LLMError(Exception):
    """Raised when an LLM provider request fails."""


class LLMProvider(Protocol):
    """Protocol implemented by all AI model backends."""

    @property
    def name(self) -> str: ...

    def generate(
        self,
        *,
        prompt: str,
        model: str | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str: ...


class MockLLMProvider:
    """Deterministic provider for testing and offline simulation."""

    def __init__(
        self,
        *,
        name: str = "mock-llm",
        responses: list[str] | None = None,
        responder: Callable[[str, str | None], str] | None = None,
        default_response: str = "",
    ) -> None:
        self._name = name
        self._queue: deque[str] = deque(responses or [])
        self._responder = responder
        self._default_response = default_response
        self.calls: list[dict[str, str | float | None]] = []

    @property
    def name(self) -> str:
        return self._name

    def generate(
        self,
        *,
        prompt: str,
        model: str | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        self.calls.append(
            {
                "prompt": prompt,
                "model": model,
                "system_prompt": system_prompt,
                "temperature": temperature,
            }
        )
        if self._responder is not None:
            return self._responder(prompt, model)
        if self._queue:
            return self._queue.popleft()
        return self._default_response


class OpenAICompatibleProvider:
    """HTTP client for OpenAI-compatible Chat Completions endpoints."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        default_model: str = "gpt-4o",
        timeout_seconds: int = 120,
    ) -> None:
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self._base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self._default_model = default_model
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return f"openai:{self._default_model}"

    def generate(
        self,
        *,
        prompt: str,
        model: str | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        if not self._api_key:
            raise LLMError("OPENAI_API_KEY is not configured.")

        target_model = model or self._default_model
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
        }
        req = urllib.request.Request(
            url=f"{self._base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise LLMError(f"OpenAI HTTP {exc.code}: {err_body}") from exc
        except Exception as exc:
            raise LLMError(f"OpenAI request failed: {exc}") from exc

        try:
            return body["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected OpenAI response payload: {body}") from exc


class GeminiProvider:
    """HTTP client for Google Gemini generateContent REST API."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        default_model: str = "gemini-2.5-pro",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_seconds: int = 120,
    ) -> None:
        self._api_key = (
            api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY", "")
        )
        self._default_model = default_model
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return f"gemini:{self._default_model}"

    def generate(
        self,
        *,
        prompt: str,
        model: str | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        if not self._api_key:
            raise LLMError("GEMINI_API_KEY / GOOGLE_API_KEY is not configured.")

        target_model = model or self._default_model
        payload: dict[str, object] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        url = f"{self._base_url}/models/{target_model}:generateContent?key={self._api_key}"
        req = urllib.request.Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise LLMError(f"Gemini HTTP {exc.code}: {err_body}") from exc
        except Exception as exc:
            raise LLMError(f"Gemini request failed: {exc}") from exc

        try:
            parts = body["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected Gemini response payload: {body}") from exc
