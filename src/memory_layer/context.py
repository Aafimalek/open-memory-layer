"""The size and the honesty of what goes to and comes from the model: token limit and number check."""

import math
import re
from collections.abc import Iterable, Sequence
from functools import lru_cache

import tiktoken
from pydantic import BaseModel

from memory_layer.llm import schema_note, turn_block
from memory_layer.money import numbers_in

LIMIT = 1_400
"""The brief allows 1,500. Providers count a little differently from `tiktoken`, so we stop earlier."""

_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)
_LIST_NUMBER = re.compile(r"^\s*\d{1,2}[.)]\s", re.MULTILINE)
_TOLERANCE = 0.005


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding | None:
    """None when the encoding file cannot be downloaded, as on a machine without a network."""
    try:
        return tiktoken.get_encoding("o200k_base")
    except Exception:
        return None


def count_tokens(text: str) -> int:
    encoding = _encoding()
    return len(encoding.encode(text, disallowed_special=())) if encoding else math.ceil(len(text) / 3)


def fit(
    system: str,
    schema: type[BaseModel],
    today: str,
    sections: Sequence[tuple[str, Sequence[str]]],
    earlier: Sequence[str],
    text: str,
) -> tuple[str, int]:
    """The user prompt and the token count of the whole call, answer schema included, never above `LIMIT`.

    `sections` come most important first, and so do the lines in each. When space runs out the
    oldest chat turns go first, then lines from the end of the last section.
    """
    kept = [(title, list(lines)) for title, lines in sections]
    turns = [" ".join(t.split())[:200] for t in earlier]
    fixed = count_tokens(f"{system}" + schema_note(schema))
    while True:
        prompt = _render(today, kept, turns, text)
        size = fixed + count_tokens(prompt)
        if size <= LIMIT:
            return prompt, size
        if turns:
            turns.pop(0)
        elif lines := next((lines for _, lines in reversed(kept) if lines), None):
            lines.pop()
        else:
            text = text[: len(text) * 3 // 4]


def _render(today: str, sections: Iterable[tuple[str, list[str]]], turns: Sequence[str], text: str) -> str:
    parts = [f"Today is {today}."]
    for title, lines in [*sections, ("Earlier messages from the user, oldest first", turns)]:
        if lines:
            parts.append(f"{title}:\n" + "\n".join(f"- {line}" for line in lines))
    return "\n\n".join([*parts, turn_block(text)])


def unsupported_numbers(reply: str, sources: Iterable[str]) -> list[float]:
    """Numbers in the reply that appear in no source. The model may copy figures, never make them."""
    known = {n for source in sources for n in _figures(source)}
    return [
        n
        for n in _figures(_LIST_NUMBER.sub("", reply))
        if not any(abs(n - k) <= _TOLERANCE * max(abs(k), abs(n)) for k in known)
    ]


def _figures(text: str) -> list[float]:
    return numbers_in(text) + [float(n) for n in _ORDINAL.findall(text)]
