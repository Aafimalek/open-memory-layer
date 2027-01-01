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
        requests_per_minute: float | None = None,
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
        self._gap = 60 / requests_per_minute if requests_per_minute else 0.0
        self._last_request = float("-inf")

    @property
    def cache_name(self) -> str:
        """The model and every setting that changes its answers. Pass it to `CachedLLM`."""
        return json.dumps({"model": self.model, **self._options}, sort_keys=True)

    def complete(self, system: str, user: str, schema: type[T]) -> T:
        """Asks and validates. An invalid reply goes back once with its problems, then we give up."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        for _ in range(2):
            reply = self._ask(messages, schema)
            try:
                return schema.model_validate_json(_json_text(reply))
            except ValidationError as error:
                # Some endpoints accept a strict schema and then ignore it, so the retry spells it out.
                correction = f"That reply was not valid: {_problems(error)}. {schema_note(schema)}"
            messages.append({"role": "assistant", "content": reply or "(no reply)"})
            messages.append({"role": "user", "content": correction})
        raise LLMError(f"{self.model} twice returned something that is not a valid {schema.__name__}")

    def _ask(self, messages: list[dict[str, str]], schema: type[BaseModel]) -> str:
        """Asks in strict schema mode. An endpoint without it gets plain JSON mode and the schema in words."""
        if self._strict:
            strict = {"name": schema.__name__, "strict": True, "schema": strict_schema(schema)}
            try:
                return self._post(messages, {"type": "json_schema", "json_schema": strict})
            except _BadRequest:
                pass
        system = {"role": "system", "content": f"{messages[0]['content']}\n\n{schema_note(schema)}"}
        reply = self._post([system, *messages[1:]], {"type": "json_object"})
        # Providers word a schema rejection differently. That the same request now works is the proof.
        self._strict = False
        return reply

    def _post(self, messages: list[dict[str, str]], response_format: dict[str, Any]) -> str:
        """The reply text, or an empty string when the model refused. Waits out transient failures."""
        body = {"model": self.model, **self._options, "messages": messages, "response_format": response_format}
        failure = ""
        for attempt in range(_TRIES):
            wait = 2.0**attempt
            too_early = self._last_request + self._gap - time.monotonic()
            if too_early > 0:  # free tiers allow few requests a minute
                self._sleep(too_early)
            self._last_request = time.monotonic()
            try:
                response = self._client.post(self._url, json=body)
            except _TRANSIENT as error:
                failure = type(error).__name__
            except httpx.HTTPError as error:
                # The text of some of these quotes the headers, key included.
                raise LLMError(f"{self.model}: request failed with {type(error).__name__}") from None
            else:
                status = response.status_code
                failure = f"HTTP {status}"
                reply = _reply_text(response) if response.is_success else None
                if reply is not None:
                    return reply
                if status in (400, 422):
                    raise _BadRequest(f"{self.model}: {failure}")
                if 300 <= status < 500 and status != 429:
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
        self._model = model
        self.failures = 0
        """Calls that gave no usable answer. The run went on without them, so the caller must look."""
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

    def setting(name: str) -> str:
        return env.get(name, "").strip()

    def number(name: str) -> float | None:
        try:
            return float(setting(name)) if setting(name) else None
        except ValueError:
            raise ValueError(f"{name} must be a number, not {setting(name)!r}") from None

    missing = [name for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not setting(name)]
    if missing:
        raise ValueError(f"Set {', '.join(missing)} in the environment or in .env. See .env.example.")
    return OpenAICompatible(
        setting("LLM_BASE_URL"),
        setting("LLM_API_KEY"),
        setting("LLM_MODEL"),
        setting("LLM_REASONING_EFFORT") or None,
        number("LLM_TEMPERATURE"),
        number("LLM_REQUESTS_PER_MINUTE"),
    )


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema, cut down to what strict structured output accepts."""
    return _tighten(model.model_json_schema())


def _tighten(node: Any) -> Any:
    """Strict mode wants every field required, no extra fields, and no titles, defaults, or descriptions."""
    if isinstance(node, list):
        return [_tighten(item) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return {"$ref": node["$ref"]}
    dropped = ("title", "default", "description", "properties")
    tight = {name: _tighten(part) for name, part in node.items() if name not in dropped}
    if node.get("type") == "object":
        # Handled apart, because here "title" would be the name of a field.
        properties = node.get("properties", {})
        tight["properties"] = {name: _tighten(part) for name, part in properties.items()}
        tight["required"] = list(properties)
        tight["additionalProperties"] = False
    options = tight.get("anyOf", [])
    if {"type": "number"} in options:
        # Every integer is a number, and some validators refuse options that overlap.
        tight["anyOf"] = [option for option in options if option != {"type": "integer"}]
    return tight


def schema_note(schema: type[BaseModel]) -> str:
    """The schema in words, for endpoints that do not enforce one. Counted in every prompt size either way."""
    shape = json.dumps(strict_schema(schema), separators=(",", ":"))
    return f"Reply with one JSON object that fits this JSON schema, and nothing else:\n{shape}"


def _reply_text(response: httpx.Response) -> str | None:
    """The message text. None when a success status carries no message, as some gateways do on failure."""
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (ValueError, LookupError, TypeError):
        return None
    return content if isinstance(content, str) else ""


def _json_text(reply: str) -> str:
    """The JSON without the code fence some models put around it."""
    if reply.lstrip().startswith("{"):
        return reply
    fenced = _FENCED.search(reply)
    return fenced[1] if fenced else reply


def _problems(error: ValidationError) -> str:
    """The first five problems in words, such as "reply: Field required"."""
    problems = []
    for problem in error.errors()[:5]:
        field = ".".join(str(part) for part in problem["loc"]) or "reply"
        problems.append(f"{field}: {problem['msg']}")
    return "; ".join(problems)


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds to wait. The rare date form is left to our own backoff."""
    value = response.headers.get("retry-after", "")
    return float(value) if re.fullmatch(r"\d+(\.\d+)?", value, re.ASCII) else None
