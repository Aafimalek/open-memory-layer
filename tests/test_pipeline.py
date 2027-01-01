"""Whole runs without a key: synthetic users with a perfect stand-in, and the real data with a dead model."""

import json
from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel

from eval import run_eval
from eval.oracle import OracleLLM
from eval.synth import generate
from memory_layer.export import ANSWERS, CATEGORIES, CONTEXTS, MEMORY, problems, write_exports
from memory_layer.ledger import Store
from memory_layer.llm import LLMError, StubLLM
from memory_layer.models import DraftClaims, Plan
from memory_layer.replay import replay

T = TypeVar("T", bound=BaseModel)
ROOT = Path(__file__).parent.parent
SEED = 41


class DeadLLM:
    def complete(self, system: str, user: str, schema: type[T]) -> T:
        raise LLMError("unreachable")


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One synthetic seed, run twice against the same database. The exports are `first` and `second`."""
    out = tmp_path_factory.mktemp("synth")
    generate(SEED, out)
    store = Store(out / "memory.db")
    for name in ("first", "second"):
        write_exports(replay(out / "data", OracleLLM(out / "oracle.json"), store), out / name)
    store.close()
    return out


def test_perfect_model_scores_full_marks_with_the_official_script(folder: Path) -> None:
    submission, answers = str(folder / "first"), str(folder / "answers")
    memory = run_eval.score_memory(submission, answers)
    assert run_eval.score_categories(submission, answers)["category_accuracy_pct"] == 100
    assert (memory["memory_precision_pct"], memory["memory_recall_pct"]) == (100, 100)
    assert (memory["stale_facts"], memory["leaks"], memory["forget_failures"]) == (0, 0, 0)
    assert memory["conflict_flagged"]
    assert run_eval.score_probes(submission, answers)["failed"] == []
    assert run_eval.score_context(submission)["over_budget_calls"] == 0


def test_second_run_gives_the_same_memory(folder: Path) -> None:
    assert (folder / "first" / MEMORY).read_bytes() == (folder / "second" / MEMORY).read_bytes()
    assert (folder / "first" / ANSWERS).read_bytes() == (folder / "second" / ANSWERS).read_bytes()


def test_private_remarks_and_forgotten_topics_are_not_in_any_file(folder: Path) -> None:
    """Looks at the raw database too. Bank rows are the user's own statement, so they are cleared first."""
    store = Store(folder / "memory.db")
    store.db.execute("DELETE FROM transactions")
    store.db.commit()
    store.db.execute("VACUUM")
    store.close()
    kept = (folder / "memory.db").read_bytes().lower() + (folder / "second" / MEMORY).read_bytes().lower()
    for path in (folder / "answers" / "expected_memory").glob("*.json"):
        expected = json.loads(path.read_text(encoding="utf-8"))
        for term in expected["must_not_store"]:
            assert term.encode() not in kept, f"{expected['user_id']}: {term}"


def test_a_fact_told_in_a_turn_shapes_the_next_reply_but_not_its_own(tmp_path: Path) -> None:
    (tmp_path / "transactions").mkdir()
    (tmp_path / "conversations").mkdir()
    header = "txn_id,date,description,amount,direction,balance"
    row = "A-1,2026-08-03,UPI/1/ZOMATO/z@x/Payment,500.00,debit,9000.00"
    (tmp_path / "transactions" / "A.csv").write_text(f"{header}\n{row}\n", encoding="utf-8")
    times = ("2026-09-01T10:00", "2026-09-01T10:01")
    turns = [{"ts": ts, "role": "user", "text": "I pay 20k rent in cash"} for ts in times]
    chat = {"conversation_id": "C1", "user_id": "A", "turns": turns}
    (tmp_path / "conversations" / "C1_A.json").write_text(json.dumps(chat), encoding="utf-8")
    (tmp_path / "probes.json").write_text("[]", encoding="utf-8")

    def respond(schema: type[BaseModel], prompt: str) -> BaseModel:
        if schema is Plan:
            unused = dict.fromkeys(("category", "period", "direction", "text", "amount", "one_off", "n"))
            recall = {"fn": "recall", "key": "rent_amount", **unused}
            return Plan.model_validate({"intent": "question", "forget_topic": None, "calls": [recall]})
        if schema is DraftClaims:
            when = {"kind": "none", **dict.fromkeys(("unit", "n", "day", "month", "year", "tense"))}
            rent = {"family": "rent_amount", "subject": "", "op": "assert", "value": 20_000, "when": when}
            labels = {"is_change": False, "certainty": "definite", "sensitive": False, "instruction": False}
            return DraftClaims.model_validate({"claims": [rent | labels]})
        raise LLMError("use the computed lines")

    shown: list[str] = []
    replay(tmp_path, StubLLM(respond), Store(), show=shown.append)
    assert "₹20,000" not in shown[0]
    assert "₹20,000" in shown[1]


def test_real_data_gives_a_complete_export_without_a_model(tmp_path: Path) -> None:
    write_exports(replay(ROOT / "data", DeadLLM(), Store()), tmp_path)
    assert problems(tmp_path, ROOT / "data") == []


def test_broken_exports_are_reported(folder: Path, tmp_path: Path) -> None:
    for name in (MEMORY, ANSWERS, CATEGORIES, CONTEXTS):
        (tmp_path / name).write_bytes((folder / "first" / name).read_bytes())
    assert problems(tmp_path, folder / "data") == []

    answers = json.loads((tmp_path / ANSWERS).read_text(encoding="utf-8"))
    dropped = next(iter(answers))
    del answers[dropped]
    (tmp_path / ANSWERS).write_text(json.dumps(answers), encoding="utf-8")
    with (tmp_path / CONTEXTS).open("a", encoding="utf-8") as log:
        log.write('{"user_id": "X", "context_tokens": 1600}\n')
    found = problems(tmp_path, folder / "data")
    assert f"probe {dropped} is missing" in found
    assert any("context budget" in problem for problem in found)


@pytest.mark.skipif(not (ROOT / "export" / MEMORY).exists(), reason="no export has been committed yet")
def test_committed_export_is_complete() -> None:
    assert problems(ROOT / "export", ROOT / "data") == []
