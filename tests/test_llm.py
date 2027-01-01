"""The adapter against a fake endpoint. No key, no network, no waiting."""

import json
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from memory_layer.llm import CachedLLM, LLMError, OpenAICompatible, StubLLM, from_env, strict_schema
from memory_layer.models import DraftClaims, PayeeCategories, Plan, Reply

KEY = "not-a-real-key"
GOOD = '{"reply": "hello"}'

Step = httpx.Response | Exception


def says(content: str | None, **extra: Any) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content, **extra}}]})


class Endpoint:
    """Plays back one step per request and keeps what it was sent."""

    def __init__(self, *steps: Step, **options: Any) -> None:
        self._steps = iter(steps)
        self.requests: list[httpx.Request] = []
        self.waits: list[float] = []
        self.llm = OpenAICompatible(
            "https://llm.test/v1/",
            KEY,
            "maker/small",
            transport=httpx.MockTransport(self._handle),
            sleep=self.waits.append,
            **options,
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = next(self._steps)
        if isinstance(step, Exception):
            raise step
        return step

    def ask(self) -> str:
        return self.llm.complete("be brief", "hi", Reply).reply

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    @property
    def formats(self) -> list[str]:
        return [body["response_format"]["type"] for body in self.bodies]


def test_success_sends_a_strict_schema_and_only_the_settings_given() -> None:
    endpoint = Endpoint(says(GOOD))
    assert endpoint.ask() == "hello"
    [request], [body] = endpoint.requests, endpoint.bodies
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert set(body) == {"model", "messages", "response_format"}
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]


def test_reasoning_effort_and_temperature_are_sent_when_set() -> None:
    endpoint = Endpoint(says(GOOD), reasoning_effort="low", temperature=0.0)
    endpoint.ask()
    assert (endpoint.bodies[0]["reasoning_effort"], endpoint.bodies[0]["temperature"]) == ("low", 0.0)


@pytest.mark.parametrize("status", [400, 422])
def test_schema_rejection_falls_back_once_and_is_remembered(status: int) -> None:
    endpoint = Endpoint(httpx.Response(status, json={"error": "no json_schema here"}), says(GOOD), says(GOOD))
    assert [endpoint.ask(), endpoint.ask()] == ["hello", "hello"]
    assert endpoint.formats == ["json_schema", "json_object", "json_object"]
    assert '"reply"' in endpoint.bodies[1]["messages"][0]["content"]


def test_a_request_bad_for_another_reason_keeps_strict_mode() -> None:
    endpoint = Endpoint(httpx.Response(400), httpx.Response(400), says(GOOD))
    with pytest.raises(LLMError):
        endpoint.ask()
    assert endpoint.ask() == "hello"
    assert endpoint.formats == ["json_schema", "json_object", "json_schema"]


@pytest.mark.parametrize("bad", ['{"reply": ', '{"answer": "x"}', "sure, here you go", ""])
def test_invalid_output_is_retried_once_with_the_error(bad: str) -> None:
    endpoint = Endpoint(says(bad), says(GOOD))
    assert endpoint.ask() == "hello"
    correction = endpoint.bodies[1]["messages"][-1]
    assert correction["role"] == "user"
    assert "not valid" in correction["content"]


def test_invalid_output_twice_is_an_error() -> None:
    endpoint = Endpoint(says("private words"), says("private words"))
    with pytest.raises(LLMError) as caught:
        endpoint.ask()
    assert "private words" not in "".join(traceback.format_exception(caught.value))


def test_refusal_with_null_content_is_retried_then_an_error() -> None:
    endpoint = Endpoint(says(None, refusal="I can't help"), says(None, refusal="I can't help"))
    with pytest.raises(LLMError):
        endpoint.ask()
    assert len(endpoint.requests) == 2


@pytest.mark.parametrize(
    "wrapped", [f"```json\n{GOOD}\n```", f"```\n{GOOD}\n```", f"Here it is:\n```json\n{GOOD}\n```\n"]
)
def test_json_in_a_code_fence(wrapped: str) -> None:
    assert Endpoint(says(wrapped)).ask() == "hello"


def test_code_fence_inside_a_reply_is_left_alone() -> None:
    reply = "use ```json\n{}\n``` here"
    assert Endpoint(says(json.dumps({"reply": reply}))).ask() == reply


@pytest.mark.parametrize(
    ("failure", "waits"),
    [
        (httpx.Response(429, headers={"Retry-After": "7"}), [7.0]),
        (httpx.Response(429, headers={"Retry-After": "86400"}), [60.0]),
        (httpx.Response(429, headers={"Retry-After": "Fri, 01 Jan 2027 00:00:00 GMT"}), [1.0]),
        (httpx.Response(503), [1.0]),
        (httpx.Response(200, json={"error": {"code": 502}}), [1.0]),
        (httpx.Response(200, text="<html>"), [1.0]),
        (httpx.ReadTimeout("slow"), [1.0]),
        (httpx.ConnectError("down"), [1.0]),
    ],
)
def test_transient_failures_wait_and_retry(failure: Step, waits: list[float]) -> None:
    endpoint = Endpoint(failure, says(GOOD))
    assert endpoint.ask() == "hello"
    assert endpoint.waits == waits


@pytest.mark.parametrize("failure", [lambda: httpx.Response(500), lambda: httpx.ReadTimeout("slow")])
def test_retries_run_out(failure: Callable[[], Step]) -> None:
    endpoint = Endpoint(*(failure() for _ in range(4)))
    with pytest.raises(LLMError):
        endpoint.ask()
    assert endpoint.waits == [1.0, 2.0, 4.0]


@pytest.mark.parametrize(
    "steps",
    [
        [httpx.Response(401, json={"error": f"bad key {KEY}"})],
        [httpx.Response(400, text=KEY), httpx.Response(400, text=KEY)],
        [httpx.Response(500, text=KEY)] * 4,
        [httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}'")],
        [httpx.ReadTimeout(KEY)] * 4,
        [says(KEY), says(KEY)],
    ],
)
def test_the_key_never_reaches_an_error(steps: list[Step]) -> None:
    endpoint = Endpoint(*steps)
    with pytest.raises(LLMError) as caught:
        endpoint.ask()
    assert KEY not in "".join(traceback.format_exception(caught.value))
    assert KEY not in repr(endpoint.llm)


def nodes(schema: Any) -> list[dict[str, Any]]:
    if isinstance(schema, list):
        return [n for item in schema for n in nodes(item)]
    return [schema, *(n for item in schema.values() for n in nodes(item))] if isinstance(schema, dict) else []


@pytest.mark.parametrize("model", [DraftClaims, Plan, Reply, PayeeCategories])
def test_every_model_schema_is_valid_in_strict_mode(model: type[BaseModel]) -> None:
    schema = strict_schema(model)
    assert schema["type"] == "object"
    found = nodes(schema)
    allowed = {"type", "properties", "required", "additionalProperties", "items", "enum", "anyOf", "$ref", "$defs"}
    named = [n["properties"] for n in found if "properties" in n] + [n["$defs"] for n in found if "$defs" in n]
    for node in (n for n in found if not any(n is names for names in named)):
        assert set(node) <= allowed | {"description"}
        if "$ref" in node:
            assert set(node) == {"$ref"}
            assert node["$ref"].removeprefix("#/$defs/") in schema["$defs"]
        elif node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        else:
            assert {"type", "anyOf"} & set(node)


def test_strict_schema_cleans_defaults_titles_and_overlapping_numbers() -> None:
    class Inner(BaseModel):
        title: str = "x"

    class Outer(BaseModel):
        inner: Inner = Inner()
        value: int | float | str | None = None

    schema = strict_schema(Outer)
    assert schema["properties"]["inner"] == {"$ref": "#/$defs/Inner"}
    assert schema["properties"]["value"] == {"anyOf": [{"type": "number"}, {"type": "string"}, {"type": "null"}]}
    assert schema["required"] == ["inner", "value"]
    assert schema["$defs"]["Inner"] == {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "required": ["title"],
        "additionalProperties": False,
    }


def echo() -> StubLLM:
    return StubLLM(lambda _, user: Reply(reply=f"you said {user}"))


def test_cache_answers_the_same_question_once_even_after_reopening(tmp_path: Path) -> None:
    path, inner = tmp_path / "state" / "cache.db", echo()
    first = CachedLLM(inner, path, "m")
    assert first.complete("s", "hi", Reply) == first.complete("s", "hi", Reply)
    first.close()
    assert CachedLLM(inner, path, "m").complete("s", "hi", Reply).reply == "you said hi"
    assert len(inner.calls) == 1


def test_cache_separates_model_system_user_and_schema() -> None:
    inner = StubLLM(lambda schema, _: Reply(reply="x") if schema is Reply else PayeeCategories(items=[]))
    cache = CachedLLM(inner, ":memory:", "m")
    cache.complete("s", "u", Reply)
    cache.complete("s2", "u", Reply)
    cache.complete("s", "u2", Reply)
    cache.complete("s", "u", PayeeCategories)
    assert len(inner.calls) == 4
    plain, eager = Endpoint(), Endpoint(reasoning_effort="high")
    assert plain.llm.cache_name != eager.llm.cache_name


def test_cache_forgets_answers_that_mention_a_term(tmp_path: Path) -> None:
    path, inner = tmp_path / "cache.db", echo()
    cache = CachedLLM(inner, path, "m")
    for user in ("Kaveri loan", "gym"):
        cache.complete("s", user, Reply)
    assert cache.forget([""]) == 0
    assert cache.forget(["KAVERI", " "]) == 1
    cache.complete("s", "gym", Reply)
    assert len(inner.calls) == 2
    cache.close()
    assert b"Kaveri" not in path.read_bytes()


def test_settings_come_from_the_environment() -> None:
    given = {"LLM_BASE_URL": "https://llm.test/v1", "LLM_MODEL": "maker/small", "LLM_API_KEY": KEY}
    assert from_env(given).cache_name == '{"model": "maker/small"}'
    tuned = from_env({**given, "LLM_TEMPERATURE": "0.2", "LLM_REASONING_EFFORT": "low"})
    assert json.loads(tuned.cache_name) == {"model": "maker/small", "temperature": 0.2, "reasoning_effort": "low"}
    with pytest.raises(ValueError, match="LLM_TEMPERATURE"):
        from_env({**given, "LLM_TEMPERATURE": "warm"})


@pytest.mark.parametrize("name", ["LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"])
def test_a_missing_setting_is_named(name: str) -> None:
    given = {"LLM_BASE_URL": "https://llm.test/v1", "LLM_MODEL": "maker/small", "LLM_API_KEY": KEY, name: " "}
    with pytest.raises(ValueError, match=name) as caught:
        from_env(given)
    assert KEY not in str(caught.value)


def test_requests_are_spaced_out_only_when_a_limit_is_set() -> None:
    free_tier = Endpoint(says(GOOD), says(GOOD), requests_per_minute=12)
    free_tier.ask()
    assert free_tier.waits == []
    free_tier.ask()
    [wait] = free_tier.waits
    assert 4.5 < wait <= 5
    unlimited = Endpoint(says(GOOD), says(GOOD))
    unlimited.ask()
    unlimited.ask()
    assert unlimited.waits == []
