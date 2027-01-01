"""The one door to a language model. Every call asks for a typed answer."""

import hashlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_OPEN, _CLOSE = "<turn>\n", "\n</turn>"

_TRIES = 4
_MAX_WAIT = 60.0
_TIMEOUT = httpx.Timeout(90.0, connect=10.0)
_TRANSIENT = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
_FENCED = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """The model could not be reached or kept returning something that does not fit the schema."""


class _BadRequest(LLMError):
    """The endpoint refused the request itself, perhaps because of the schema."""


class LLM(Protocol):
    def complete(self, system: str, user: str, schema: type[T]) -> T: ...


class StubLLM:
    """Runs a function instead of a model. Tests use it, so they need no key and no network."""

    def __init__(self, respond: Callable[[type[BaseModel], str], BaseModel]) -> None:
        self._respond = respond
        self.calls: list[tuple[type[BaseModel], str, str]] = []

    def complete(self, system: str, user: str, schema: type[T]) -> T:
        self.calls.append((schema, system, user))
        return schema.model_validate(self._respond(schema, user).model_dump())


def turn_block(text: str) -> str:
    """Wraps the text being handled. Every prompt about a turn or probe ends with this block."""
    return f"{_OPEN}{text}{_CLOSE}"


def read_turn(prompt: str) -> str:
    """The text inside the last turn block. Stubs use it to see what was asked."""
    return prompt.rsplit(_OPEN, 1)[1].rsplit(_CLOSE, 1)[0]


class OpenAICompatible:
    """Any endpoint that speaks OpenAI chat completions. Errors never carry the key, prompts, or replies."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        options = {"reasoning_effort": reasoning_effort, "temperature": temperature}
        self._options = {name: value for name, value in options.items() if value is not None}
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"}, timeout=_TIMEOUT, transport=transport
        )
        self._sleep = sleep
        self._strict = True

    @property
    def cache_name(self) -> str:
        """The model and every setting that changes its answers. Pass it to `CachedLLM`."""
        return json.dumps({"model": self.model, **self._options}, sort_keys=True)

    def complete(self, system: str, user: str, schema: type[T]) -> T:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        content = self._ask(messages, schema)
        try:
            return schema.model_validate_json(_json_text(content))
        except ValidationError as error:
            problems = _problems(error)
        # Some endpoints accept a strict schema and then ignore it, so the retry spells it out.
        correction = f"That reply was not valid: {problems}. {schema_note(schema)}"
        messages += [
            {"role": "assistant", "content": content or "(no reply)"},
            {"role": "user", "content": correction},
        ]
        try:
            return schema.model_validate_json(_json_text(self._ask(messages, schema)))
        except ValidationError:
            raise LLMError(f"{self.model} twice returned something that is not a valid {schema.__name__}") from None

    def _ask(self, messages: list[dict[str, str]], schema: type[BaseModel]) -> str:
        if self._strict:
            try:
                return self._post({"messages": messages, "response_format": _strict_format(schema)})
            except _BadRequest:
                pass
        system = {"role": "system", "content": f"{messages[0]['content']}\n\n{schema_note(schema)}"}
        content = self._post({"messages": [system, *messages[1:]], "response_format": {"type": "json_object"}})
        # Providers word a schema rejection differently. That the same request now works is the proof.
        self._strict = False
        return content

    def _post(self, body: dict[str, Any]) -> str:
        """The reply text, or an empty string when the model refused. Waits out transient failures."""
        failure = ""
        for attempt in range(_TRIES):
            wait = 2.0**attempt
            try:
                response = self._client.post(self._url, json={"model": self.model, **self._options, **body})
            except _TRANSIENT as error:
                failure = type(error).__name__
            except httpx.HTTPError as error:
                # The text of some of these quotes the headers, key included.
                raise LLMError(f"{self.model}: request failed with {type(error).__name__}") from None
            else:
                failure = f"HTTP {response.status_code}"
                content = _content(response) if response.is_success else None
                if content is not None:
                    return content
                if response.status_code in (400, 422):
                    raise _BadRequest(f"{self.model}: {failure}")
                if 300 <= response.status_code < 500 and response.status_code != 429:
                    raise LLMError(f"{self.model}: {failure}")
                wait = _retry_after(response) or wait
            if attempt < _TRIES - 1:
                self._sleep(min(wait, _MAX_WAIT))
        raise LLMError(f"{self.model}: no usable response after {_TRIES} tries, last was {failure}")


class CachedLLM:
    """Remembers every answer, so a second run costs nothing. Keeps a hash of the prompt, never its text."""

    def __init__(self, inner: LLM, path: str | Path, model: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._inner = inner
        self.failures = 0
        """Calls that gave no usable answer. The run went on without them, so the caller must look."""
        self._model = model
        self._db = sqlite3.connect(path)
        # Overwrites deleted rows, so a forgotten answer does not linger in the file.
        self._db.execute("PRAGMA secure_delete = ON")
        self._db.execute("CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def close(self) -> None:
        self._db.close()

    def complete(self, system: str, user: str, schema: type[T]) -> T:
        parts = json.dumps([self._model, system, user, strict_schema(schema)], sort_keys=True)
        key = hashlib.sha256(parts.encode()).hexdigest()
        row = self._db.execute("SELECT body FROM responses WHERE key = ?", (key,)).fetchone()
        if row:
            return schema.model_validate_json(row[0])
        try:
            answer = self._inner.complete(system, user, schema)
        except LLMError:
            self.failures += 1
            raise
        with self._db:
            self._db.execute("INSERT INTO responses VALUES (?, ?)", (key, answer.model_dump_json()))
        return answer

    def forget(self, terms: Iterable[str]) -> int:
        """Drops every cached answer that mentions a term, in any letter case. Returns how many."""
        wanted = [term.casefold() for term in terms if term.strip()]
        rows = self._db.execute("SELECT key, body FROM responses").fetchall()
        doomed = [(key,) for key, body in rows if any(term in body.casefold() for term in wanted)]
        with self._db:
            self._db.executemany("DELETE FROM responses WHERE key = ?", doomed)
        return len(doomed)


def from_env(env: Mapping[str, str] = os.environ) -> OpenAICompatible:
    """The model that the LLM_* settings describe."""
    base_url, api_key, model, effort, temperature = (
        env.get(f"LLM_{name}", "").strip()
        for name in ("BASE_URL", "API_KEY", "MODEL", "REASONING_EFFORT", "TEMPERATURE")
    )
    needed = {"LLM_BASE_URL": base_url, "LLM_API_KEY": api_key, "LLM_MODEL": model}
    missing = [name for name, value in needed.items() if not value]
    if missing:
        raise ValueError(f"Set {', '.join(missing)} in the environment or in .env. See .env.example.")
    try:
        degrees = float(temperature) if temperature else None
    except ValueError:
        raise ValueError(f"LLM_TEMPERATURE must be a number, not {temperature!r}") from None
    return OpenAICompatible(base_url, api_key, model, effort or None, degrees)


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema, cut down to what strict structured output accepts."""
    return _tighten(model.model_json_schema())


_NOT_RULES = ("title", "default", "description", "properties")


def _tighten(node: Any) -> Any:
    if isinstance(node, list):
        return [_tighten(item) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return {"$ref": node["$ref"]}
    tight = {name: _tighten(part) for name, part in node.items() if name not in _NOT_RULES}
    if node.get("type") == "object":
        properties = node.get("properties", {})
        tight["properties"] = {name: _tighten(part) for name, part in properties.items()}
        tight["required"] = list(properties)
        tight["additionalProperties"] = False
    options = tight.get("anyOf", [])
    if {"type": "number"} in options:
        # Every integer is a number, and some validators refuse options that overlap.
        tight["anyOf"] = [option for option in options if option != {"type": "integer"}]
    return tight


def _strict_format(schema: type[BaseModel]) -> dict[str, Any]:
    named = {"name": schema.__name__, "strict": True, "schema": strict_schema(schema)}
    return {"type": "json_schema", "json_schema": named}


def schema_note(schema: type[BaseModel]) -> str:
    """The schema in words, for endpoints that do not enforce one. Counted in every prompt size either way."""
    shape = json.dumps(strict_schema(schema), separators=(",", ":"))
    return f"Reply with one JSON object that fits this JSON schema, and nothing else:\n{shape}"


def _content(response: httpx.Response) -> str | None:
    """The message text. None when a success status carries no message, as some gateways do on failure."""
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (ValueError, LookupError, TypeError):
        return None
    return content if isinstance(content, str) else ""


def _json_text(content: str) -> str:
    fenced = None if content.lstrip().startswith("{") else _FENCED.search(content)
    return fenced[1] if fenced else content


def _problems(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'reply'}: {e['msg']}" for e in error.errors()[:5])


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds to wait. The rare date form is left to our own backoff."""
    value = response.headers.get("retry-after", "")
    return float(value) if re.fullmatch(r"\d+(\.\d+)?", value, re.ASCII) else None
