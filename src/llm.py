"""Thin wrapper around the NVIDIA NIM OpenAI-compatible endpoint.

NIM exposes an OpenAI-compatible API, so we reuse the official ``openai`` client
and just point it at ``https://integrate.api.nvidia.com/v1``. The only thing you
need is a free API key from https://build.nvidia.com (it starts with ``nvapi-``).
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover - dependency guard
    OpenAI = None  # type: ignore

NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "meta/llama-3.3-70b-instruct"

_SIGNUP_MESSAGE = """
NVIDIA_API_KEY is not set (or is still the placeholder).

This agent talks to an LLM through NVIDIA NIM, which has a free tier:

  1. Open https://build.nvidia.com and sign in (Google/GitHub works).
  2. Pick any chat model, click "Get API Key" -> "Generate Key".
  3. Copy the key. It starts with 'nvapi-'.
  4. Put it in your .env file:

       NVIDIA_API_KEY=nvapi-your-real-key-here

New accounts get free credits, so this takes about two minutes and costs nothing.
""".strip()


def _key_is_placeholder(key: str) -> bool:
    """A key full of X's (from .env.example) counts as 'not configured'."""
    return not key or key.strip().upper().startswith("NVAPI-X") or key.strip() == ""


def get_client() -> "OpenAI":
    """Build an OpenAI client aimed at NIM, or exit with a friendly message."""
    if OpenAI is None:
        print("The 'openai' package is not installed. Run: pip install -r requirements.txt", file=sys.stderr)
        sys.exit(1)

    key = os.getenv("NVIDIA_API_KEY", "")
    if _key_is_placeholder(key):
        print(_SIGNUP_MESSAGE, file=sys.stderr)
        sys.exit(1)

    base_url = os.getenv("NIM_BASE_URL", NIM_BASE_URL)
    return OpenAI(base_url=base_url, api_key=key)


def _extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply.

    Models sometimes wrap JSON in ```json fences or add a sentence of prose. We
    strip fences first, then fall back to the first balanced ``{...}`` block.
    """
    cleaned = text.strip()

    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Fall back: scan for the first balanced object.
    start = cleaned.find("{")
    if start == -1:
        raise ValueError(f"No JSON object found in model reply:\n{text}")

    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = cleaned[start : i + 1]
                return json.loads(candidate)

    raise ValueError(f"Unbalanced JSON in model reply:\n{text}")


class LLM:
    """A minimal chat/JSON helper. Temperature defaults to 0 for determinism."""

    def __init__(self, model: str | None = None, client: "OpenAI | None" = None):
        self.model = model or os.getenv("NIM_MODEL", DEFAULT_MODEL)
        self.client = client or get_client()

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> str:
        """Return the raw assistant text for a list of chat messages."""
        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return (response.choices[0].message.content or "").strip()

    def json(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> dict[str, Any]:
        """Like ``chat`` but parse the reply as a JSON object."""
        raw = self.chat(messages, temperature=temperature, max_tokens=max_tokens)
        return _extract_json(raw)
