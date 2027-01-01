"""Names and wordings the generator draws from. Almost nothing here appears in the sample pack.

Every name starts with its own distinctive word, because that word becomes the key subject.
In bank wordings, {X} is the payee in capitals, {INITIAL} a person as "M IYER", {MON} the month,
and {n} a bank reference.
"""

from memory_layer.models import Category

_EMPLOYER_NAMES = (
    "Kestrel Tamarind Quillon Bluepeak Saffronix Meridian Banyan Cobalt Larkspur Trishul Zephyr Ironwood "
    "Nakshatra Peregrine Copperleaf Vistara Oakridge Marigold Pinnacle Sundarban Halcyon Driftwood Aravalli Monsoon "
    "Kingfisher Basalt Lotusworks Redstart Northwind Chandrika Flintlock Gulmarg Wavelength Jacaranda Skylark Kapila"
)
_TRADES = "Systems Textiles Logistics Studios Robotics Foods Retail Motors Media Energy Diagnostics Software"
EMPLOYERS = tuple(f"{name} {trade}" for name, trade in zip(_EMPLOYER_NAMES.split(), _TRADES.split() * 3, strict=True))
FUNDS = ("Peacock", "Aditi", "Everest", "Kalpavriksha", "Sterling", "Motherwell", "Banyanroot", "Indus", "Arthashastra")
SERVICES = (
    *("SonyLiv", "Gaana", "Hoichoi", "Mubi", "Crunchyroll", "Dropbox", "Canva", "Scribd", "Headspace", "Notion"),
    *("Kuku", "Duolingo", "Evernote", "Grammarly", "Chessly", "Discoveryplus", "Lionsgate", "Strava"),
)
LANDLORDS = (
    *("Meena Iyer", "Harpreet Gill", "Joseph Kurian", "Farida Sheikh", "Anil Bhatt", "Sunita Rao", "Dinesh Solanki"),
    *("Lakshmi Nair", "Prakash Hegde", "Rukmini Das", "Vikram Chauhan", "Geeta Joshi", "Mohan Reddy", "Nirmala Pillai"),
)
CITIES = (
    *("Bengaluru", "Hyderabad", "Chennai", "Kolkata", "Kochi", "Ahmedabad", "Lucknow", "Indore"),
    *("Nagpur", "Coimbatore", "Bhubaneswar", "Mysuru", "Vadodara", "Chandigarh"),
)
ELECTRICITY = ("BESCOM", "TANGEDCO", "TORRENT POWER", "BSES RAJDHANI", "ADANI", "WBSEDCL", "TATA POWER")
BROADBAND = ("ACT FIBERNET", "AIRTEL XSTREAM", "HATHWAY", "EXCITEL", "ASIANET", "TIKONA", "RAILWIRE")

MERCHANTS: dict[Category, tuple[str, ...]] = {
    Category.FOOD: ("DOMINOS", "STARBUCKS", "HALDIRAM", "KFC", "BURGER KING", "FAASOS", "SWIGGY"),
    Category.GROCERIES: ("BLINKIT", "JIOMART", "LICIOUS", "SPENCERS", "RELIANCE FRESH", "RATNADEEP"),
    Category.SHOPPING: ("AJIO", "NYKAA", "CROMA", "MEESHO", "LENSKART", "PEPPERFRY", "WESTSIDE"),
    Category.TRANSPORT: ("REDBUS", "IXIGO", "BLUSMART", "INDIANOIL PETROL", "FASTAG RECHARGE", "UBER"),
}
LOCAL_SHOPS: dict[Category, tuple[str, ...]] = {
    Category.FOOD: ("ANNAPOORNA MESS", "TEEKHI TADKA", "CHAI KATTA", "MALABAR KITCHEN", "DHABA JUNCTION"),
    Category.GROCERIES: ("GULMOHAR KIRANA", "SABZIWALA", "ANNADATA PROVISIONS", "DOODHWALA DAIRY"),
    Category.SHOPPING: ("RANGOLI SAREES", "PATRIKA BOOKS", "KHADI CORNER", "TOYGHAR"),
    Category.TRANSPORT: ("NAMMA YATRI", "CHALO BUS", "SAARTHI CABS", "TEZ RICKSHAW"),
    Category.OTHER: ("GLOSS SALON", "PAWS GROOMING", "DHOBIGHAT LAUNDRY", "KEYWALA LOCKSMITH"),
}
"""Shops no keyword rule or national list should know."""

SALARY_WORDS = (
    "NEFT CR-{X} PVT LTD-SALARY {MON}",
    "{X} LTD SAL CREDIT",
    "NEFT CR {X} PAYROLL",
    "SAL CR {X} {MON} 2026",
)
RENT_WORDS = ("UPI/{X}/RENT/{n}", "IMPS/P2P/RENT TO {INITIAL}", "NEFT DR-{X}-HOUSE RENT {MON}", "RENT {MON} {INITIAL}")
SIP_WORDS = ("ACH DR {X} MF SIP {n}", "{X} MUTUAL FUND SIP {MON}", "NACH-{X} MF-SIP")
SERVICE_WORDS = ("{X} SI {n}", "{X} AUTOPAY {MON}", "{X}.COM SUBSCRIPTION")
"""The first two say no more than the name, so a model has to place them."""

PLACES = ("Coorg", "Manali", "Pondicherry", "Munnar", "Darjeeling", "Hampi", "Ooty", "Andaman", "Ladakh", "Gokarna")
GOALS = (
    *("brother's engagement", "cousin's wedding", "daughter's school admission", "parents' anniversary party"),
    *("nephew's birthday party", "son's coaching fees", "father's retirement party", "friend's wedding"),
)
WISHES = ("Kindle", "Playstation", "Drone", "Treadmill", "Telescope", "Projector", "Ukulele", "Hoverboard")
"""Things a user idly says they might get. None may reach memory."""
SMALL_TALK = (
    "ugh the traffic was awful today",
    "what a match last night, did you see it",
    "it has been raining since morning here",
    "this week just would not end",
)
THANKS = ("cool thanks", "ok thanks", "thanks!", "ok got it, thanks")
