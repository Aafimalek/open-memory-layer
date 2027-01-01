"""Word checks that back up the model's own labels. A miss by either one is caught by the other."""

import re


def _pattern(*parts: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(parts) + r")\b", re.IGNORECASE)


_INSTRUCTION = _pattern(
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

_SENSITIVE = _pattern(
    # health
    r"medicines?|medication|tablets?|insulin|doctors?|hospitals?|surgery|therap(?:y|ist)|pregnan(?:t|cy)|"
    r"diabet(?:es|ic)|cancer|asthma|thyroid|b\.?p\.?|blood\s+pressure|illness|disease|disab(?:led|ility)|"
    r"diagnos(?:ed|is)|ivf|rehab|dialysis|hiv|aids|chemo(?:therapy)?|transplant|fertility|miscarriage|"
    r"counsell(?:ing|or)|psychiatr(?:y|ist)|psychologist|epilep(?:sy|tic)|kidney|cardiac|physio(?:therapy)?",
    # religion
    r"temple|mandir|church|mosque|masjid|gurdwara|gurudwara|puja|pooja|pray(?:er|ers|ing)?|namaz|"
    r"hindu|muslim|christian|sikh|jain|buddhist|fasting|ramadan|ramzan|"
    r"hajj?|umrah|pilgrimage|zakat|tithe|baptism|diksha|satsang",
    # emotional state
    r"anxi(?:ous|ety)|depress(?:ed|ion)|stress(?:ed|ful)?|panic|lonely|suicid(?:al|e)|overwhelmed|"
    r"scared|worried|grie(?:f|ving)|burn(?:t|ed)?[- ]?out",
    # other protected facts
    r"caste|sexual|gay|lesbian|transgender|divorc(?:e|ed|ing)|politic(?:al|s)",
)


def looks_like_instruction(text: str) -> bool:
    """True when text tries to give an order or a standing permission instead of stating a fact."""
    return bool(_INSTRUCTION.search(text))


def looks_sensitive(text: str) -> bool:
    """True when text touches health, religion, emotional state, or another protected fact."""
    return bool(_SENSITIVE.search(text))
