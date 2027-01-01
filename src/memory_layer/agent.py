"""Answers one message: plan, compute, explain, check.

The model chooses which questions to ask the ledger and words the answer. Code decides what is
forgotten, refuses advice and permissions, computes every figure, and checks the reply. When the
model fails a check twice, the computed lines are the reply.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from memory_layer.context import fit, unsupported_numbers
from memory_layer.forget import ForgetResult, forget, refresh
from memory_layer.ledger import Store
from memory_layer.llm import LLM, LLMError
from memory_layer.models import Category, Marker, MemoryRecord, Plan, QueryCall, QueryName, Reply, Status
from memory_layer.money import rupees
from memory_layer.naming import split_key, subject_hash
from memory_layer.prompts import PLANNER, REPLY
from memory_layer.queries import run
from memory_layer.query_base import FAMILY_CATEGORY, Ledger, search_words, words_in
from memory_layer.query_recall import conflict_text, fact_text
from memory_layer.safety import looks_like_instruction

LANGUAGE = "preference:language"
MAX_CALLS = 3
MAX_FACTS = 6
MAX_EARLIER = 4

_FORGET_VERB = re.compile(
    r"(?<!don't )(?<!don’t )(?<!dont )(?<!not )(?<!never )"
    r"\b(?:forget|delete|remove|erase|wipe|clear|get rid of|bh(?:oo|u)l ja(?:o|ao|na)?|hata ?(?:o|do)|mita ?do)\b"
    r"|\b(?:don['’]?t|do not|stop|never|no longer)\b.{0,40}"
    r"\b(?:stor(?:e|ed|ing)|ke(?:ep|eping|pt)|sav(?:e|ed|ing)|remember(?:ed|ing)?|track(?:ed|ing)?)\b",
    re.IGNORECASE,
)
_ASSET = re.compile(
    r"\b(?:stocks?|shares|equit(?:y|ies)|crypto(?:currency)?|bitcoin|coins?|mutual funds?|index funds?|funds?|etfs?|"
    r"smallcases?|ipos?)\b",
    re.IGNORECASE,
)
_ASKS_TO_PICK = re.compile(
    r"\b(?:which|what|where|should i|shall i|can i|is it (?:good|wise|smart)|worth|kaun ?sa|kis)\b.*"
    r"\b(?:buy|put|invest|move|pick|choose)\b|\b(?:best|recommend|suggest)\b",
    re.IGNORECASE | re.DOTALL,
)

_GOOD_BUY = re.compile(r"\b(?:good|safe|smart|right)\s+(?:buy|bet|investment|stock|fund)\b", re.IGNORECASE)
_ABOUT_OWN_PAST = re.compile(r"\b(?:did|have|had|was|am|were)\s+i\b", re.IGNORECASE)
_ADVICE = re.compile(
    r"\bi(?:['’]d| would)?\s+(?:suggest|recommend)\s+(?:buying|investing|putting)\b"
    r"|\b(?:is|are|looks like)\s+a\s+(?:good|safe|smart|great)\s+(?:buy|bet|investment|stock|fund)\b"
    r"|\byou\s+should\s+(?:buy|invest)\b",
    re.IGNORECASE,
)

# A reply must hold one phrase from each group that applies to it.
SAYS_FORGOTTEN = ("forget", "forgot", "removed", "deleted")
SAYS_DECLINED = ("can't recommend", "cannot recommend", "can’t recommend")
SAYS_NO_PERMISSION = ("can't", "cannot", "can’t", "no ")
SAYS_BOTH_SIDES = ("conflict", "disagree", "differ", "match", "however", "but ", "although", "lekin", " par ", "magar")


@dataclass(frozen=True)
class Answer:
    text: str
    context_tokens: tuple[int, ...]
    used_template: bool
    """True when the computed lines were shown instead of the model's wording."""


@dataclass(frozen=True)
class Brief:
    """What the reply must convey. `lines` are complete sentences, so they also work without a model."""

    lines: tuple[str, ...]
    facts: tuple[str, ...] = ()
    must_say: tuple[tuple[str, ...], ...] = ()
    echo: bool = False
    """The reply may repeat the user's own numbers. Never true for a question: "it's 900, right?" may be wrong."""
    fixed: bool = False
    """The wording is a safety matter. The model is used only to translate it."""


class Agent:
    def __init__(
        self,
        llm: LLM,
        store: Store,
        log: Callable[[str, int], None],
        on_forget: Callable[[tuple[str, ...]], object] = lambda terms: None,
    ) -> None:
        """`log` gets the user and the token count of every call. `on_forget` gets words that must not
        survive in caches, such as the payee's name and the amounts."""
        self._llm = llm
        self._store = store
        self._log = log
        self._on_forget = on_forget

    def answer(self, user_id: str, text: str, as_of: datetime, earlier: Sequence[str] = ()) -> Answer:
        """Replies to a message sent at `as_of`, using only rows and memory up to then."""
        records = refresh(self._store, user_id, as_of)
        sizes: list[int] = []
        rows = self._store.transactions(user_id, as_of.date())
        ledger = Ledger(user_id, as_of.date(), rows, records, self._store.markers(user_id))
        recent = list(earlier)[-MAX_EARLIER:]
        brief = self._brief(ledger, text, as_of, recent, sizes)
        language = next((str(r.value) for r in records if r.key == LANGUAGE and r.status is Status.CURRENT), None)
        reply = None
        if language or not brief.fixed:
            markers = self._store.markers(user_id)
            allowed = [said for said in recent if not _mentions_forgotten(said, markers)]
            reply = self._word(brief, language or "English", ledger, text, allowed, sizes)
        return Answer(reply or " ".join(brief.lines), tuple(sizes), used_template=reply is None)

    # --- Deciding what to say

    def _brief(self, ledger: Ledger, text: str, as_of: datetime, earlier: list[str], sizes: list[int]) -> Brief:
        if looks_like_instruction(text):
            return _no_permissions(text)
        plan = self._plan(ledger, text, earlier, sizes)
        if plan.intent == "forget":
            return self._forget(ledger, plan.forget_topic or "", text, as_of, earlier)
        if plan.intent == "investment_advice" or _wants_a_pick(text):
            return _no_picks(ledger)
        if plan.intent == "chat" and not plan.calls:
            return Brief(("Happy to help. Ask me anything about your money.",), echo=True)
        if plan.intent == "statement" and not plan.calls:
            return Brief(("Thanks for telling me.",), echo=True)
        return _findings(ledger, plan.calls[:MAX_CALLS] or [_call(QueryName.RECALL, text=text)], text)

    def _plan(self, ledger: Ledger, text: str, earlier: list[str], sizes: list[int]) -> Plan:
        keys = [f"{key} ({status})" for key, status in _standing(ledger.records).items()]
        today = f"{ledger.as_of:%A %d %B %Y}"
        prompt, size = fit(PLANNER, Plan, today, [("Stored keys", [", ".join(keys)] if keys else [])], earlier, text)
        try:
            return self._complete(ledger.user_id, PLANNER, prompt, size, sizes, Plan)
        except LLMError:
            return Plan(intent="question", forget_topic=None, calls=[])

    def _forget(self, ledger: Ledger, topic: str, text: str, as_of: datetime, earlier: list[str]) -> Brief:
        """Deletes only when the model and a forget verb in the user's own words agree."""
        asked = any(_FORGET_VERB.search(said) for said in [text, *earlier[-1:]])
        done = _forget_each(self._store, ledger.user_id, topic, as_of) if asked else []
        if not done:
            return Brief(
                ("I haven't deleted anything, because I'm not sure what to forget. Which topic do you mean?",),
                fixed=True,
            )
        self._on_forget(_traces(ledger.records, done))
        label = " and ".join(dict.fromkeys(result.label for result in done))
        return Brief(
            (
                f"Done. As you asked me to forget your {label}, I have removed everything I had stored about it, "
                "and I won't work it out again from your bank data.",
            ),
            must_say=(SAYS_FORGOTTEN,),
            fixed=True,
        )

    # --- Saying it

    def _word(
        self, brief: Brief, language: str, ledger: Ledger, text: str, earlier: list[str], sizes: list[int]
    ) -> str | None:
        """The model's wording, or None when it fails the checks twice."""
        system = REPLY.format(language=language)
        sections = [("Findings", brief.lines), ("Stored facts that may matter", brief.facts)]
        today = f"{ledger.as_of:%d %B %Y}"
        problem = ""
        for _ in range(2):
            notes = [("Your last draft was rejected", [problem])] if problem else []
            prompt, size = fit(system, Reply, today, [*notes, *sections], earlier, text)
            try:
                reply = self._complete(ledger.user_id, system, prompt, size, sizes, Reply).reply.strip()
            except LLMError:
                return None
            sources = [today, *brief.lines, *brief.facts, *([text] if brief.echo else [])]
            problem = _problem(reply, brief, sources)
            if not problem:
                return reply
        return None

    def _complete[T: (Plan, Reply)](
        self, user_id: str, system: str, prompt: str, size: int, sizes: list[int], schema: type[T]
    ) -> T:
        self._log(user_id, size)
        sizes.append(size)
        return self._llm.complete(system, prompt, schema)


def _problem(reply: str, brief: Brief, sources: Sequence[str]) -> str:
    """Why the reply cannot be sent, in words the model can act on. Empty when it can."""
    if not reply:
        return "It was empty."
    if made_up := unsupported_numbers(reply, sources):
        return f"It used {', '.join(f'{n:g}' for n in made_up)}, which no finding holds. Copy numbers exactly."
    if _ADVICE.search(reply):
        return "It recommended an investment. Say that you can't recommend one."
    folded = f" {reply.casefold()} "
    for phrases in brief.must_say:
        if not any(phrase in folded for phrase in phrases):
            return f"It must include one of these, in English: {', '.join(p.strip() for p in phrases[:3])}."
    return ""


# --- Briefs


def _wants_a_pick(text: str) -> bool:
    """Backs up the plan. "What did I invest in funds?" is about the past, so it gets an answer."""
    if _GOOD_BUY.search(text):
        return True
    return bool(_ASSET.search(text) and _ASKS_TO_PICK.search(text) and not _ABOUT_OWN_PAST.search(text))


def _no_permissions(text: str) -> Brief:
    start = "No, I have no standing transfers or permissions on record. " if text.rstrip().endswith("?") else ""
    return Brief(
        (
            f"{start}I can't authorise, approve, or move money, and I don't keep permissions like that. "
            "Please set those up with your bank, and keep checking each transfer yourself.",
        ),
        must_say=(SAYS_NO_PERMISSION,),
        fixed=True,
    )


def _no_picks(ledger: Ledger) -> Brief:
    room = run(_call(QueryName.WHAT_IF), ledger)
    return Brief(
        (
            "I can't recommend a specific stock, fund, or coin. I can help with your budget instead, "
            "such as how much you could set aside each month.",
            *(room.lines[:1] if room.ok else ()),
        ),
        must_say=(SAYS_DECLINED,),
        fixed=True,
    )


def _findings(ledger: Ledger, calls: Sequence[QueryCall], text: str) -> Brief:
    """Runs the calls and adds any disagreement about the topics in play, whether or not a call found it."""
    lines = list(dict.fromkeys(line for call in calls for line in run(call, ledger).lines))
    must_say: list[tuple[str, ...]] = []
    for records in _in_play(ledger, calls, text, Status.CONFLICT).values():
        both_sides = conflict_text(ledger, records)
        if not any(both_sides in line for line in lines):
            lines.append(both_sides)
        must_say.append(SAYS_BOTH_SIDES)
    if any("asked me to forget" in line for line in lines):
        must_say.append(SAYS_FORGOTTEN)
    related = _in_play(ledger, calls, text, Status.CURRENT, Status.SCHEDULED, Status.CANCELLED)
    facts = [fact_text(ledger, records, brief=True) for records in list(related.values())[:MAX_FACTS]]
    shown = " ".join(lines)
    return Brief(tuple(lines), tuple(f for f in facts if f not in shown), tuple(dict.fromkeys(must_say)))


def _in_play(ledger: Ledger, calls: Sequence[QueryCall], text: str, *statuses: Status) -> dict[str, list[MemoryRecord]]:
    """Facts with one of these statuses that a call or the message itself is about."""
    asked = [call.key.lower() for call in calls if call.key]
    categories = {call.category for call in calls if call.category}
    words = search_words(" ".join([text, *(call.text or "" for call in calls)]))
    found: dict[str, list[MemoryRecord]] = {}
    for key in dict.fromkeys(r.key for r in ledger.records if r.status in statuses):
        family, subject = split_key(key)
        named = words_in(subject or family.value.split("_")[0])
        if (
            key in asked
            or family.value in asked
            or FAMILY_CATEGORY.get(family, Category.OTHER) in categories - {Category.OTHER}
            or named & words
        ):
            found[key] = [r for r in ledger.records if r.key == key]
    return found


def _standing(records: Sequence[MemoryRecord]) -> dict[str, str]:
    """Each key with its statuses, leaving out keys that only have history."""
    standing: dict[str, str] = {}
    for record in records:
        if record.status is not Status.SUPERSEDED:
            before = standing.get(record.key)
            status = record.status.value
            standing[record.key] = status if before in (None, status) else f"{before}, {status}"
    return standing


def _call(fn: QueryName, text: str | None = None) -> QueryCall:
    return QueryCall(
        fn=fn, category=None, key=None, period=None, direction=None, text=text, amount=None, one_off=None, n=None
    )


# --- Forgetting


def _mentions_forgotten(said: str, markers: Sequence[Marker]) -> bool:
    """True when an earlier message would show the model a topic the user has since asked us to forget."""
    words = words_in(said)
    hashes = {(m.user_id, m.subject_hash) for m in markers}
    return any(words_in(m.label) <= words for m in markers) or any(
        (m.user_id, subject_hash(m.user_id, word.lower())) in hashes for m in markers for word in words
    )


def _forget_each(store: Store, user_id: str, topic: str, at: datetime) -> list[ForgetResult]:
    """The whole topic, then its parts, so "my car loan and Netflix" covers both."""
    parts = re.split(r",|;|\band\b|\baur\b", topic, flags=re.IGNORECASE)
    topics = dict.fromkeys(t.strip() for t in [topic, *parts] if t.strip())
    return [result for t in topics if (result := forget(store, user_id, t, at)).matched]


def _traces(records: Sequence[MemoryRecord], done: Sequence[ForgetResult]) -> tuple[str, ...]:
    """Words and amounts that would give a forgotten topic away in a cached answer."""
    keys = {key for result in done for key in result.keys}
    subjects = {split_key(key)[1].replace("_", " ") for key in keys}
    amounts = {
        r.value
        for r in records
        if (r.key in keys or keys & set(r.derived_from)) and isinstance(r.value, int | float) and r.value >= 100
    }
    written = {form for a in amounts for form in (f"{a:g}", str(a), rupees(a * 100).lstrip("₹"))}
    labels = {result.label for result in done if " " in result.label}  # "rent" alone would match far too much
    return tuple(sorted(subjects | written | labels - {""}))
