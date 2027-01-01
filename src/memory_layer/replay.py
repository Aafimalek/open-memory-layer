"""The whole run: load, categorise, replay every chat in time order, then answer the probes."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path

from memory_layer.agent import Agent
from memory_layer.categorise import CategoriseStats, categorise
from memory_layer.forget import refresh
from memory_layer.ledger import Store, read_probes, read_transactions, read_turns
from memory_layer.llm import LLM, CachedLLM
from memory_layer.models import Category, MemoryRecord, Turn
from memory_layer.writer import remember

END_OF_DAY = time(23, 59)


@dataclass
class Run:
    """Everything the exports need."""

    stats: CategoriseStats
    categories: dict[str, Category]
    memory: dict[str, list[MemoryRecord]] = field(default_factory=dict)
    answers: dict[str, str] = field(default_factory=dict)
    contexts: list[tuple[str, int]] = field(default_factory=list)
    templates: int = 0
    """Replies that fell back to the computed lines."""


def replay(data: Path, llm: LLM, store: Store, show: Callable[[str], None] = lambda line: None) -> Run:
    """Rebuilds everything except forget markers, so a second run ends in the same memory.

    `show` gets each question and reply for reading along. Nothing else keeps the replies.
    """
    store.reset_replay()
    rows, stats = categorise(read_transactions(data / "transactions"), llm)
    store.add_transactions(rows)
    run = Run(stats, {row.txn_id: row.category or Category.OTHER for row in rows})
    agent = Agent(
        llm,
        store,
        log=lambda user_id, tokens: run.contexts.append((user_id, tokens)),
        on_forget=llm.forget if isinstance(llm, CachedLLM) else lambda terms: None,
    )

    def ask(name: str, user_id: str, text: str, at: datetime, earlier: list[str]) -> str:
        answer = agent.answer(user_id, text, at, earlier)
        run.templates += answer.used_template
        show(f"[{name} {user_id}] {text}\n    {answer.text}")
        return answer.text

    said: defaultdict[str, list[Turn]] = defaultdict(list)
    turns = read_turns(data / "conversations")
    for turn in turns:
        before = said[turn.conversation_id]
        ask(turn.ref, turn.user_id, turn.text, turn.ts, [t.text for t in before])
        remember(llm, store, turn, before)
        before.append(turn)

    probes = read_probes(data / "probes.json")
    for probe in probes:
        at = datetime.combine(probe.asked_on, END_OF_DAY)
        run.answers[probe.probe_id] = ask(probe.probe_id, probe.user_id, probe.question, at, [])

    asked_on = {probe.user_id: probe.asked_on for probe in probes}
    last_day = max([*asked_on.values(), *(t.ts.date() for t in turns)])
    users = {row.user_id for row in rows} | {t.user_id for t in turns} | asked_on.keys()
    for user_id in sorted(users):
        at = datetime.combine(asked_on.get(user_id, last_day), END_OF_DAY)
        run.memory[user_id] = refresh(store, user_id, at)
    return run
