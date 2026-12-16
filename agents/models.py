"""The language models an agent can run on: Claude or Gemini.

The chat loop in run.py only knows the `Model` interface. Each class keeps the
history in its provider's own format, because both providers require earlier
replies to come back unchanged (thinking blocks, thought signatures).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol

import anthropic
import httpx2  # the HTTP library inside google-genai
from google import genai
from google.genai import errors, types

from agents.auth import require_env
from agents.tools import TOOL_DEFINITIONS

MAX_TOKENS = 16000


class ModelError(Exception):
    """Shown to the user; the turn is dropped."""


@dataclass
class Call:
    id: str | None
    name: str
    args: dict[str, Any]


@dataclass
class Reply:
    message: Any  # goes into the history as it is
    text: str
    calls: list[Call]


class Model(Protocol):
    def question(self, text: str) -> Any: ...
    def results(self, results: list[tuple[Call, str, bool]]) -> Any: ...
    def reply(self, system: str, messages: list[Any]) -> Reply: ...


class ClaudeModel:
    def __init__(self, client: Any, model: str):
        self.client, self.model = client, model

    def question(self, text: str) -> Any:
        return {"role": "user", "content": text}

    def results(self, results: list[tuple[Call, str, bool]]) -> Any:
        return {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": content, "is_error": is_error}
            for call, content, is_error in results]}

    def reply(self, system: str, messages: list[Any]) -> Reply:
        try:
            response = self.client.messages.create(
                model=self.model, max_tokens=MAX_TOKENS, system=system, tools=TOOL_DEFINITIONS,
                messages=messages, cache_control={"type": "ephemeral"})
        except anthropic.AnthropicError as e:
            raise ModelError(str(e)) from e
        if response.stop_reason == "refusal":
            raise ModelError("the model declined to answer this question")
        if response.stop_reason == "max_tokens":
            raise ModelError("the answer was cut off at the length limit; ask a narrower question")
        return Reply({"role": "assistant", "content": response.content},
                     "\n".join(b.text for b in response.content if b.type == "text").strip(),
                     [Call(b.id, b.name, b.input) for b in response.content if b.type == "tool_use"])


class GeminiModel:
    def __init__(self, client: genai.Client, model: str):
        self.client, self.model = client, model
        self.tools = [types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t["name"], description=t["description"], parameters_json_schema=t["input_schema"])
            for t in TOOL_DEFINITIONS])]

    def question(self, text: str) -> Any:
        return types.Content(role="user", parts=[types.Part(text=text)])

    def results(self, results: list[tuple[Call, str, bool]]) -> Any:
        return types.Content(role="user", parts=[
            types.Part.from_function_response(id=call.id, name=call.name,
                                              response={"error" if is_error else "result": content})
            for call, content, is_error in results])

    def reply(self, system: str, messages: list[Any]) -> Reply:
        config = types.GenerateContentConfig(
            system_instruction=system, tools=self.tools, max_output_tokens=MAX_TOKENS,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        try:
            response = self.client.models.generate_content(model=self.model, contents=messages, config=config)
        except errors.APIError as e:
            raise ModelError(f"Gemini {e.code} {e.status}: {e.message}") from e
        except httpx2.HTTPError as e:
            raise ModelError(f"Gemini is not reachable: {type(e).__name__}") from e
        if not response.candidates:
            reason = response.prompt_feedback and response.prompt_feedback.block_reason
            raise ModelError(f"Gemini blocked this question ({reason.name if reason else 'no reason given'})")
        candidate = response.candidates[0]
        reason = candidate.finish_reason
        if reason == types.FinishReason.MAX_TOKENS:
            raise ModelError("the answer was cut off at the length limit; ask a narrower question")
        if reason not in (None, types.FinishReason.STOP):
            raise ModelError(f"Gemini stopped without an answer ({reason.name})")
        parts = (candidate.content and candidate.content.parts) or []
        text = "".join(p.text for p in parts if p.text and not p.thought).strip()
        calls = [Call(p.function_call.id, p.function_call.name, p.function_call.args or {}) for p in parts if p.function_call]
        if not text and not calls:
            raise ModelError("Gemini returned an empty answer; ask again")
        return Reply(candidate.content, text, calls)


def gemini_client(api_key: str, **http: Any) -> genai.Client:
    # The free tier allows few requests per minute and one question takes several.
    # Waits of about 4, 8, 16 and 32 seconds get past that window. Without
    # retry_options the SDK does not retry at all. A 504 is not retried: it has
    # already taken the full timeout, and five of those look like a hang.
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(
        timeout=60_000, retry_options=types.HttpRetryOptions(
            attempts=5, initial_delay=4, max_delay=32, http_status_codes=[429, 500, 503]), **http))


def create_model() -> Model:
    provider = os.getenv("AGENT_PROVIDER") or "anthropic"
    if provider == "anthropic":
        if not os.getenv("ANTHROPIC_API_KEY"):
            os.environ.pop("ANTHROPIC_API_KEY", None)  # an empty value from .env would hide other credentials
        return ClaudeModel(anthropic.Anthropic(), require_env("ANTHROPIC_MODEL"))
    if provider == "gemini":
        return GeminiModel(gemini_client(require_env("GEMINI_API_KEY")), require_env("GEMINI_MODEL"))
    raise ModelError(f"AGENT_PROVIDER must be anthropic or gemini, not {provider!r}")
