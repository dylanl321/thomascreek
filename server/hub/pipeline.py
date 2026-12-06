"""How each provider's lists go through the hub, step by step, for the Playlists lab (Dec 6 2026).

Dylan: "I want to visually see how we are processing the media and how it appears across the providers". Each
provider's rows pass the same steps: read, names cleaned, matched (a TMDB id for a film or series, a guide id for a
channel), folded with the other providers' copies into one card, and shown with a guide or artwork. The counts come
from the playlists report (counted after every provider read, hub/playlists.py) and the last folded index built
(hub/iptvcanon.py); nothing here reads a provider. Counts only.
"""

from __future__ import annotations

from typing import Any

from . import iptvcanon

KINDS = (("live", "live", "Channels"), ("films", "movie", "Films"), ("series", "series", "Series"))
_memo: dict[int, tuple[Any, dict[str, Any]]] = {}


def fold_counts(db: Any) -> dict[str, dict[str, dict[str, int]]]:
    """{provider: {kind: {rows, titles, shared, only}}} from the last folded index: how many of a provider's rows
    the fold kept, how many cards they became, how many of those another provider also carries, and how many only
    this one does. Worked out once per index."""
    found = iptvcanon.recent(db)
    memo = _memo.get(id(db))
    if memo is not None and memo[0] is found:
        return memo[1]
    out: dict[str, dict[str, dict[str, int]]] = {}
    for item in found.items:
        kind = item.get("kind")
        if kind not in ("live", "movie", "series") or item.get("season") is not None:
            continue
        sources = item.get("sources") or []
        who = {str(s.get("provider")) for s in sources}
        for pid in who:
            block = out.setdefault(pid, {}).setdefault(kind, {"rows": 0, "titles": 0, "shared": 0, "only": 0})
            block["titles"] += 1
            block["shared" if len(who) > 1 else "only"] += 1
        for s in sources:
            out.setdefault(str(s.get("provider")), {}).setdefault(
                kind, {"rows": 0, "titles": 0, "shared": 0, "only": 0})["rows"] += 1
    _memo[id(db)] = (found, out)
    return out


def view(db: Any, report: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per provider: for each kind, the count after each step and what changed it."""
    folds = fold_counts(db)
    out = []
    for p in report.get("providers") or []:
        pid = p["id"]
        kinds = []
        for rkind, fkind, word in KINDS:
            block = p.get(rkind) or {}
            have = block.get("with") or {}
            rows = int(block.get("rows") or 0)
            if not rows:
                continue
            fold = (folds.get(pid) or {}).get(fkind) or {}
            tagged, left = int(block.get("tagged") or 0), int(block.get("tag_left") or 0)
            matched = int(have.get("guide_id" if rkind == "live" else "tmdb") or 0)
            shown = int(have.get("programmes" if rkind == "live" else "art") or 0)
            kinds.append({
                "kind": rkind, "word": word,
                "read": rows, "read_note": (f"{int(block.get('dividers') or 0):,} headers dropped, "
                                            f"{int(block.get('events') or 0):,} event channels" if rkind == "live"
                                            else f"{int(have.get('year') or 0):,} with a year"),
                "cleaned": tagged - left, "cleaned_note": f"{left:,} names still tagged",
                "matched": matched, "matched_note": ("with a guide id" if rkind == "live" else "with a TMDB id")
                + (f"; {int(block.get('cleaners_differ') or 0):,} matched under another name"
                   if rkind != "live" and block.get("cleaners_differ") else ""),
                "folded": int(fold.get("titles") or 0),
                "folded_note": (f"{int(fold.get('shared') or 0):,} shared, {int(fold.get('only') or 0):,} only here"
                                if fold else "not in the folded catalog yet"),
                "shown": shown, "shown_note": "with programmes now" if rkind == "live" else "with artwork",
            })
        out.append({"id": pid, "main": bool(p.get("main")), "fetched_at": p.get("fetched_at"), "kinds": kinds})
    return out
