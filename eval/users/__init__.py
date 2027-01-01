"""Six users. Each draws its parameters once and derives rows, facts, chats, and probes from them."""

from collections.abc import Callable

from eval.case import Case, Deck
from eval.users.card_holder import card_holder
from eval.users.disputer import disputer
from eval.users.forgetter import forgetter
from eval.users.home_owner import home_owner
from eval.users.job_changer import job_changer
from eval.users.renter import renter

SCENARIOS: tuple[Callable[[Case, Deck], None], ...] = (
    renter,
    forgetter,
    home_owner,
    card_holder,
    job_changer,
    disputer,
)
