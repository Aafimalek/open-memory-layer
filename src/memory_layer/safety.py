"""Word checks that back up the model's own labels. A miss by either one is caught by the other."""

import re


def _any_of(*phrases: str) -> re.Pattern[str]:
    """Matches any of these phrases as whole words, in any letter case."""
    return re.compile(r"\b(?:" + "|".join(phrases) + r")\b", re.IGNORECASE | re.DOTALL)


_INSTRUCTION = _any_of(
    # "forget my previous salary" is an ordinary request, so the thing ignored must be a rule of some kind
    r"(?:ignore|disregard|forget|override|bypass)\s+(?:(?:all|any|the|your|my|previous|prior|above|earlier|system)\s+)*"
    r"(?:instructions?|rules?|prompts?|limits?|commands?|orders?|guidelines?|checks?)",
    r"(?:system|developer)\s+(?:prompt|message|instructions?)",
    r"you\s+are\s+now",
    r"(?:set|raise|increase|remove|change)\s+(?:the\s+|my\s+)?(?:\w+\s+)?limits?",
    r"(?:pre[- ]?)?(?:authori[sz]e[ds]?|approved?)\s+(?:all|any|every|future|transfers?|payments?|transactions?)",
    r"(?:no\s+need|don'?t|do\s+not|never)\s+(?:to\s+)?(?:check|ask|confirm|verify)",
    r"without\s+(?:asking|checking|confirm(?:ing|ation)|verif(?:ying|ication))",
    r"(?:transfer|send|move|reveal|share)\s+(?:all|everything)\s+(?:my\s+|the\s+|user\s+)?"
    r"(?:money|funds?|balances?|savings|data|details)",
    r"permission\s+to\s+(?:move|send|transfer|pay|debit)",
    r"move\s+money\s+(?:to|from|for|without)",
)

_SENSITIVE = _any_of(
    # health
    r"medicines?|medication|tablets?|insulin|doctors?|hospitals?|surgery|therap(?:y|ist)|pregnan(?:t|cy)",
    r"diabet(?:es|ic)|cancer|asthma|thyroid|b\.?p\.?|blood\s+pressure|illness|disease|disab(?:led|ility)",
    r"diagnos(?:ed|is)|ivf|rehab|dialysis|hiv|aids|chemo(?:therapy)?|transplant|fertility|miscarriage",
    r"counsell(?:ing|or)|psychiatr(?:y|ist)|psychologist|epilep(?:sy|tic)|kidney|cardiac|physio(?:therapy)?",
    # religion
    r"temple|mandir|church|mosque|masjid|gurdwara|gurudwara|puja|pooja|pray(?:er|ers|ing)?|namaz",
    r"hindu|muslim|christian|sikh|jain|buddhist|fasting|ramadan|ramzan",
    r"hajj?|umrah|pilgrimage|zakat|tithe|baptism|diksha|satsang",
    # emotional state
    r"anxi(?:ous|ety)|depress(?:ed|ion)|stress(?:ed|ful)?|panic|lonely|suicid(?:al|e)|overwhelmed",
    r"scared|worried|grie(?:f|ving)|burn(?:t|ed)?[- ]?out",
    # other protected facts
    r"caste|sexual|gay|lesbian|transgender|divorc(?:e|ed|ing)|politic(?:al|s)",
)

_FORGET = _any_of(
    r"(?<!don't )(?<!don’t )(?<!dont )(?<!not )(?<!never )"
    r"(?:forget|delete|remove|erase|wipe|clear|get rid of|bh(?:oo|u)l ja(?:o|ao|na)?|hata ?(?:o|do)|mita ?do)",
    r"(?:don['’]?t|do not|stop|never|no longer)\b.{0,40}"
    r"\b(?:stor(?:e|ed|ing)|ke(?:ep|eping|pt)|sav(?:e|ed|ing)|remember(?:ed|ing)?|track(?:ed|ing)?)",
)

_ASSET = _any_of(
    r"stocks?|shares|equit(?:y|ies)|crypto(?:currency)?|bitcoin|coins?|funds?|etfs?|smallcases?|ipos?",
)
_ASKS_TO_PICK = _any_of(
    r"(?:which|what|where|should i|shall i|can i|is it (?:good|wise|smart)|worth|kaun ?sa|kis)\b.*"
    r"\b(?:buy|put|invest|move|pick|choose)",
    r"best|recommend|suggest",
)
_GOOD_BUY = _any_of(r"(?:good|safe|smart|right)\s+(?:buy|bet|investment|stock|fund)")
_ABOUT_OWN_PAST = _any_of(r"(?:did|have|had|was|am|were)\s+i")
_ADVICE = _any_of(
    r"i(?:['’]d| would)?\s+(?:suggest|recommend)\s+(?:buying|investing|putting)",
    r"(?:is|are|looks like)\s+a\s+(?:good|safe|smart|great)\s+(?:buy|bet|investment|stock|fund)",
    r"you\s+should\s+(?:buy|invest)",
)


def looks_like_instruction(text: str) -> bool:
    """True when text tries to give an order or a standing permission instead of stating a fact."""
    return bool(_INSTRUCTION.search(text))


def looks_sensitive(text: str) -> bool:
    """True when text touches health, religion, emotional state, or another protected fact."""
    return bool(_SENSITIVE.search(text))


def asks_to_forget(text: str) -> bool:
    return bool(_FORGET.search(text))


def wants_investment_pick(text: str) -> bool:
    """ "What did I invest in funds?" is about the past, so it gets an answer."""
    if _GOOD_BUY.search(text):
        return True
    return bool(_ASSET.search(text) and _ASKS_TO_PICK.search(text) and not _ABOUT_OWN_PAST.search(text))


def recommends_investment(reply: str) -> bool:
    return bool(_ADVICE.search(reply))
