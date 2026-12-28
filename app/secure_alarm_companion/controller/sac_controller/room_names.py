"""Which of Nest's room names fits a room of Home Assistant.

The Guard and the Detects can say only the names Nest recorded. A room called something else is
looked up in the tables below. Nothing is guessed: a name that is not covered is not spoken.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

# Nest's IDs, as the gateway has them (IsSupportedWhereSpokenId).
ROOMS = {
    0: "Entryway", 1: "Basement", 2: "Hallway", 3: "Den", 4: "Attic", 5: "Master Bedroom", 6: "Downstairs",
    7: "Garage", 8: "Kids Room", 9: "Bathroom", 10: "Kitchen", 11: "Family Room", 12: "Living Room",
    13: "Bedroom", 14: "Office", 15: "Upstairs", 16: "Dining Room", 21: "Guest House", 22: "Shed",
    26: "Guest Room",
}

# Also known as. In the form that `_plain` gives: small letters, no accents or punctuation.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "Entryway": (
        "entry", "entry way", "entry hall", "entry room", "entrance", "entrance hall", "entrance way", "entranceway",
        "foyer", "vestibule", "lobby", "porch", "front porch", "front door", "front hall", "front hallway",
        "mudroom", "mud room", "boot room", "reception hall"),
    "Basement": ("cellar", "wine cellar", "lower ground floor", "bsmt"),
    "Hallway": (
        "hall", "hall way", "corridor", "passage", "passageway", "landing", "stairs", "stairway", "staircase",
        "stairwell"),
    "Den": ("snug", "tv room", "tv lounge", "television room", "media room", "man cave", "reading room"),
    "Attic": ("loft", "loft room", "loft space", "attic room"),
    "Master Bedroom": (
        "master", "master bed", "master bed room", "master suite", "main bedroom", "main bed room", "main suite",
        "primary bedroom", "primary bed room", "primary suite", "principal bedroom", "owners suite",
        "parents bedroom", "parents room", "our bedroom", "our room"),
    "Downstairs": ("down stairs", "ground floor", "lower floor", "lower level", "main floor", "main level"),
    "Garage": ("car port", "carport", "car garage", "double garage"),
    "Kids Room": (
        "kid room", "kids bedroom", "kids bed room", "childs room", "childs bedroom", "children room",
        "children bedroom", "childrens room", "childrens bedroom", "nursery", "baby room", "babys room",
        "playroom", "play room"),
    "Bathroom": (
        "bath", "bath room", "ensuite", "en suite", "ensuite bathroom", "en suite bathroom", "master bathroom",
        "master bath", "master ensuite", "master en suite", "half bath", "powder room", "shower", "shower room",
        "wet room", "washroom", "wash room", "restroom", "rest room", "toilet", "wc", "w c", "loo", "lavatory",
        "cloakroom", "downstairs toilet", "downstairs loo", "downstairs wc"),
    "Kitchen": ("kitchenette", "galley", "kitchen diner", "kitchen dining room", "kitchen dining", "eat in kitchen"),
    "Family Room": (
        "family", "familyroom", "rec room", "recreation room", "game room", "games room", "great room",
        "bonus room"),
    "Living Room": (
        "living", "livingroom", "living area", "living space", "lounge", "lounge room", "sitting room", "sittingroom",
        "front room", "parlor", "parlour", "drawing room", "reception room"),
    "Bedroom": ("bed", "bed room", "box room"),
    "Office": (
        "home office", "study", "study room", "work room", "workroom", "workspace", "work space", "computer room"),
    "Upstairs": ("up stairs", "upper floor", "upper level", "top floor"),
    "Dining Room": ("dining", "dining area", "diningroom", "diner", "dinner room", "breakfast room", "breakfast nook"),
    "Guest House": (
        "guesthouse", "guest cottage", "annex", "annexe", "granny flat", "in law suite", "in law apartment",
        "mother in law suite", "casita", "pool house"),
    "Shed": ("garden shed", "tool shed", "bike shed", "outbuilding", "barn"),
    "Guest Room": (
        "guest", "guests", "guests room", "guest bedroom", "guest bed room", "guest suite", "spare", "spare room",
        "spare bedroom", "spare bed room"),
}
# Whatever comes before these words, it is that kind of room: "Tims Bedroom", "Blue Bathroom",
# "Office upstairs". Only words that cannot mean something else, so no "hall" ("Concert Hall").
# Tried in this order, when the table has nothing.
PATTERNS: tuple[tuple[str, str], ...] = (
    ("Master Bedroom", r"(master|main|primary) bed ?room"),
    ("Guest Room", r"(guest|spare) (bed ?)?room"),
    ("Kids Room", r"nursery|play ?room"),
    ("Bedroom", r"bed ?room"),
    ("Bathroom", r"bath ?room|shower ?room|wash ?room|rest ?room|cloak ?room|toilet|en ?suite|wc"),
    ("Living Room", r"living ?room|sitting ?room|lounge"),
    ("Dining Room", r"dining ?room"),
    ("Kitchen", r"kitchen"),
    ("Office", r"office|study"),
    ("Garage", r"garage"),
    ("Basement", r"basement|cellar"),
    ("Shed", r"shed"),
)
_PATTERNS = [(name, re.compile(rf"(.+ )?({words})( (upstairs|downstairs|left|right|front|back))?"))
             for name, words in PATTERNS]
# Say which one of several it is. Left out only when the whole name was not found.
_WHICH = frozenset((
    "a", "the", "my", "our", "1st", "2nd", "3rd", "first", "second", "third", "one", "two", "three", "left", "right",
    "north", "south", "east", "west", "front", "back", "rear", "side", "upstairs", "downstairs", "upper", "lower",
    "big", "small", "large", "little", "main", "guest", "guests", "kids", "spare", "family", "shared", "new", "old",
))
_SOMEONES = re.compile(r"^\w+(['’]s|s['’])\s+")


def _plain(name: str) -> str:
    name = "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", re.sub(r"['’]", "", name)).split())


_EXACT = {_plain(name): number for number, name in ROOMS.items()}
_ALSO = {word: _EXACT[_plain(name)] for name, words in SYNONYMS.items() for word in words}
_KNOWN = {**_ALSO, **_EXACT}


def _by_synonym(name: str) -> Optional[int]:
    for whole in (_plain(name), _plain(_SOMEONES.sub("", name.strip()))):
        if whole in _KNOWN:
            return _KNOWN[whole]
        words = [w for w in whole.split() if not w.isdecimal()]
        while words:
            if " ".join(words) in _KNOWN:
                return _KNOWN[" ".join(words)]
            if words[0] not in _WHICH:
                break
            words = words[1:]
    text = " ".join(w for w in _plain(name).split() if not w.isdecimal())
    return next((_EXACT[_plain(room)] for room, pattern in _PATTERNS if pattern.fullmatch(text)), None)


def nest_room(name: str, aliases: Iterable[str] = ()) -> Optional[int]:
    """Nest's ID for a room. A Nest name among its aliases comes before a similar name."""
    names = [name, *sorted(aliases)]
    for find in (lambda n: _EXACT.get(_plain(n)), _by_synonym):
        for n in names:
            number = find(n)
            if number is not None:
                return number
    return None
