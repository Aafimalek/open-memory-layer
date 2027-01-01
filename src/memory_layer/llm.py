"""The one door to a language model. Every call asks for a typed answer."""

from collections.abc import Callable
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

_OPEN, _CLOSE = "<turn>\n", "\n</turn>"


class LLMError(RuntimeError):
    """The model could not be reached or kept returning something that does not fit the schema."""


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
