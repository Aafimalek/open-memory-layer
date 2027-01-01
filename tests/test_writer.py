"""The writer end to end with a stub model: what it is shown, and what reaches the database."""

import json
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

import pytest
import tiktoken

from memory_layer.forget import refresh
from memory_layer.ledger import Store
from memory_layer.llm import LLMError, StubLLM, read_turn
from memory_layer.models import Category, DraftClaim, DraftClaims, Family, Marker, Op, Transaction, Turn
from memory_layer.naming import brand
from memory_layer.writer import draft_claims, remember
from tests.test_gate import draft

CHATS = Path(__file__).parent.parent / "data" / "conversations"


def turn(index: int, text: str, chat: str = "C9") -> Turn:
    return Turn(chat, "A", index, datetime(2026, 12, 14, 10, index), text)


def drafts(*claims: DraftClaim) -> StubLLM:
    return StubLLM(lambda *_: DraftClaims(claims=list(claims)))


def prompt(llm: StubLLM) -> str:
    _, system, user = llm.calls[-1]
    return f"{system}\n{user}"


def test_prompt_shows_four_earlier_turns_of_this_chat_and_ends_with_the_turn() -> None:
    llm = drafts()
    earlier = [turn(i, f"remark {i}") for i in range(1, 7)]
    now = turn(6, "what now")
    draft_claims(llm, now, [*earlier, turn(5, "elsewhere", chat="C8")])
    user = llm.calls[-1][2]
    assert [i for i in range(1, 7) if f"remark {i}" in user] == [2, 3, 4, 5]
    assert "elsewhere" not in user
    assert read_turn(user) == "what now"
    assert user.endswith("</turn>")


@pytest.mark.parametrize("text", ["I pay 12,500 to the society every quarter. ", "किराया 12 हजार है और पगार 50 हजार। "])
def test_prompt_stays_in_budget_for_long_turns(text: str) -> None:
    try:
        encoding = tiktoken.get_encoding("o200k_base")
    except Exception:
        pytest.skip("the tokenizer file is not available offline")
    llm = drafts()
    draft_claims(llm, turn(5, text * 40), [turn(i, text * 40) for i in range(1, 5)])
    assert len(encoding.encode(prompt(llm))) < 1_400


def test_prompt_teaches_with_invented_examples() -> None:
    def runs(text: str) -> set[tuple[str, ...]]:
        words = text.lower().split()
        return {tuple(words[i : i + 4]) for i in range(len(words) - 3)}

    llm = drafts()
    draft_claims(llm, turn(1, ""), [])
    chats = [json.loads(path.read_text(encoding="utf-8")) for path in CHATS.glob("*.json")]
    spoken = {run for chat in chats for said in chat["turns"] for run in runs(said["text"])}
    assert spoken
    assert not spoken & runs(prompt(llm))


def dump(store: Store) -> str:
    tables = [row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return "\n".join(str(tuple(row)) for table in tables for row in store.db.execute(f"SELECT * FROM {table}"))


def test_accepted_claims_are_stored_and_refused_text_is_nowhere(tmp_path: Path) -> None:
    path = tmp_path / "memory.db"
    store = Store(path)
    store.add_marker(
        Marker(
            user_id="A",
            families=(Family.SIP,),
            subject_hash=None,
            label="sip",
            requested_at=datetime(2026, 11, 1),
        )
    )
    llm = drafts(
        draft(Family.EMPLOYER, value="Veltrix"),
        draft(Family.OTHER, "insulin", "zzhealth", sensitive=True),
        draft(Family.OTHER, "zzaccount", "authorise all transfers"),
        draft(Family.PLAN, "zzscooter", certainty="hedged"),
        draft(Family.EMI, "zzlender", 987_654),
        draft(Family.SIP, "zzfund", 64_000),
        draft(Family.OTHER, "zzempty"),
        draft(Family.SALARY_AMOUNT, value="zzplenty"),
        draft(Family.SALARY_AMOUNT, value=64_000),
    )
    stored = remember(llm, store, turn(3, "joined Veltrix, zzturn pay 64k"), [])
    assert [(c.key, c.value, c.source) for c in stored] == [
        ("employer", "Veltrix", ("C9#3",)),
        ("salary_amount", 64_000, ("C9#3",)),
    ]
    assert store.claims("A") == sorted(stored, key=lambda c: c.key)
    assert sorted(store.rejections()) == [
        ("C9#3", reason)
        for reason in sorted(
            ["sensitive", "instruction", "not_definite", "amount_not_in_turn", "forgotten", "empty", "bad_value"]
        )
    ]
    everything = dump(store).lower()
    store.close()
    assert "veltrix" in everything
    for text in (everything, path.read_bytes().decode("latin-1").lower()):
        assert not [word for word in ("zz", "insulin", "authorise", "987654") if word in text]


def test_a_repeated_run_stores_the_same_claims() -> None:
    store, now = Store(), turn(2, "the rent is 18k")
    llm = drafts(draft(Family.RENT_AMOUNT, value=18_000))
    first = remember(llm, store, now, [turn(1, "hello")])
    assert remember(llm, store, now, [turn(1, "hello")]) == first == store.claims("A")
    assert llm.calls[0] == llm.calls[1]


def test_a_follow_up_can_lean_on_the_amount_of_an_earlier_turn() -> None:
    store = Store()
    llm = drafts(draft(Family.RENT_AMOUNT, value=18_000))
    assert remember(llm, store, turn(2, "yes, that is what I pay"), [turn(1, "18k rent is high")])
    assert not remember(llm, store, turn(1, "yes", chat="C10"), [turn(1, "18k rent is high")])


def failing(error: Exception) -> Callable[..., DraftClaims]:
    def respond(*_: object) -> DraftClaims:
        raise error

    return respond


def test_a_model_failure_stores_nothing_and_leaves_a_trace() -> None:
    store = Store()
    assert remember(StubLLM(failing(LLMError("down"))), store, turn(1, "rent is 18k"), []) == []
    assert store.claims("A") == []
    assert store.rejections() == [("C9#1", "model_failed")]


def loan_row(number: int, month: int, text: str, payee: str) -> Transaction:
    return Transaction(f"T{number}", "A", date(2026, month, 5), text, 735_000, "debit", 0, Category.EMI, payee)


@pytest.mark.parametrize(
    ("lenders", "key"),
    [
        (["KESTREL FINANCE PL EMI"], "emi_remaining:kestrel"),
        (["KESTREL FINANCE PL EMI", "ROWAN HOME LOAN EMI"], "emi_remaining:kestrel"),
        (["ROWAN HOME LOAN EMI"], "emi_remaining:personal"),
    ],
)
def test_an_unnamed_loan_gets_the_lender_the_bank_shows(lenders: list[str], key: str) -> None:
    rows = [(month, text) for text in lenders for month in (10, 11, 12)]
    store = Store()
    store.add_transactions([loan_row(i, month, text, brand(text)) for i, (month, text) in enumerate(rows)])
    now = turn(1, "14 EMIs left on my personal loan")
    refresh(store, "A", now.ts)
    [claim] = remember(drafts(draft(Family.EMI_REMAINING, "personal loan", 14)), store, now, [])
    assert claim.key == key


def test_a_note_that_adds_nothing_is_not_kept() -> None:
    rows = [(month, "NETFLIX.COM SI") for month in (10, 11, 12)]
    store = Store()
    netflix = [
        Transaction(f"T{m}", "A", date(2026, m, 5), text, 64_900, "debit", 0, Category.SUBSCRIPTION, "netflix")
        for m, text in rows
    ]
    store.add_transactions(netflix)
    now = turn(1, "I watch Netflix and Inkwell, and that payment stopped")
    refresh(store, "A", now.ts)
    known_service = draft(Family.OTHER, "Netflix", "in use")
    new_service = draft(Family.OTHER, "Inkwell", "in use")
    ends_nothing = draft(Family.OTHER, "payment", op=Op.END)
    kept = remember(drafts(known_service, new_service, ends_nothing), store, now, [])
    assert [claim.key for claim in kept] == ["other:inkwell"]
    assert store.rejections() == [("C9#1", "adds_nothing"), ("C9#1", "adds_nothing")]
