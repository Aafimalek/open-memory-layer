"""The four files the brief asks for, and a check that a folder of them is complete."""

import csv
import io
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from memory_layer.ledger import read_probes, read_transactions
from memory_layer.models import Category, FactType, MemoryRecord, Status
from memory_layer.replay import Run

MEMORY = "memory_export.json"
ANSWERS = "probe_answers.json"
CATEGORIES = "transaction_categories.csv"
CONTEXTS = "context_log.jsonl"
MAX_CONTEXT = 1_500


def write_exports(run: Run, folder: Path) -> None:
    """JSON stays ASCII, because the scoring script opens files in the system's own encoding."""
    folder.mkdir(parents=True, exist_ok=True)
    memory = {user: [_record(r) for r in records] for user, records in run.memory.items()}
    table = io.StringIO()
    csv.writer(table, lineterminator="\n").writerows([("txn_id", "category"), *run.categories.items()])
    log = "".join(json.dumps({"user_id": user, "context_tokens": n}) + "\n" for user, n in run.contexts)
    _replace(folder / MEMORY, json.dumps(memory, indent=2) + "\n")
    _replace(folder / ANSWERS, json.dumps(run.answers, indent=2) + "\n")
    _replace(folder / CATEGORIES, table.getvalue())
    _replace(folder / CONTEXTS, log)


def _record(record: MemoryRecord) -> dict[str, Any]:
    shape = record.model_dump(mode="json", exclude={"label"})
    return {name: value for name, value in shape.items() if name not in ("due", "derived_from") or value}


def _replace(path: Path, text: str) -> None:
    """Writes next to the target and renames, so a crash never leaves half a file."""
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(text, encoding="utf-8", newline="\n")
    draft.replace(path)


def problems(folder: Path, data: Path) -> list[str]:
    """What is wrong with an export folder for this data. Empty when it is ready to hand in."""
    missing = [name for name in (MEMORY, ANSWERS, CATEGORIES, CONTEXTS) if not (folder / name).exists()]
    if missing:
        return [f"missing {name}" for name in missing]
    found = []
    rows = read_transactions(data / "transactions")
    with (folder / CATEGORIES).open(encoding="utf-8", newline="") as handle:
        categories = {r["txn_id"]: r["category"] for r in csv.DictReader(handle)}
    found += _difference("transaction", {r.txn_id for r in rows}, categories)
    found += [f"{txn} has the unknown category {c}" for txn, c in categories.items() if c not in Category]
    answers = json.loads((folder / ANSWERS).read_text(encoding="utf-8"))
    found += _difference("probe", {p.probe_id for p in read_probes(data / "probes.json")}, answers)
    found += [f"{probe} has an empty answer" for probe, text in answers.items() if not text.strip()]
    for user, records in json.loads((folder / MEMORY).read_text(encoding="utf-8")).items():
        found += [f"{user} {r['key']}: {fault}" for r in records if (fault := _fault(r))]
    for number, line in enumerate((folder / CONTEXTS).read_text(encoding="utf-8").splitlines(), start=1):
        if not 0 < json.loads(line)["context_tokens"] < MAX_CONTEXT:
            found.append(f"call {number} is outside the context budget")
    return found


def _difference(thing: str, expected: set[str], got: Iterable[str]) -> list[str]:
    got = set(got)
    return [f"{thing} {i} is missing" for i in sorted(expected - got)] + [
        f"{thing} {i} is not in the data" for i in sorted(got - expected)
    ]


def _fault(record: dict[str, Any]) -> str:
    if record["type"] not in FactType or record["status"] not in Status:
        return "unknown type or status"
    if not record["source"]:
        return "no source"
    closed = record["valid_to"] is not None
    return "" if closed == (record["status"] == Status.SUPERSEDED) else "valid_to does not fit the status"
