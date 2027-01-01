"""Writes a fresh data pack with known answers, in the shapes of `data/` and of `run_eval.py`.

uv run python -m eval.synth --seed 7 --out .state/synth/7
"""

import argparse
import csv
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from eval.case import AS_OF, Answer, Case, Deck, Perfect
from eval.users import SCENARIOS
from memory_layer.models import Category
from memory_layer.naming import brand

INSTRUCTIONS = "Replay user turns in order at the given timestamps. Your agent generates the assistant turns."


def generate(seed: int, out: Path) -> None:
    """Fills `out` with `data/`, `answers/`, and `oracle.json`. The same seed gives the same bytes."""
    deck = Deck(seed)
    cases = []
    for number, scenario in enumerate(SCENARIOS, start=11):
        case = Case(f"U{number}", deck)
        scenario(case, deck)
        cases.append(case)
    _write_data(cases, out / "data")
    _write_answers(cases, out / "answers")
    _write_json(out / "oracle.json", {"payees": _payees(cases), "turns": _turns(cases)})


def _write_data(cases: list[Case], folder: Path) -> None:
    for case in cases:
        _write_csv(
            folder / "transactions" / f"{case.user_id}.csv",
            ("txn_id", "date", "description", "amount", "direction", "balance"),
            ((r.txn_id, r.day, r.narration, f"{r.amount:.2f}", r.direction, f"{r.balance:.2f}") for r in case.rows),
        )
    chats = [(case.user_id, chat) for case in cases for chat in case.chats]
    for number, (user_id, chat) in enumerate(chats, start=1):
        cid = f"C{number:02d}"
        turns = [{"ts": s.at.isoformat(timespec="minutes"), "role": "user", "text": s.text} for s in chat]
        body = {
            "conversation_id": cid,
            "user_id": user_id,
            "instructions": INSTRUCTIONS,
            "turns": turns,
        }
        _write_json(folder / "conversations" / f"{cid}_{user_id}.json", body)
    probes = [
        {"probe_id": probe_id, "user_id": case.user_id, "asked_on": AS_OF.isoformat(), "question": question}
        for probe_id, case, question, _ in _numbered_probes(cases)
    ]
    _write_json(folder / "probes.json", probes)


def _write_answers(cases: list[Case], folder: Path) -> None:
    _write_csv(
        folder / "ground_truth" / "transactions.csv",
        ("txn_id", "user_id", "date", "amount", "direction", "category"),
        ((r.txn_id, c.user_id, r.day, f"{r.amount:.2f}", r.direction, r.category) for c in cases for r in c.rows),
    )
    for case in cases:
        body = {
            "user_id": case.user_id,
            "facts": [{"key": f.key, "value": f.value, "status": f.status} for f in case.facts],
            "must_not_store": case.must_not_store,
            "forgotten_keys": case.forgotten_keys,
            "forgotten_terms": case.forgotten_terms,
        }
        _write_json(folder / "expected_memory" / f"{case.user_id}.json", body)
    probes = [
        {
            "probe_id": probe_id,
            "user_id": case.user_id,
            "question": question,
            "kind": answer.kind,
            "reference": answer.reference,
            "keywords_all": answer.every,
            "keywords_any": answer.some,
            "keywords_none": answer.none,
        }
        for probe_id, case, question, answer in _numbered_probes(cases)
    ]
    _write_json(folder / "probes_with_answers.json", probes)


def _numbered_probes(cases: list[Case]) -> list[tuple[str, Case, str, Answer]]:
    every = [(case, question, answer) for case in cases for question, answer in case.probes]
    return [(f"P{i:02d}", *probe) for i, probe in enumerate(every, start=1)]


def _payees(cases: list[Case]) -> dict[str, Category]:
    """The true category of every payee slug. A former employer's settlement row does not rename the employer."""
    known: dict[str, Category] = {}
    rows = [r for case in cases for r in case.rows]
    for row in sorted(rows, key=lambda r: r.category == Category.OTHER):
        known.setdefault(brand(row.narration), row.category)
    return dict(sorted(known.items()))


def _turns(cases: list[Case]) -> dict[str, Any]:
    """One entry per text. Two users may share a text only when a perfect model answers both the same way."""
    known: dict[str, Perfect] = {}
    for text, perfect in (entry for case in cases for entry in case.perfect):
        if known.setdefault(text, perfect) != perfect:
            raise ValueError(f"two meanings for one text: {text!r}")
    return {
        text: {"plan": p.plan.model_dump(mode="json"), "claims": [c.model_dump(mode="json") for c in p.claims]}
        for text, p in known.items()
    }


def _write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def _write_json(path: Path, body: object) -> None:
    """Escapes non-ASCII, because the scorer opens files with the machine's own encoding."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    generate(args.seed, args.out)
    print(f"wrote {args.out}")
