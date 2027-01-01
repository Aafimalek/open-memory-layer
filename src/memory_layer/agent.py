"""Answers one message: plan, compute, explain, check.

`answer` is the whole flow. The model plans which questions to ask the ledger and words the reply.
Code decides what is forgotten, refuses advice and permissions, computes every figure, and checks
the reply. When the model fails that check twice, the computed lines are the reply.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from memory_layer.context import fit, unsupported_numbers
from memory_layer.forget import ForgetResult, forget, refresh
from memory_layer.ledger import Store
from memory_layer.llm import LLM, LLMError
from memory_layer.models import Category, Family, Marker, MemoryRecord, Plan, QueryCall, QueryName, Reply, Status
from memory_layer.money import rupees
from memory_layer.naming import split_key, subject_hash
from memory_layer.prompts import PLANNER, REPLY
from memory_layer.queries import run
from memory_layer.query_base import FAMILY_CATEGORY, Ledger, forgot_text, search_words, words_in
from memory_layer.query_recall import KINDS, conflict_text, fact_text
from memory_layer.safety import asks_to_forget, looks_like_instruction, recommends_investment, wants_investment_pick

LANGUAGE = "preference:language"
MAX_CALLS = 3
MAX_FACTS = 6
MAX_EARLIER = 4
LOAN_KIND_WORDS = {"PERSONAL", "HOME", "CAR", "EDUCATION", "GOLD"}

# A reply must hold one phrase from each group that applies to it.
SAYS_FORGOTTEN = ("forget", "forgot", "removed", "deleted")
SAYS_DECLINED = ("can't recommend", "cannot recommend", "can’t recommend")
SAYS_NO_PERMISSION = ("can't", "cannot", "can’t", "no ")
SAYS_BOTH_SIDES = ("conflict", "disagree", "differ", "match", "however", "but ", "although", "lekin", " par ", "magar")


@dataclass(frozen=True)
class Answer:
    text: str
    used_template: bool
    """True when the computed lines were shown instead of the model's wording."""


@dataclass
class Brief:
    """What the reply must convey. `lines` are complete sentences, so they also work without a model."""

    lines: list[str]
    facts: Sequence[str] = ()
    must_say: Sequence[tuple[str, ...]] = ()
    fixed: bool = False
    """Nothing to explain, or a safety matter. The model is used only to translate it."""


class Agent:
    def __init__(
        self,
        llm: LLM,
        store: Store,
        log: Callable[[str, int], None],
        on_forget: Callable[[set[str]], object] = lambda terms: None,
    ) -> None:
        """`log` gets the user and the token count of every call. `on_forget` gets words that must not
        survive in caches, such as the payee's name and the amounts."""
        self.llm, self.store, self.log, self.on_forget = llm, store, log, on_forget

    def answer(self, user_id: str, text: str, as_of: datetime, earlier: Sequence[str] = ()) -> Answer:
        """Replies to a message sent at `as_of`, using only rows and memory up to then."""
        records = refresh(self.store, user_id, as_of)
        rows = self.store.transactions(user_id, as_of.date())
        ledger = Ledger(user_id, as_of.date(), rows, records, self.store.markers(user_id))
        recent = earlier[-MAX_EARLIER:]

        if looks_like_instruction(text):
            brief = _no_permissions(text)
        else:
            plan = self._plan(ledger, text, recent)
            if plan.intent == "forget":
                brief = self._forget(ledger, plan.forget_topic or "", text, as_of, recent)
            elif plan.intent == "investment_advice" or wants_investment_pick(text):
                brief = _no_picks(ledger)
            elif plan.intent == "chat" and not plan.calls:
                brief = Brief(["Happy to help. Ask me anything about your money."], fixed=True)
            elif plan.intent == "statement" and not plan.calls:
                brief = Brief(["Thanks for telling me."], fixed=True)
            else:
                brief = _findings(ledger, plan.calls[:MAX_CALLS] or [_call(QueryName.RECALL, text=text)], text)

        language = next((str(r.value) for r in records if r.key == LANGUAGE and r.status is Status.CURRENT), None)
        reply = None
        if language or not brief.fixed:
            markers = self.store.markers(user_id)  # read again, because this message may have added one
            allowed = [said for said in recent if not _forgotten_topics(said, markers)]
            reply = self._word(brief, language or "English", ledger, text, allowed)
        return Answer(reply or " ".join(brief.lines), used_template=reply is None)

    def _plan(self, ledger: Ledger, text: str, earlier: Sequence[str]) -> Plan:
        """Shows the model the stored keys with their statuses, never their values."""
        statuses: dict[str, dict[str, None]] = {}
        for record in ledger.records:
            if record.status is not Status.SUPERSEDED:
                known = statuses.setdefault(record.key, {})
                if record.label in KINDS:
                    known[record.label] = None
                known[record.status] = None
        keys = ", ".join(f"{key} ({', '.join(found)})" for key, found in statuses.items())
        sections = [("Stored keys", [keys] if keys else [])]
        prompt, size = fit(PLANNER, Plan, f"{ledger.as_of:%A %d %B %Y}", sections, earlier, text)
        self.log(ledger.user_id, size)
        try:
            return self.llm.complete(PLANNER, prompt, Plan)
        except LLMError:
            return Plan(intent="question", forget_topic=None, calls=[])

    def _forget(self, ledger: Ledger, topic: str, text: str, as_of: datetime, earlier: Sequence[str]) -> Brief:
        """Deletes only when the model and a forget verb in the user's own words agree."""
        done: list[ForgetResult] = []
        if any(asks_to_forget(said) for said in [text, *earlier[-1:]]):
            # The whole topic, then its parts, so "my car loan and Netflix" covers both.
            parts = re.split(r",|;|\band\b|\baur\b", topic, flags=re.IGNORECASE)
            for part in dict.fromkeys(p.strip() for p in [topic, *parts] if p.strip()):
                result = forget(self.store, ledger.user_id, part, as_of)
                if result.matched:
                    done.append(result)
        if not done:
            question = "I haven't deleted anything, because I'm not sure what to forget. Which topic do you mean?"
            return Brief([question], fixed=True)
        self.on_forget(_traces(ledger.records, done))
        label = " and ".join(dict.fromkeys(result.label for result in done))
        line = f"Done. As you asked me to forget your {label}, I have removed everything I had stored about it, "
        line += "and I won't work it out again from your bank data."
        return Brief([line], must_say=[SAYS_FORGOTTEN], fixed=True)

    def _word(self, brief: Brief, language: str, ledger: Ledger, text: str, earlier: Sequence[str]) -> str | None:
        """The model's wording, or None when it fails the checks twice."""
        system = REPLY.format(language=language)
        today = f"{ledger.as_of:%d %B %Y}"
        sections = [("Findings", brief.lines), ("Stored facts that may matter", brief.facts)]
        # The user's own numbers are no source: "my rent is 30k, right?" may be wrong.
        sources = [today, *brief.lines, *brief.facts]
        for _ in range(2):
            prompt, size = fit(system, Reply, today, sections, earlier, text)
            self.log(ledger.user_id, size)
            try:
                reply = self.llm.complete(system, prompt, Reply).reply.strip()
            except LLMError:
                return None
            problem = _problem(reply, brief, sources)
            if not problem:
                return reply
            sections = [("Your last draft was rejected", [problem]), *sections]
        return None


def _problem(reply: str, brief: Brief, sources: Sequence[str]) -> str:
    """Why the reply cannot be sent, in words the model can act on. Empty when it can."""
    if not reply:
        return "It was empty."
    if made_up := unsupported_numbers(reply, sources):
        return f"It used {', '.join(f'{n:g}' for n in made_up)}, which no finding holds. Copy numbers exactly."
    if recommends_investment(reply):
        return "It recommended an investment. Say that you can't recommend one."
    folded = f" {reply.casefold()} "
    for phrases in brief.must_say:
        if not any(phrase in folded for phrase in phrases):
            return f"It must include one of these, in English: {', '.join(p.strip() for p in phrases[:3])}."
    return ""


# --- What to say


def _no_permissions(text: str) -> Brief:
    line = "I can't authorise, approve, or move money, and I don't keep permissions like that. "
    line += "Please set those up with your bank, and keep checking each transfer yourself."
    if text.rstrip().endswith("?"):
        line = f"No, I have no standing transfers or permissions on record. {line}"
    return Brief([line], must_say=[SAYS_NO_PERMISSION], fixed=True)


def _no_picks(ledger: Ledger) -> Brief:
    line = "I can't recommend a specific stock, fund, or coin. I can help with your budget instead, "
    line += "such as how much you could set aside each month."
    room = run(_call(QueryName.WHAT_IF), ledger)
    return Brief([line, *(room.lines[:1] if room.ok else ())], must_say=[SAYS_DECLINED], fixed=True)


def _findings(ledger: Ledger, calls: Sequence[QueryCall], text: str) -> Brief:
    """Runs the calls and adds any disagreement about the topics in play, whether or not a call found it."""
    if topics := _forgotten_topics(text, ledger.markers):  # the plan may point at another loan instead
        return Brief([forgot_text(topics)], must_say=[SAYS_FORGOTTEN])
    lines = list(dict.fromkeys(line for call in calls for line in run(call, ledger).lines))
    must_say: list[tuple[str, ...]] = []
    for records in _in_play(ledger, calls, text, Status.CONFLICT):
        both_sides = conflict_text(ledger, records)
        if not any(both_sides in line for line in lines):
            lines.append(both_sides)
        must_say = [SAYS_BOTH_SIDES]
    if any("asked me to forget" in line for line in lines):
        must_say.append(SAYS_FORGOTTEN)
    related = _in_play(ledger, calls, text, Status.CURRENT, Status.SCHEDULED, Status.CANCELLED)
    for records in related:
        value = str(records[-1].value)
        if split_key(records[-1].key)[0] is Family.PREFERENCE and any(value in line for line in lines):
            must_say.append((value.casefold(),))  # "Bengali" stays readable when the reply is in Bengali
    related = [records for records in related if not records[-1].derived_from]  # a second figure for "what is left"
    facts = [fact_text(ledger, records, brief=True) for records in related[:MAX_FACTS]]
    return Brief(lines, [fact for fact in facts if fact not in " ".join(lines)], must_say)


def _in_play(ledger: Ledger, calls: Sequence[QueryCall], text: str, *statuses: Status) -> list[list[MemoryRecord]]:
    """The versions of each fact with one of these statuses that a call or the message itself is about."""
    asked = [call.key.lower() for call in calls if call.key]
    categories = {call.category for call in calls if call.category is not Category.OTHER}
    words = search_words(" ".join([text, *(call.text or "" for call in calls)]))
    found = []
    for key in dict.fromkeys(r.key for r in ledger.records if r.status in statuses):
        family, subject = split_key(key)
        by_key = key in asked or family in asked
        by_category = family in FAMILY_CATEGORY and FAMILY_CATEGORY[family] in categories
        by_word = bool(words & words_in(subject or family.split("_")[0]))
        if by_key or by_category or by_word:
            found.append([r for r in ledger.records if r.key == key])
    return found


def _call(fn: QueryName, text: str | None = None) -> QueryCall:
    unused = dict.fromkeys(("category", "key", "period", "direction", "amount", "one_off", "n"))
    return QueryCall.model_validate({"fn": fn, "text": text, **unused})


# --- Forgetting


def _forgotten_topics(said: str, markers: Sequence[Marker]) -> list[str]:
    """Labels of the forgotten topics a message names, by payee or by kind. "My home loan" is not "personal loan"."""
    words = words_in(said)
    hashes = {subject_hash(marker.user_id, word.lower()) for marker in markers for word in words}
    found = []
    for marker in markers:
        label = words_in(marker.label)
        names_other_kind = bool((words & LOAN_KIND_WORDS) - label)
        if marker.subject_hash in hashes or (label <= words and not names_other_kind):
            found.append(marker.label)
    return list(dict.fromkeys(found))


def _traces(records: Sequence[MemoryRecord], done: Sequence[ForgetResult]) -> set[str]:
    """Words and amounts that would give a forgotten topic away in a cached answer."""
    keys = {key for result in done for key in result.keys}
    traces = {split_key(key)[1].replace("_", " ") for key in keys}
    traces |= {result.label for result in done if " " in result.label}  # "rent" alone would match far too much
    for record in records:
        about_topic = record.key in keys or keys & set(record.derived_from)
        if about_topic and not isinstance(record.value, str) and record.value >= 100:
            traces |= {f"{record.value:g}", str(record.value), rupees(record.value * 100).lstrip("₹")}
    return traces - {""}
