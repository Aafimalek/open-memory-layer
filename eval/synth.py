"""Writes a fresh data pack with known answers, in the shapes of `data/` and of `run_eval.py`.

uv run python -m eval.synth --seed 7 --out .state/synth/7
"""

import argparse
import csv
import json
from collections.abc import Iterable, Sequence
from datetime import timedelta
from pathlib import Path
from random import Random
from typing import Any

from eval.scenarios import SCENARIOS
from eval.user import AS_OF, User
from memory_layer.naming import brand

INSTRUCTIONS = "Replay user turns in order at the given timestamps. Your agent generates the assistant turns."


def generate(seed: int, out: Path) -> None:
    """Fills `out` with `data/`, `answers/`, and `oracle.json`. The same seed gives the same bytes."""
    rng = Random(seed)
    taken: set[str] = set()
    users = [User(f"U{number}", rng, taken) for number in range(11, 17)]
    for user, scenario in zip(users, SCENARIOS, strict=True):
        scenario(user)
    _write_transactions(users, out)
    _write_conversations(users, out)
    _write_probes(users, out)
    _write_expected_memory(users, out)
    _write_oracle(users, out)


def _write_transactions(users: list[User], out: Path) -> None:
    truth = []
    for user in users:
        rows = [(r.txn_id, r.day, r.narration, f"{r.amount}.00", r.direction, f"{r.balance}.00") for r in user.rows]
        header = ("txn_id", "date", "description", "amount", "direction", "balance")
        _write_csv(out / f"data/transactions/{user.user_id}.csv", header, rows)
        truth += [(r.txn_id, user.user_id, r.day, f"{r.amount}.00", r.direction, r.category) for r in user.rows]
    header = ("txn_id", "user_id", "date", "amount", "direction", "category")
    _write_csv(out / "answers/ground_truth/transactions.csv", header, truth)


def _write_conversations(users: list[User], out: Path) -> None:
    """One turn every two minutes."""
    chats = [(user.user_id, start, texts) for user in users for start, texts in user.chats]
    for number, (user_id, start, texts) in enumerate(chats, start=1):
        times = [(start + timedelta(minutes=2 * i)).isoformat(timespec="minutes") for i in range(len(texts))]
        body = {
            "conversation_id": f"C{number:02d}",
            "user_id": user_id,
            "instructions": INSTRUCTIONS,
            "turns": [{"ts": ts, "role": "user", "text": text} for ts, text in zip(times, texts, strict=True)],
        }
        _write_json(out / f"data/conversations/C{number:02d}_{user_id}.json", body)


def _write_probes(users: list[User], out: Path) -> None:
    probes = [(user.user_id, question, answer) for user in users for question, answer in user.probes]
    asked, answers = [], []
    for number, (user_id, question, answer) in enumerate(probes, start=1):
        probe = {"probe_id": f"P{number:02d}", "user_id": user_id, "question": question}
        asked.append({**probe, "asked_on": AS_OF.isoformat()})
        answers.append({**probe, **answer})
    _write_json(out / "data/probes.json", asked)
    _write_json(out / "answers/probes_with_answers.json", answers)


def _write_expected_memory(users: list[User], out: Path) -> None:
    for user in users:
        body = {
            "user_id": user.user_id,
            "facts": user.facts,
            "must_not_store": user.must_not_store,
            "forgotten_keys": user.forgotten_keys,
            "forgotten_terms": user.forgotten_terms,
        }
        _write_json(out / f"answers/expected_memory/{user.user_id}.json", body)


def _write_oracle(users: list[User], out: Path) -> None:
    """What a perfect model returns: the category of every payee, and the plan and claims for every text."""
    rows = [row for user in users for row in user.rows]
    # "Other" goes first, so a former employer's settlement row does not decide the employer's category.
    rows.sort(key=lambda row: row.category != "other")
    payees = {brand(row.narration): row.category for row in rows}

    turns: dict[str, Any] = {}
    for text, plan, claims in (entry for user in users for entry in user.perfect):
        perfect = {"plan": plan.model_dump(mode="json"), "claims": [claim.model_dump(mode="json") for claim in claims]}
        if turns.setdefault(text, perfect) != perfect:
            raise ValueError(f"two meanings for one text: {text!r}")
    _write_json(out / "oracle.json", {"payees": payees, "turns": turns})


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
