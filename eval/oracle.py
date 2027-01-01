"""Stands in for a perfect language model, so the whole pipeline can run without a key.

It drafts bad claims too (hedged, sensitive, instruction-like), labelled honestly, as a real model
would. Keeping them out of memory stays the product's job.
"""

import json
import re
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from memory_layer.llm import LLMError, read_turn
from memory_layer.models import DraftClaims, PayeeCategories, Plan, Reply
from memory_layer.naming import brand

T = TypeVar("T", bound=BaseModel)


class OracleLLM:
    """Implements the `LLM` protocol from the `oracle.json` that `eval.synth` writes."""

    def __init__(self, path: Path) -> None:
        known = json.loads(path.read_text(encoding="utf-8"))
        self._payees: dict[str, str] = known["payees"]
        self._turns: dict[str, dict[str, Any]] = known["turns"]

    def complete(self, system: str, user: str, schema: type[T]) -> T:
        if schema is Reply:
            raise LLMError("the oracle writes no prose, so the agent must use its own computed lines")
        if schema is PayeeCategories:
            known = [payee for payee in _listed(user) if brand(payee) in self._payees]
            answer = {"items": [{"payee": payee, "category": self._payees[brand(payee)]} for payee in known]}
        elif schema is DraftClaims:
            answer = {"claims": self._turn(user)["claims"]}
        elif schema is Plan:
            answer = self._turn(user)["plan"]
        else:
            raise TypeError(f"the oracle has no answer for {schema.__name__}")
        return schema.model_validate(answer)

    def _turn(self, prompt: str) -> dict[str, Any]:
        """An unknown text is a broken prompt or test bed, so it fails loudly instead of as an `LLMError`."""
        text = read_turn(prompt)
        if text not in self._turns:
            raise KeyError(f"no oracle entry for {text!r}")
        return self._turns[text]


def _listed(prompt: str) -> list[str]:
    """The payees in a prompt, exactly as written there: a JSON list, or one on each line."""
    found = re.search(r"\[.*\]", prompt, re.DOTALL)
    return json.loads(found[0]) if found else [line.strip() for line in prompt.splitlines() if line.strip()]
