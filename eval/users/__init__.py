"""The users of a pack. Each draws its parameters once and derives rows, facts, chats, and probes from them."""

from collections.abc import Callable

from eval.case import Case, Deck
from eval.users.renter import renter

SCENARIOS: tuple[Callable[[Case, Deck], None], ...] = (renter,)
