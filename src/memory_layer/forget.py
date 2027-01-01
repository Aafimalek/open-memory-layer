"""Forgetting changes the inputs and rebuilds. It never edits a memory record.

`forget` deletes the user's claims about a topic and leaves a marker. `project` then ignores
bank evidence the marker covers, so the facts and anything derived from them cannot come back.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from memory_layer.ledger import Store
from memory_layer.markers import is_forgotten
from memory_layer.models import SINGLETONS, Evidence, Family, Marker, MemoryRecord, Transaction
from memory_layer.naming import BRANDED, COMPANY, MONTHS, PHRASE_STOPWORDS, RAILS, phrase, split_key, subject_hash
from memory_layer.project import project
from memory_layer.recurring import observe

Observe = Callable[[list[Transaction], date], list[Evidence]]

LOAN = (Family.EMI, Family.EMI_REMAINING, Family.LOAN)
SALARY = (Family.SALARY_AMOUNT, Family.SALARY_DAY)

_NOUN = {
    Family.EMPLOYER: "job",
    Family.SALARY_AMOUNT: "salary",
    Family.RENT_AMOUNT: "rent",
    Family.LOCATION_CITY: "city",
    Family.HOME_LOAN_PAYER: "home loan",
    Family.EMI: "loan",
    Family.SIP: "sip",
    Family.SUBSCRIPTION: "subscription",
    Family.CREDIT_CARD: "card",
    Family.GOAL: "goal",
    Family.PLAN: "plan",
    Family.EXPECTED_INCOME: "expected income",
    Family.PREFERENCE: "preference",
    Family.OTHER: "note",
}
_KINDS = frozenset({"personal", "home", "car", "education", "gold", "gym"})
_SAME_WORD = {
    other: word
    for word, others in {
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
    }.items()
    for other in others.split()
}
_NOUN_WORDS = frozenset(
    {"loan", "rent", "salary", "income", "job", "city", "sip", "subscription", "card", "goal", "plan"}
)
_FILLER_TEXT = """
forget delete remove erase clear drop stop store stored keep remember memory please it its that these those
all any everything anything something whole entire details detail info information data stuff thing things
topic history record records number amount amounts value money remaining left how many much is are was be i
me you your have had own current old monthly month every day date finance financial bank app account other
mera meri mere ka ki ke ko sab kuch wala wali baare mein bhool jao hata do
"""
_FILLER = frozenset(_FILLER_TEXT.split()) | {w.lower() for w in RAILS | COMPANY | MONTHS | PHRASE_STOPWORDS}


@dataclass(frozen=True)
class ForgetResult:
    matched: bool
    label: str
    """The user's general words for what was forgotten. No payee name and no amount."""
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Target:
    """What one marker covers: families that go together, for one subject or for the whole user."""

    families: tuple[Family, ...]
    subject: str | None


@dataclass
class Profile:
    """The words a user might use for a target."""

    known: set[str] = field(default_factory=set)
    """Every word we can connect to it, from its key, its label, and its bank narrations."""
    names: list[set[str]] = field(default_factory=list)
    """Word sets that are each enough to name it on their own."""


def refresh(store: Store, user_id: str, as_of: datetime, *, observe: Observe = observe) -> list[MemoryRecord]:
    """Rebuilds one user's memory from rows, claims, and markers, and stores it."""
    evidence = _evidence(store, user_id, as_of, observe)
    records = project(evidence, store.markers(user_id), as_of)
    store.replace_records(user_id, records)
    return records


def forget(store: Store, user_id: str, topic: str, at: datetime, *, observe: Observe = observe) -> ForgetResult:
    """Removes every version of a topic for one user and keeps it from being rebuilt.

    A topic that matches nothing changes nothing. Asking again for a forgotten topic still
    counts as matched.
    """
    words = _words(topic)
    evidence = _evidence(store, user_id, at, observe)
    profiles = _profiles(evidence, {t.txn_id: t.description for t in store.transactions(user_id, at.date())})
    known = [t for t, p in profiles.items() if words and words <= p.known]
    earlier = [m for m in store.markers(user_id) if words and _names_marker(topic, words, m)]
    if earlier and not known:  # asked before: a looser reading now would delete something else
        return ForgetResult(True, _join(m.label for m in earlier), ())
    targets = _pick(words, profiles) if words else []
    if not targets:
        return ForgetResult(False, "", ())

    markers = [
        Marker(
            user_id=user_id,
            families=target.families,
            subject_hash=None if target.subject is None else subject_hash(user_id, target.subject),
            label=_label(target, profiles.get(target)),
            requested_at=at,
        )
        for target in targets
    ]
    keys = sorted({e.key for e in evidence if is_forgotten(e.key, user_id, markers)})
    for marker in markers:
        store.add_marker(marker)
    store.delete_claims(user_id, keys)
    refresh(store, user_id, at, observe=observe)
    return ForgetResult(True, _join(m.label for m in markers), tuple(keys))


def _evidence(store: Store, user_id: str, as_of: datetime, observe: Observe) -> list[Evidence]:
    return observe(store.transactions(user_id, as_of.date()), as_of.date()) + store.claims(user_id)


def _pick(words: set[str], profiles: dict[Target, Profile]) -> list[Target]:
    """The first reading that matches anything, then what hangs off those targets.

    1. We know every word of the topic: "Kestrel personal loan" is that one loan.
    2. The topic contains a full name: "Wavebox family pack" is Wavebox. A lender we
       have never seen ("Falcon loan") matches nothing instead of falling back to another loan.
    3. The topic gives a kind of loan, and there is a loan whose kind we do not know.
    """
    found = (
        [t for t, p in profiles.items() if words <= p.known]
        or [t for t, p in profiles.items() if any(name <= words for name in p.names)]
        or [
            t for t, p in profiles.items() if t.families == LOAN and words - _KINDS == {"loan"} and not _KINDS & p.known
        ]
    )
    brands = {word for t in found if _is_branded(t) for word in _words(t.subject or "")} - _KINDS
    found += [t for t, p in profiles.items() if t not in found and _is_free_text(t) and brands & p.known]
    payer = Target((Family.HOME_LOAN_PAYER,), None)
    if payer not in found and any(t.families == LOAN and "home" in profiles[t].known for t in found):
        found.append(payer)
    return found


def _is_branded(target: Target) -> bool:
    return target.families[0] in BRANDED


def _is_free_text(target: Target) -> bool:
    """Goals, plans, and notes. Their subject may mention a lender or a service."""
    return target.subject is not None and not _is_branded(target)


def _profiles(evidence: list[Evidence], narrations: dict[str, str]) -> dict[Target, Profile]:
    """Only bank rows of the fact itself add words, so "gym" finds a gym whose key is its brand."""
    profiles: defaultdict[Target, Profile] = defaultdict(Profile)
    for item in evidence:
        family, subject = split_key(item.key)
        target = _target(family, subject)
        profile = profiles[target]
        value = item.value if isinstance(item.value, str) else ""
        heard = _words(" ".join([item.label, value, *(narrations.get(ref, "") for ref in item.source)])) - _NOUN_WORDS
        if kinds := _KINDS & _words(item.label):
            heard -= _KINDS - kinds  # the lender "Home Credit" does not make a personal loan a home loan
        profile.known |= _words(item.key) | heard
        if family in SALARY:
            profile.known.add("income")
        if subject:
            profile.names.append(_words(subject) or {subject})
        elif family is not Family.HOME_LOAN_PAYER:
            profile.names += [{word} for word in profile.known & _NOUN_WORDS]
        if target.families == LOAN:
            profile.names += [{kind, "loan"} for kind in profile.known & _KINDS]
    return dict(profiles)


def _target(family: Family, subject: str) -> Target:
    families = next((group for group in (LOAN, SALARY) if family in group), (family,))
    return Target(families, None if family in SINGLETONS else subject)


def _names_marker(topic: str, words: set[str], marker: Marker) -> bool:
    """True when the topic names something forgotten earlier, whose words are gone except for the label."""
    parts = phrase(topic).split("_")
    slugs = {"_".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, len(parts) + 1)}
    hashes = {subject_hash(marker.user_id, slug) for slug in slugs}
    return marker.subject_hash in hashes or words <= _words(marker.label)


def _label(target: Target, profile: Profile | None) -> str:
    noun = _NOUN[target.families[0]]
    kinds = _KINDS & profile.known if profile and _is_branded(target) else set()
    return " ".join([*sorted(kinds), noun])


def _join(labels: Iterable[str]) -> str:
    return " and ".join(dict.fromkeys(labels))


def _words(text: str) -> set[str]:
    """The words that carry meaning, with synonyms folded: "my housing EMI details" gives home, loan."""
    return {_SAME_WORD.get(word, word) for word in phrase(text).split("_") if word} - _FILLER
