"""How well the hub folds provider copies of one film or series into one title, measured on the real library.

    python3 tools/match_report.py dump https://<hub address> out.json   # signed in as tools/timing.py's device
    python3 tools/match_report.py report out.json                       # the fold as the hub served it
    python3 tools/match_report.py report out.json --refold              # folded again by this checkout's rules
    python3 tools/match_report.py report out.json --refold --code ../other/server   # ... or another checkout's

`dump` reads `/v1/tv/catalog` (films and series, every provider's copies) once and writes it to a file readable by
you only. It holds titles and provider ids, never a login or an address. `report` counts titles, titles with copies
from several providers, and two kinds of likely mistakes, judged by a plain rule that is independent of the hub's:

- a likely miss: two titles that are spelled the same once punctuation, accents, "the", "&" and roman numerals are
  set aside, of the same kind and year (or one without a year);
- a likely wrong fold: one title whose copies name different years (more than one apart) or share almost no words.

`--refold` rebuilds the provider rows from the dump (name, provider, id; the provider's own year and TMDB id are not
in the dump, so those are read from the name only) and folds them with the rules in `--code`, so two checkouts can be
compared on the same rows. Nothing is sent anywhere.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Any

_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5"}
_NOISE = re.compile(r"\b(?:4k|uhd|2160p|fhd|1080p|hd|720p|sd|hevc|h\.?26[45]|x26[45]|hdr10?\+?|multi|subs?)\b", re.I)
_LEAD = re.compile(r"^\s*(?:\|[^|]{1,8}\||\[[^\]]{1,8}\]|[A-Z+]{1,8}\s*[-\u2013|:])\s*")
_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")


def judge_key(name: str) -> tuple[str, int | None]:
    """The report's own plain idea of one title: (spelling with the noise set aside, year in the name)."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    for _ in range(3):
        text = _LEAD.sub("", text)
    year_m = _YEAR.search(text)
    year = int(year_m.group(1)) if year_m else None
    text = re.sub(r"[(\[][^)\]]*[)\]]", " ", text)
    text = _YEAR.sub(" ", text)
    text = _NOISE.sub(" ", text).casefold().replace("&", " and ")
    words = [w for w in re.split(r"[^\w]+", text) if w]
    if words and words[0] in ("the", "a", "an") and len(words) > 1:
        words = words[1:]
    words = [_ROMAN.get(w, _WORDS.get(w, w)) for w in words]
    return "".join(words), year


# -- dump ------------------------------------------------------------------------------------------------------------


def dump(base: str, out: str, device: str) -> int:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import httpx
    from timing import DEVICE_FILE, sign_in

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    token, who = sign_in(base, ctx, device or DEVICE_FILE)
    if not token:
        print(f"not signed in: {who}")
        return 1
    body: dict[str, Any] = {}
    with httpx.Client(base_url=base, verify=ctx, timeout=180) as c:
        for kind in ("movie", "series"):
            r = c.get("/v1/tv/catalog", params={"kind": kind}, headers={"Authorization": f"Bearer {token}"})
            if r.status_code != 200:
                print(f"{kind}: the hub answered {r.status_code}")
                return 1
            body[kind] = r.json().get("items") or []
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(body, f)
    print(f"wrote {sum(len(v) for v in body.values())} titles ({who})")
    return 0


# -- report ----------------------------------------------------------------------------------------------------------


class _Kv:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def kv_get(self, key: str) -> Any:
        return self.data.get(key)

    def kv_set(self, key: str, value: Any) -> None:
        self.data[key] = value


def refold(items: list[dict[str, Any]], code: str) -> list[dict[str, Any]]:
    sys.path.insert(0, os.path.abspath(code))
    for name in [m for m in sys.modules if m == "hub" or m.startswith("hub.")]:
        del sys.modules[name]
    from hub import iptvcanon

    rows = []
    for item in items:
        for source in item.get("sources") or []:
            rows.append({"provider": source.get("provider"), "kind": item.get("kind"),
                         "stream_id": source.get("stream_id"), "name": source.get("name"), "ref": source.get("ref")})
    db = _Kv()
    folded = iptvcanon.observe(db, rows)["items"]
    return folded + [{"__unsure__": len((db.data.get(iptvcanon.KV) or {}).get("unsure") or [])}]


def measure(items: list[dict[str, Any]], examples: int) -> dict[str, Any]:
    unsure = next((i["__unsure__"] for i in items if "__unsure__" in i), None)
    items = [i for i in items if "__unsure__" not in i]
    out: dict[str, Any] = {}
    for kind in ("movie", "series"):
        mine = [i for i in items if i.get("kind") == kind and i.get("season") is None]
        copies = sum(len(i.get("sources") or []) for i in mine)
        multi = sum(1 for i in mine if len(i.get("sources") or []) > 1)
        cross = sum(1 for i in mine if len({s.get("provider") for s in i.get("sources") or []}) > 1)
        groups: dict[str, list[tuple[int | None, dict[str, Any]]]] = defaultdict(list)
        wrong = []
        for item in mine:
            keys = [judge_key(str(s.get("name") or "")) for s in item.get("sources") or []]
            years = sorted({y for _k, y in keys if y})
            names = {k for k, _y in keys if k}
            if (years and years[-1] - years[0] > 1) or (len(names) > 1 and min(
                    SequenceMatcher(None, a, b).ratio() for a in names for b in names) < 0.5):
                wrong.append(item)
            key, year = judge_key(str(item.get("title") or ""))
            seen: set[tuple[str, int | None]] = set()
            for k, y in keys + [(key, year or item.get("year"))]:
                if k and (k, y) not in seen:
                    seen.add((k, y))
                    groups[k].append((y, item))
        missed = []
        for key, entries in groups.items():
            ids = {e[1]["id"] for e in entries}
            if len(ids) < 2:
                continue
            seen_years = {e[0] for e in entries if e[0]}
            if len(seen_years) <= 1:  # one year (or none): one film the hub shows as several titles
                missed.append((key, sorted(ids), sorted({str(e[1].get("title")) for e in entries})))
        providers = Counter(s.get("provider") for i in mine for s in i.get("sources") or [])
        biggest = sorted(mine, key=lambda i: -len(i.get("sources") or []))[:examples]
        out[kind] = {
            "titles": len(mine), "copies": copies, "providers": dict(providers),
            "with_several_copies": multi, "across_providers": cross,
            "likely_missed": len(missed), "likely_wrong": len(wrong),
            "missed_examples": [m[2] for m in missed[:examples]],
            "wrong_examples": [[s.get("name") for s in w.get("sources") or []][:4] for w in wrong[:examples]],
            # The titles that gathered the most copies, to check by eye that a big fold is one film.
            "biggest": [[item.get("title"), item.get("year"), len(item.get("sources") or []),
                         sorted({str(s.get("name")) for s in item.get("sources") or []})[:8]] for item in biggest],
        }
    if unsure is not None:
        out["waiting_for_ai"] = unsure
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dump")
    d.add_argument("base")
    d.add_argument("out")
    d.add_argument("--device", default="")
    r = sub.add_parser("report")
    r.add_argument("file")
    r.add_argument("--refold", action="store_true")
    r.add_argument("--code", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    r.add_argument("--examples", type=int, default=15)
    args = ap.parse_args()
    if args.cmd == "dump":
        return dump(args.base, args.out, args.device)
    with open(args.file) as f:
        body = json.load(f)
    items = list(body.get("movie") or []) + list(body.get("series") or [])
    if args.refold:
        items = refold(items, args.code)
    print(json.dumps(measure(items, args.examples), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
