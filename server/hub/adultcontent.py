"""Pornography and other explicit adult titles from the IPTV providers, recognised in one place.

Providers file their porn under a category of their own ("For Adults", "XXX", "Adult 18+", "VOD | Adults") and
often tag the names too ("[XXX] ...", "18+ | ..."). Those titles never go in a row the hub builds (New movies, Top
rated, genres, picks, the hero) for anyone: Dylan, Dec 6 2026, after porn showed in the living room's New movies
row. A grown-up still finds them by asking (a search that says "adult", "xxx" or "18+", or the category itself).

`category()` judges a category or group name, `title()` a provider's raw name (the hub's clean names drop the
"[XXX]" tag, so judge the raw one), and `row()` a catalog or Explore row by all of them.
"""

from __future__ import annotations

import re
from typing import Any

# "Adult" alone is how providers name the section; the few grown-up categories that aren't porn are let through.
_CATEGORY = re.compile(
    r"(?<![\w-])(?:for\s+adults?|adults?(?!\s*(?:swim|animation|animated|cartoons?|education|comed\w*|drama\w*"
    r"|learning|literacy|contemporary))|xxx+|x{2,}|18\s*\+|\+\s*18|porn\w*|erotic\w*|erotica|hentai|nsfw|sex\w*"
    r"|playboy|hustler|penthouse|brazzers)(?![\w])", re.I)
# A grown-up category with a word that keeps it ordinary ("Young Adult", "Adult Swim").
_CATEGORY_OK = re.compile(r"\byoung\s+adults?\b|\bnew\s+adult\b", re.I)
# In a title only the unmistakable marks count: "xXx" (2002) and "Sex Education" are ordinary titles.
_TITLE = re.compile(
    r"^\s*[\[(|]\s*(?:xxx+|18\s*\+|\+\s*18|adults?|porn)\s*[\])|]"     # "[XXX] ...", "(18+) ...", "|ADULT| ..."
    r"|^\s*(?:xxx+|18\+|adults?)\s*(?:[|–—]|-(?=\s))|^\s*(?:18\+|adults?)\s*:"  # "XXX - ...", "18+ | ...", "ADULT: ..."
    r"|[\[(|]\s*(?:xxx+|18\s*\+|porn)\s*[\])|]\s*$"                     # "... [XXX]", "... (18+)"
    r"|^\s*\[\s*x\s*\]\s*\["                                              # "[X][Studio] ..." (Dec 6 2026)
    r"|\s(?:xxx+)\s*$"                                                    # "... XXX"
    r"|^\s*\[\s*(?:private|pure\s*pleasures|pure\s*passion|pink\s*o\s*t?\s*girls|burning\s*angel|hustler|bang\s*bros"
    r"|brazzers|vivid|evil\s*angel|jules\s*jordan|reality\s*kings|naughty\s*america|digital\s*playground"
    r"|wicked|penthouse|playboy|blacked|tushy|vixen|marc\s*dorcel|dorcel)\s*\]"  # "[Studio] ..."
    r"|\bporn\w*|\bhentai\b|\bbrazzers\b|\bbangbros\b|\breality\s*kings\b|\bnaughty\s*america\b"
    r"|\bblacked(?:raw)?\b|\btushy\b|\bpornhub\b|\bmilfs?\b|\bgangbang\w*",
    re.I)
_GENRE = re.compile(r"(?<![\w-])(?:adult|xxx+|porn\w*|erotic\w*|hentai)(?![\w])", re.I)
# Words that ask for the grown-up section in a search ("Hide unless asked": Dylan, Nov 19 2026).
_ASKED = re.compile(r"\b(?:adults?|xxx|18\s*\+|porn\w*|erotic\w*)(?!\w)")
_RATINGS = {"X", "XX", "XXX", "AO"}


def category(name: object) -> bool:
    """A provider category or group name that holds explicit adult titles."""
    text = str(name or "").strip()
    if not text or _CATEGORY_OK.search(text):
        return False
    return bool(_CATEGORY.search(text))


def asked(words: str | None) -> bool:
    """A grown-up's search that asks for this section by name; every other search leaves it out."""
    return bool(_ASKED.search((words or "").lower()))


def title(name: object) -> bool:
    """A provider's raw title with an unmistakable adult mark ("[XXX] ...", "18+ | ...", a porn studio)."""
    return bool(_TITLE.search(str(name or "")))


def genre(value: object) -> bool:
    if isinstance(value, (list, tuple, set)):
        return any(genre(v) for v in value)
    return bool(_GENRE.search(str(value or "")))


def rating(value: object) -> bool:
    return str(value or "").strip().upper() in _RATINGS


def row(item: dict[str, Any]) -> bool:
    """A catalog, Explore or search row that is explicit adult content, by its category, group, name, genre or
    rating."""
    if not isinstance(item, dict):
        return False
    for key in ("category", "group", "category_label", "group_label"):
        if category(item.get(key)):
            return True
    for key in ("name", "title", "raw_title"):
        if title(item.get(key)):
            return True
    return genre(item.get("genre")) or genre(item.get("genres")) or rating(item.get("rating"))
