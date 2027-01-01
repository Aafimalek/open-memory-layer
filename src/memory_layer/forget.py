"""Forgetting changes the inputs and rebuilds. It never edits a memory record.

`forget` deletes the user's claims about a topic and leaves a marker. `project` then ignores
bank evidence the marker covers, so the facts and anything derived from them cannot come back.

Matching compares two sets of words: those in the request, and those we can connect to a group of facts.
"""

import re
from dataclasses import dataclass
from datetime import datetime

from memory_layer.ledger import Store
from memory_layer.markers import covers
from memory_layer.models import Evidence, Family, Marker, MemoryRecord, Transaction
from memory_layer.naming import (
    BRANDED,
    COMPANY,
    MONTHS,
    PHRASE_STOPWORDS,
    RAILS,
    phrase,
    split_key,
    subject_hash,
    word_set,
)
from memory_layer.project import project
from memory_layer.recurring import observe

LOAN = (Family.EMI, Family.EMI_REMAINING, Family.LOAN)
SALARY = (Family.SALARY_AMOUNT, Family.SALARY_DAY)
HOME_LOAN_PAYER = (Family.HOME_LOAN_PAYER,)
_TOGETHER = {family: group for group in (LOAN, SALARY) for family in group}

_NOUN = {
    Family.EMPLOYER: "job",
    Family.SALARY_AMOUNT: "salary",
    Family.RENT_AMOUNT: "rent",
    Family.LOCATION_CITY: "city",
    Family.HOME_LOAN_PAYER: "home loan",
    Family.EMI: "loan",
    Family.CREDIT_CARD: "card",
    Family.OTHER: "note",
}
"""What we call a family in a reply, where its own name will not do."""
_NOUN_WORDS = word_set("loan rent salary income job city sip subscription card goal plan")
"""Words that say what sort of fact it is. Only a key may add them, never a label or a bank narration."""
_KINDS = word_set("personal home car education gold gym")
_SYNONYMS = {
    "loan": "loans emi emis",
    "personal": "pl",
    "home": "hl house housing",
    "car": "al auto vehicle",
    "rent": "rental",
    "salary": "sal salaries payroll wages",
    "job": "employer company work",
    "city": "location address",
    "sip": "sips mf mutual fund funds investment investments",
    "subscription": "subscriptions membership",
    "card": "cards",
    "goal": "goals saving savings target",
    "plan": "plans",
    "preference": "preferences",
}
_SAME_WORD = {other: word for word, others in _SYNONYMS.items() for other in others.split()}
_FILLER = word_set("""
forget delete remove erase clear drop stop store stored keep remember memory please it its that these those
all any everything anything something whole entire details detail info information data stuff thing things
topic history record records number amount amounts value money remaining left how many much is are was be i
me you your have had own current old monthly month every day date finance financial bank app account other
mera meri mere ka ki ke ko sab kuch wala wali baare mein bhool jao hata do
""") | {w.lower() for w in RAILS | COMPANY | MONTHS | PHRASE_STOPWORDS}


@dataclass(frozen=True)
class ForgetResult:
    matched: bool
    label: str
    """The user's general words for what was forgotten. No payee name and no amount."""
    keys: tuple[str, ...]


@dataclass
class FactGroup:
    """Facts that are forgotten together, such as one loan's EMI and how many are left. Becomes one marker."""

    families: tuple[Family, ...]
    subject: str
    """Empty for facts a user has one of, such as rent."""
    words: set[str]
    """Every word we can connect to it, from its key, its label, and its bank narrations."""


def refresh(store: Store, user_id: str, as_of: datetime) -> list[MemoryRecord]:
    """Rebuilds one user's memory from rows, claims, and markers, and stores it."""
    evidence = observe(store.transactions(user_id, as_of.date()), as_of.date()) + store.claims(user_id)
    records = project(evidence, store.markers(user_id), as_of)
    store.replace_records(user_id, records)
    return records


def forget_all_in(store: Store, user_id: str, request: str, at: datetime) -> list[ForgetResult]:
    """Forgets the whole request as one topic, then each part, so "my car loan and Netflix" covers both.

    A part that only says "EMI amount" comes last. By then the loan it belongs to is known.
    """
    parts = [request, *re.split(r",|;|\band\b|\baur\b|\bincluding\b", request, flags=re.IGNORECASE)]
    topics = dict.fromkeys(part.strip() for part in parts if part.strip())
    results = [forget(store, user_id, topic, at) for topic in sorted(topics, key=_names_no_loan)]
    return [result for result in results if result.matched]


def _names_no_loan(topic: str) -> bool:
    """True for "the EMI amount". False for "car loan EMI", and for "all my loans", which means every one."""
    return _words(topic) == {"loan"} and not re.search(r"\b(?:all|every|loans)\b", topic, re.IGNORECASE)


def forget(store: Store, user_id: str, topic: str, at: datetime) -> ForgetResult:
    """Removes every version of a topic for one user and keeps it from being rebuilt.

    A topic that matches nothing changes nothing. Asking again for a forgotten topic still
    counts as matched.
    """
    nothing = ForgetResult(False, "", ())
    words = _words(topic)
    if not words:
        return nothing
    loans = [m for m in store.markers(user_id) if m.families == LOAN]
    if loans and _names_no_loan(topic):  # "the EMI amount" of the loan just forgotten, not of another one
        return ForgetResult(True, _labels(loans), ())
    rows = store.transactions(user_id, at.date())
    evidence = observe(rows, at.date()) + store.claims(user_id)
    groups = _groups(evidence, rows)

    found = [g for g in groups if words <= g.words]  # we know every word: "Kestrel personal loan"
    if not found:
        earlier = [m for m in store.markers(user_id) if _names_marker(topic, m)]
        if earlier:  # asked before: a looser reading now would delete something else
            return ForgetResult(True, _labels(earlier), ())
        found = [g for g in groups if _is_named(g, words)]
    if not found and words - _KINDS == {"loan"}:  # "my car loan", and there is a loan whose kind we do not know
        found = [g for g in groups if g.families == LOAN and not g.words & _KINDS]
    if not found:
        return nothing

    markers = [
        Marker(
            user_id=user_id,
            families=group.families,
            subject_hash=subject_hash(user_id, group.subject) if group.subject else None,
            label=_label(group),
            requested_at=at,
        )
        for group in found + _related(found, groups)
    ]
    keys = sorted({e.key for e in evidence if any(covers(m, e.key) for m in markers)})
    for marker in markers:
        store.add_marker(marker)
    store.delete_claims(user_id, keys)
    refresh(store, user_id, at)
    return ForgetResult(True, _labels(markers), tuple(keys))


def _groups(evidence: list[Evidence], rows: list[Transaction]) -> list[FactGroup]:
    """Only bank rows of the fact itself add words, so "gym" finds a gym whose key is its brand."""
    narrations = {row.txn_id: row.description for row in rows}
    groups: dict[tuple[tuple[Family, ...], str], FactGroup] = {}
    for item in evidence:
        family, subject = split_key(item.key)
        families = _TOGETHER.get(family, (family,))
        group = groups.setdefault((families, subject), FactGroup(families, subject, set()))

        texts = [item.label, *(narrations.get(ref, "") for ref in item.source)]
        if isinstance(item.value, str):
            texts.append(item.value)
        heard = _words(" ".join(texts)) - _NOUN_WORDS
        kinds = _words(item.label) & _KINDS
        if kinds:  # the lender "Home Credit" does not make a personal loan a home loan
            heard -= _KINDS - kinds
        group.words |= _words(item.key) | heard
        if families == SALARY:
            group.words.add("income")
    return list(groups.values())


def _is_named(group: FactGroup, words: set[str]) -> bool:
    """True when the request holds a full name and words we do not know: "Wavebox family pack" is Wavebox.

    A lender we have never seen ("Falcon loan") names nothing, so it never falls back to another loan.
    """
    if group.families == LOAN and "loan" in words and group.words & words & _KINDS:
        return True
    if group.subject:
        name = _words(group.subject)
        return bool(name) and name <= words
    return group.families != HOME_LOAN_PAYER and bool(group.words & words & _NOUN_WORDS)


def _related(found: list[FactGroup], groups: list[FactGroup]) -> list[FactGroup]:
    """Goals, plans, and notes that mention a forgotten payee, and who pays a forgotten home loan."""
    payees: set[str] = set()
    for group in found:
        if _is_branded(group):
            payees |= _words(group.subject) - _KINDS
    related = []
    for group in groups:
        is_free_text = group.subject and not _is_branded(group)
        if is_free_text and group not in found and group.words & payees:
            related.append(group)
    has_home_loan = any(g.families == LOAN and "home" in g.words for g in found)
    if has_home_loan and not any(g.families == HOME_LOAN_PAYER for g in found):
        related.append(FactGroup(HOME_LOAN_PAYER, "", set()))
    return related


def _names_marker(topic: str, marker: Marker) -> bool:
    """True when the topic names something forgotten earlier. Only its hash and its label are left to compare."""
    parts = phrase(topic).split("_")
    for start in range(len(parts)):
        for end in range(start + 1, len(parts) + 1):
            if subject_hash(marker.user_id, "_".join(parts[start:end])) == marker.subject_hash:
                return True
    return _words(topic) <= _words(marker.label)


def _is_branded(group: FactGroup) -> bool:
    return group.families[0] in BRANDED


def _label(group: FactGroup) -> str:
    family = group.families[0]
    kinds = sorted(group.words & _KINDS) if _is_branded(group) else []
    return " ".join([*kinds, _NOUN.get(family, family.value.replace("_", " "))])


def _labels(markers: list[Marker]) -> str:
    return " and ".join(dict.fromkeys(m.label for m in markers))


def _words(text: str) -> set[str]:
    """The words that carry meaning, with synonyms folded: "my housing EMI details" gives home, loan."""
    return {_SAME_WORD.get(word, word) for word in phrase(text).split("_") if word} - _FILLER
