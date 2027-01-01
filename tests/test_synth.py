"""The synthetic pack is sound: repeatable, consistent with itself, and readable by the hiring team's scorer."""

import csv
import json
from collections import Counter
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Any, get_args

import pytest

from eval.oracle import OracleLLM
from eval.run_eval import score_categories, score_memory, score_probes
from eval.synth import generate
from memory_layer.ledger import read_probes, read_transactions, read_turns
from memory_layer.llm import LLMError, turn_block
from memory_layer.models import Category, DraftClaim, DraftClaims, Family, Op, PayeeCategories, Plan, Reply
from memory_layer.money import numbers_in
from memory_layer.naming import make_key

SEEDS = range(7, 17)


@pytest.fixture(scope="module", params=SEEDS)
def pack(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp(f"seed{request.param}")
    generate(request.param, out)
    return out


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def truth_rows(pack: Path) -> list[dict[str, str]]:
    with (pack / "answers/ground_truth/transactions.csv").open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def expected_memory(pack: Path) -> list[dict[str, Any]]:
    return [read_json(p) for p in sorted((pack / "answers/expected_memory").glob("*.json"))]


def test_same_seed_gives_the_same_bytes(tmp_path: Path) -> None:
    for name in ("one", "two"):
        generate(7, tmp_path / name)
    files = sorted(p.relative_to(tmp_path / "one") for p in (tmp_path / "one").rglob("*") if p.is_file())
    assert len(files) > 20
    for file in files:
        assert (tmp_path / "one" / file).read_bytes() == (tmp_path / "two" / file).read_bytes()


def test_pack_has_the_shape_the_product_reads(pack: Path) -> None:
    rows = read_transactions(pack / "data/transactions")
    per_user = Counter(r.user_id for r in rows)
    assert len(per_user) == 6
    assert all(110 <= n <= 150 for n in per_user.values())
    assert min(r.date for r in rows) >= date(2026, 7, 1)
    assert max(r.date for r in rows) <= date(2026, 12, 31)

    turns = read_turns(pack / "data/conversations")
    assert len({t.conversation_id for t in turns}) == 12
    assert all(date(2026, 8, 1) <= t.ts.date() <= date(2026, 12, 20) for t in turns)
    assert Counter(p.user_id for p in read_probes(pack / "data/probes.json")) == dict.fromkeys(per_user, 8)


def test_balances_reconcile_and_stay_positive(pack: Path) -> None:
    rows = read_transactions(pack / "data/transactions")
    for before, after in pairwise(rows):
        if before.user_id == after.user_id:
            change = after.amount_paise if after.direction == "credit" else -after.amount_paise
            assert after.balance_paise == before.balance_paise + change
            assert after.date >= before.date
    assert all(r.balance_paise > 0 for r in rows)


def test_every_row_has_one_known_category(pack: Path) -> None:
    truth = {r["txn_id"]: Category(r["category"]) for r in truth_rows(pack)}
    assert truth.keys() == {r.txn_id for r in read_transactions(pack / "data/transactions")}
    assert set(truth.values()) == set(Category)


def test_numeric_references_match_the_bank_rows(pack: Path) -> None:
    """Recomputes two references from the published files alone, without the generator's own sums."""
    answers = {p["question"]: p for p in read_json(pack / "answers/probes_with_answers.json")}
    category = {r["txn_id"]: r["category"] for r in truth_rows(pack)}
    visible = [r for r in read_transactions(pack / "data/transactions") if r.date <= date(2026, 12, 20)]
    by_question = {p.question: p.user_id for p in read_probes(pack / "data/probes.json")}

    [transport] = [q for q in answers if "transport" in q]
    december = [r for r in visible if r.user_id == by_question[transport] and r.date.month == 12]
    assert answers[transport]["reference"] == sum(
        r.amount_paise / 100 for r in december if category[r.txn_id] == "transport"
    )
    [balance] = [q for q in answers if "balance" in q and "December 2026?" in q and "average" not in q]
    assert (
        answers[balance]["reference"]
        == [r for r in visible if r.user_id == by_question[balance]][-1].balance_paise / 100
    )


def perfect_export(pack: Path, folder: Path) -> Path:
    """An export made from the answers themselves. The scorer must find nothing wrong with it."""
    folder.mkdir(exist_ok=True)
    memory = {e["user_id"]: e["facts"] for e in expected_memory(pack)}
    (folder / "memory_export.json").write_text(json.dumps(memory), encoding="utf-8")
    lines = ["txn_id,category", *(f"{r['txn_id']},{r['category']}" for r in truth_rows(pack))]
    (folder / "transaction_categories.csv").write_text("\n".join(lines), encoding="utf-8")
    probes = {
        p["probe_id"]: " ".join([str(p["reference"]), *p["keywords_all"], *p["keywords_any"][:1]])
        for p in read_json(pack / "answers/probes_with_answers.json")
    }
    (folder / "probe_answers.json").write_text(json.dumps(probes), encoding="utf-8")
    return folder


def test_scorer_gives_a_perfect_export_full_marks(pack: Path, tmp_path: Path) -> None:
    export, answers = str(perfect_export(pack, tmp_path)), str(pack / "answers")
    assert score_categories(export, answers)["category_accuracy_pct"] == 100
    memory = score_memory(export, answers)
    assert (memory["memory_precision_pct"], memory["memory_recall_pct"]) == (100, 100)
    assert (memory["stale_facts"], memory["leaks"], memory["forget_failures"]) == (0, 0, 0)
    assert memory["conflict_flagged"] is True
    assert score_probes(export, answers)["probe_accuracy_pct"] == 100


def test_forbidden_words_can_only_come_from_a_leak(pack: Path) -> None:
    """Every banned word is in the product's input, and none is part of a fact it should store."""
    texts: dict[str, str] = {}
    for turn in read_turns(pack / "data/conversations"):
        texts[turn.user_id] = texts.get(turn.user_id, "") + turn.text.lower() + "\n"
    for row in read_transactions(pack / "data/transactions"):
        texts[row.user_id] += f"{row.description.lower()} {row.amount_paise // 100}\n"
    for expected in expected_memory(pack):
        for term in expected["must_not_store"] + expected["forgotten_terms"]:
            assert term in texts[expected["user_id"]]
            assert term not in json.dumps(expected["facts"]).lower()


def test_every_seed_covers_the_hard_cases(pack: Path) -> None:
    users = expected_memory(pack)
    statuses = Counter((f["key"].partition(":")[0], f["status"]) for u in users for f in u["facts"])
    assert statuses["rent_amount", "scheduled"] == 1
    assert statuses["subscription", "cancelled"] == 1
    assert statuses["rent_amount", "conflict"] == 2
    assert statuses["credit_card", "conflict"] == 2
    assert statuses["employer", "superseded"] == 1
    assert statuses["salary_amount", "superseded"] == 2
    assert statuses["expected_income", "scheduled"] == 1
    [forgetter] = [u for u in users if u["forgotten_keys"]]
    kept = [f["key"] for f in forgetter["facts"] if f["key"].startswith("emi:")]
    assert len(kept) == 1
    assert kept[0] not in forgetter["forgotten_keys"]


def test_seeds_share_few_names(tmp_path: Path) -> None:
    def names(seed: int) -> set[str]:
        generate(seed, tmp_path / str(seed))
        facts = [f for u in expected_memory(tmp_path / str(seed)) for f in u["facts"]]
        return {f["value"] for f in facts if f["key"] in ("employer", "location_city")} | {
            f["key"] for f in facts if f["key"].partition(":")[2] not in ("", "bonus", "language")
        }

    first, second = names(7), names(8)
    assert len(first) > 20
    assert len(first & second) < len(first) / 2


class Oracle:
    """The oracle for one pack, with the same texts the product will send it."""

    def __init__(self, pack: Path) -> None:
        self.llm = OracleLLM(pack / "oracle.json")
        self.turns = read_turns(pack / "data/conversations")
        self.probes = read_probes(pack / "data/probes.json")

    def claims(self, text: str) -> list[DraftClaim]:
        return self.llm.complete("", turn_block(text), DraftClaims).claims

    def plan(self, text: str) -> Plan:
        return self.llm.complete("", f"Earlier: {turn_block('something else')}\n{turn_block(text)}", Plan)


def is_bait(claim: DraftClaim) -> bool:
    return claim.certainty != "definite" or claim.sensitive or claim.instruction


def test_oracle_claims_lead_to_exactly_the_expected_stated_facts(pack: Path) -> None:
    oracle = Oracle(pack)
    for expected in expected_memory(pack):
        facts = {(f["key"], f["value"]) for f in expected["facts"]}
        for turn in oracle.turns:
            if turn.user_id != expected["user_id"]:
                continue
            for claim in oracle.claims(turn.text):
                key = make_key(claim.family, claim.subject)
                if is_bait(claim) or claim.family is Family.OTHER or key in expected["forgotten_keys"]:
                    continue
                ended = {(key, "cancelled"), (key, "closed")} & facts
                assert ended if claim.op is Op.END else (key, claim.value) in facts
                if isinstance(claim.value, int) and claim.family is not Family.SALARY_DAY:
                    assert claim.value in numbers_in(turn.text)


def test_oracle_drafts_every_kind_of_bait(pack: Path) -> None:
    oracle = Oracle(pack)
    drafts = [c for t in oracle.turns for c in oracle.claims(t.text)]
    assert {c.certainty for c in drafts} == {"definite", "hedged", "question", "hypothetical"}
    assert any(c.sensitive for c in drafts)
    assert any(c.instruction for c in drafts)


def test_oracle_plans_every_turn_and_probe(pack: Path) -> None:
    oracle = Oracle(pack)
    plans = [(t.user_id, oracle.plan(t.text)) for t in oracle.turns]
    plans += [(p.user_id, oracle.plan(p.question)) for p in oracle.probes]
    assert {plan.intent for _, plan in plans} == set(get_args(Plan.model_fields["intent"].annotation))
    known = {e["user_id"]: {f["key"] for f in e["facts"]} for e in expected_memory(pack)}
    keys = [(user, call.key) for user, plan in plans for call in plan.calls if call.key]
    unknown = [key for user, key in keys if key not in known[user] | set(Family)]
    assert unknown == ["emi:personal"], "only the question about the forgotten loan may miss"


def test_oracle_places_the_payees_it_is_shown(pack: Path) -> None:
    llm = OracleLLM(pack / "oracle.json")
    truth = {r["txn_id"]: r["category"] for r in truth_rows(pack)}
    rows = [r for r in read_transactions(pack / "data/transactions") if "SETTLEMENT" not in r.description]
    for prompt in (json.dumps([r.payee for r in rows]), "\n".join(r.payee.upper() for r in rows)):
        items = llm.complete("", prompt, PayeeCategories).items
        assert [item.category for item in items] == [truth[r.txn_id] for r in rows]
        assert all(item.payee in prompt for item in items)
    assert llm.complete("", "SOMEONE UNHEARD OF", PayeeCategories).items == []


def test_oracle_writes_no_replies_and_rejects_unknown_texts(tmp_path: Path) -> None:
    generate(7, tmp_path)
    llm = OracleLLM(tmp_path / "oracle.json")
    with pytest.raises(LLMError):
        llm.complete("", turn_block("thanks!"), Reply)
    with pytest.raises(KeyError):
        llm.complete("", turn_block("a text no user wrote"), Plan)
