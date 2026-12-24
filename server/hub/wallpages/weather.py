"""The weather in full on a wall tablet (docs/wall-weather.md): hours, days, rain, wind, warnings, one day, one warning.

`weather:` opens on the hours, `weather:wind` on another tab, `weather:day/2026-12-26` one day and
`weather:warning/<id>` one official warning. The numbers are the Weather page's own (hub/forecast.py),
so every screen says the same.
Children see the forecast and the names of warnings, as on the Weather page.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from ..forecast import with_rain_seen
from ..policy import Subject
from ..smart import alert_when, clock
from ..wallcards import _chance, _date, _day, _deg, icon
from ..wallweather import hour_words, seen_card
from . import Ask, PageError

log = logging.getLogger("hub.wallpages.weather")

CHILDREN = ("weather",)        # and no radar: it shows where the house is
DAYS_ON_BAR = 9
TABS = (("hours", "Hours"), ("days", "Days"), ("rain", "Rain"), ("wind", "Wind"), ("warnings", "Warnings"))
REFRESH_S = 300
WAIT_S = 4.0
COLUMNS = 12
GUSTY = 35              # mph: worth a color
WET = 0.01              # inches in an hour
LIKELY = 50             # percent


def _mph(v: Any) -> str | None:
    return None if v is None else f"{round(v)} mph"


def _inches(v: float) -> str:
    return "a trace" if 0 < v < 0.05 else f"{v:.1f} in"


def _wind(row: dict[str, Any]) -> str:
    if row.get("wind") is None:
        return ""
    if row["wind"] < 3:
        return "Calm"
    gust = f", gusts {round(row['gust'])}" if (row.get("gust") or 0) >= row["wind"] + 8 else ""
    return " ".join(x for x in (row.get("wind_dir"), f"{round(row['wind'])} mph{gust}") if x)


class WeatherPages:
    def __init__(self, hub: Any):
        self.hub = hub

    # ------------------------------------------------------------ reading

    def _now(self) -> datetime:
        now: datetime = self.hub.policy.now()
        return now

    def _ts(self, t: str) -> int:
        """The forecast's own local time as seconds."""
        return int(datetime.fromisoformat(t).replace(tzinfo=self.hub.policy.tz).timestamp())

    def _clock(self, t: str | None) -> str | None:
        if not t:
            return None
        at = datetime.fromisoformat(t)
        return clock(at.hour * 60 + at.minute)

    async def _read(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """(the forecast, the National Weather Service's words for each half day, if they came)."""
        fcs = self.hub.forecasts
        try:
            home = await asyncio.wait_for(fcs.home(), WAIT_S)
            fc = await asyncio.wait_for(fcs.forecast(*home), WAIT_S) if home else None
        except Exception as exc:  # noqa: BLE001  said below
            log.info("wall weather: %s", type(exc).__name__)
            raise PageError(503, "weather", "The forecast didn't answer. Try again in a minute.") from None
        if fc is None:
            raise PageError(404, "no_place", "The hub doesn't know where the house is yet")
        if not fc.get("hourly") or not fc.get("daily"):
            raise PageError(503, "weather", "There is no forecast just now. Try again in a minute.")
        hour = f"{self._now():%Y-%m-%dT%H}"     # a kept forecast can still list hours that are over
        fc = {**fc, "hourly": [h for h in fc["hourly"] if h["t"][:13] >= hour] or fc["hourly"]}
        return with_rain_seen(fc, await self.hub.wall_radar.over_home()), await self._text(home)

    async def _text(self, home: tuple[float, float]) -> list[dict[str, Any]]:
        async def read() -> list[dict[str, Any]]:
            pt = await self.hub.forecasts.nws_point(*home)
            url = (pt or {}).get("forecast")
            got: list[dict[str, Any]] = await self.hub.forecasts.nws_text(url) if url else []
            return got

        try:
            return await asyncio.wait_for(read(), 1.5)
        except Exception:  # noqa: BLE001  the numbers are enough
            return []

    # ------------------------------------------------------------ parts

    def _chart(self, rows: list[dict[str, Any]], series: list[dict[str, Any]], fc: dict[str, Any],
               **more: Any) -> dict[str, Any]:
        """One chart over these hours. A series names the field its points come from."""
        at_s = [self._ts(r["t"]) for r in rows]
        out = [{k: v for k, v in s.items() if k != "of"}
               | {"points": [[t, r.get(s["of"])] for t, r in zip(at_s, rows, strict=True)]} for s in series]
        first, last = at_s[0], at_s[-1]
        marks = [{"at": at, "label": word} for d in fc["daily"]
                 for k, word in (("sunrise", "Sunrise"), ("sunset", "Sunset"))
                 if d.get(k) and first <= (at := self._ts(d[k])) <= last]
        return {"from": first, "to": last, "series": out, "marks": marks, **more}

    def _temps(self, rows: list[dict[str, Any]], fc: dict[str, Any]) -> dict[str, Any]:
        series: list[dict[str, Any]] = [{"name": "Temperature", "tone": "warn", "kind": "line", "of": "temp"}]
        if any(abs(r["feels"] - r["temp"]) >= 3 for r in rows if None not in (r.get("feels"), r.get("temp"))):
            series.append({"name": "Feels like", "kind": "line", "dash": True, "of": "feels"})
        return {"title": "Temperature", "chart": self._chart(rows, series, fc, unit="°")}

    def _chances(self, rows: list[dict[str, Any]], fc: dict[str, Any]) -> dict[str, Any]:
        series: list[dict[str, Any]] = [{"name": "Chance", "tone": "accent", "kind": "bars", "of": "rain_chance"}]
        return {"title": "Chance of rain or snow", "chart": self._chart(rows, series, fc, unit="%", min=0, max=100)}

    def _winds(self, rows: list[dict[str, Any]], fc: dict[str, Any]) -> dict[str, Any]:
        series: list[dict[str, Any]] = [
            {"name": "Wind", "tone": "accent", "kind": "line", "of": "wind"},
            {"name": "Gusts", "tone": "warn", "kind": "line", "dash": True, "of": "gust"}]
        return {"title": "Wind", "chart": self._chart(rows, series, fc, unit=" mph", min=0)}

    def _columns(self, rows: list[dict[str, Any]], now: bool) -> dict[str, Any]:
        """Up to twelve hours, spread over all of them."""
        step = max(1, -(-len(rows) // COLUMNS))
        cols = []
        for i, h in enumerate(rows[::step][:COLUMNS]):
            at = datetime.fromisoformat(h["t"])
            cols.append({"top": "Now" if now and i == 0 else f"{at.hour % 12 or 12} {'am' if at.hour < 12 else 'pm'}",
                         "icon": icon(h.get("symbol")), "art": h.get("art"), "big": _deg(h.get("temp")),
                         "sub": _chance(h.get("rain_chance"))})
        return {"card": {"columns": cols}}

    def _warned(self, s: Subject) -> list[dict[str, Any]]:
        """As the warnings tile lists them."""
        rows: list[dict[str, Any]] = self.hub.wall_tiles.cards.warnings(s, {})["card"]["rows"]
        return rows

    # ------------------------------------------------------------ the pages

    async def page(self, s: Subject, id: str, ask: Ask) -> dict[str, Any]:
        kind, _, rest = id.partition("/")
        if kind == "warning" and rest:
            return self._warning(s, rest)
        fc, text = await self._read()
        if kind == "day":
            return self._one_day(s, ask.tab or rest, fc, text)
        tab = next((t for t in (ask.tab, kind) if t in dict(TABS)), "hours")
        now = fc.get("now") or {}
        feels = now.get("feels")
        sub = " · ".join(x for x in (
            _deg(now.get("temp")), str(now.get("condition") or "").capitalize(),
            f"feels like {_deg(feels)}" if feels is not None and abs(feels - (now.get("temp") or 0)) >= 3 else None,
        ) if x)
        sections = await getattr(self, f"_{tab}")(s, fc, text)
        if tab != "warnings" and (warned := self._warned(s)):
            sections.insert(0, {"card": {"rows": warned}})
        n = len(self._warned(s))
        return {"title": "Weather", "sub": sub, "icon": icon(now.get("symbol")), "art": now.get("art"),
                "refresh_s": REFRESH_S,
                "tabs": [{"id": i, "title": f"{t} ({n})" if i == "warnings" and n else t} for i, t in TABS], "tab": tab,
                "sections": sections}

    def _radar(self, s: Subject) -> list[dict[str, Any]]:
        if s.is_child_like:
            return []
        return [{"card": {"rows": [{"icon": "🛰️", "name": "Radar", "sub": "Move it, zoom it, and see the hours ahead",
                                    "open": "radar:"}]}}]

    async def _hours(self, s: Subject, fc: dict[str, Any], text: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows = fc["hourly"]
        n = fc.get("now") or {}
        facts = [("💧", "Humidity", f"{round(n['humidity'])}%" if n.get("humidity") is not None else None),
                 ("💦", "Dew point", _deg(n["dew_point"]) if n.get("dew_point") is not None else None),
                 ("🧭", "Pressure",
                  f"{n['pressure']} in, {n.get('pressure_trend') or 'steady'}" if n.get("pressure") else None),
                 ("👁️", "Visibility", f"{n['visibility']:g} miles" if n.get("visibility") is not None else None),
                 ("🧴", "UV", n.get("uv_words") if n.get("is_day") else None),
                 ("🌅", "Sunrise", self._clock(fc.get("sunrise"))), ("🌇", "Sunset", self._clock(fc.get("sunset")))]
        out = [{**self._columns(rows[:COLUMNS], now=True), "line": fc.get("next_hour") or None}]
        if text and text[0].get("text"):
            out.append({"title": str(text[0].get("name") or "Today"), "card": {"text": text[0]["text"]}})
        return [*out, self._temps(rows, fc), self._chances(rows, fc),
                *({**r, "side": True} for r in self._radar(s)),
                {"title": "Right now", "side": True,
                 "card": {"rows": [{"icon": i, "name": k, "value": v} for i, k, v in facts if v]}}]

    def _day_row(self, d: dict[str, Any]) -> dict[str, Any]:
        day = _date(d.get("date"))
        wet = d.get("rain_chance") or 0
        words = [str(d.get("condition") or "").capitalize(), f"{round(wet)}% chance of rain" if wet >= 15 else None,
                 f"gusts {round(d['gust'])} mph" if (d.get("gust") or 0) >= GUSTY else None]
        return {"icon": icon(d.get("symbol")), "art": d.get("art"),
                "name": _day(day, self._now().date()) if day else "",
                "value": f"{_deg(d.get('high'))} / {_deg(d.get('low'))}",
                "sub": " · ".join(w for w in words if w), "open": f"weather:day/{d.get('date')}"}

    async def _days(self, s: Subject, fc: dict[str, Any], text: list[dict[str, Any]]) -> list[dict[str, Any]]:
        days = self._ahead(fc)
        noon = [self._ts(f"{d['date']}T12:00") for d in days]
        band = [[t, d.get("low"), d.get("high")] for t, d in zip(noon, days, strict=True)]
        out: list[dict[str, Any]] = [
            {"card": {"rows": [self._day_row(d) for d in days]}},
            {"title": "Low to high", "side": True, "chart": {"unit": "°", "from": noon[0], "to": noon[-1], "series": [
                {"name": "Low to high", "tone": "warn", "kind": "band", "points": band}]}}]
        if not s.is_child_like and (later := await self._later()):
            out.append({"title": "Weeks ahead", "side": True, "card": {"rows": later}})
        return out

    def _ahead(self, fc: dict[str, Any]) -> list[dict[str, Any]]:
        today = self._now().date().isoformat()
        return [d for d in fc["daily"] if d.get("date") and d["date"] >= today] or fc["daily"]

    async def _later(self) -> list[dict[str, Any]]:
        got = await self.hub.wall_tiles.cards.outlook(None, {})
        rows: list[dict[str, Any]] = (got.get("card") or {}).get("rows") or []
        return rows

    async def _rain(self, s: Subject, fc: dict[str, Any], text: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows, days, now = fc["hourly"], self._ahead(fc), fc.get("now") or {}
        soon = [m for m in fc.get("minutely") or [] if m.get("precip") is not None]
        out: list[dict[str, Any]] = []
        if fc.get("seen"):
            out.append({"card": seen_card(fc["seen"])})
        elif any(m["precip"] >= WET / 2 for m in soon):
            pts = [[self._ts(m["t"]), round(m["precip"] * 4, 2)] for m in soon]
            out.append({"title": "The next two hours", "line": fc.get("next_hour") or None, "chart": {
                "unit": " in/hr", "from": pts[0][0], "to": pts[-1][0] + 900, "min": 0,
                "series": [{"name": "Rain", "tone": "accent", "kind": "bars", "points": pts}]}})
        else:
            wet = next((h for h in rows if (h.get("rain_chance") or 0) >= LIKELY), None)
            later = f"{round(wet['rain_chance'])}% chance around {hour_words(wet['t'], self._now())}" if wet else \
                "None likely in the next two days"
            out.append({"card": {"icon": "☂️" if wet else "🌤️", "big": "Dry for now" if wet else "Dry", "sub": later,
                                 "art": "umbrella" if wet else now.get("art")}})
        out += [self._chances(rows, fc)]
        if any((h.get("precip") or 0) >= WET for h in rows):
            out.append({"title": "How much, each hour", "chart": self._chart(
                rows, [{"name": "Amount", "tone": "accent", "kind": "bars", "of": "precip"}], fc, unit=" in", min=0)})
        today = self._now().date()
        sums = [{"icon": icon(d.get("symbol")), "art": d.get("art"), "name": _day(date.fromisoformat(d["date"]), today),
                 "value": f"{d['snow']:g} in of snow" if (d.get("snow") or 0) >= 0.1 else _inches(d.get("precip") or 0),
                 "sub": f"{round(d.get('rain_chance') or 0)}% chance", "open": f"weather:day/{d['date']}"}
                for d in days if (d.get("precip") or 0) > 0 or (d.get("snow") or 0) > 0]
        out.append({"title": "The next ten days", "side": True, "card": {"rows": sums}} if sums else
                   {"title": "The next ten days", "side": True, "card": {"text": "No rain or snow expected"}})
        return [*out, *({**r, "side": True} for r in self._radar(s))]

    async def _wind(self, s: Subject, fc: dict[str, Any], text: list[dict[str, Any]]) -> list[dict[str, Any]]:
        n = fc.get("now") or {}
        rows = []
        for d in self._ahead(fc):
            gust = d.get("gust") or 0
            rows.append({"icon": "💨", "name": _day(date.fromisoformat(d["date"]), self._now().date()),
                         "value": f"gusts {_mph(gust)}" if gust else None, "tone": "warn" if gust >= GUSTY else None,
                         "sub": " ".join(x for x in (d.get("wind_dir"), f"up to {_mph(d.get('wind'))}") if x),
                         "open": f"weather:day/{d['date']}"})
        top = max(fc["hourly"], key=lambda h: h.get("gust") or 0)
        worst = f"Strongest gusts {_mph(top['gust'])}, {hour_words(top['t'], self._now())}" if top.get("gust") else None
        return [{"card": {"icon": "💨", "art": "wind", "big": _wind(n) or "No reading", "sub": worst,
                          "tone": "warn" if (n.get("gust") or 0) >= GUSTY else None}},
                self._winds(fc["hourly"], fc), {"title": "The next ten days", "side": True, "card": {"rows": rows}}]

    async def _warnings(self, s: Subject, fc: dict[str, Any], text: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows = self._warned(s)
        out: list[dict[str, Any]] = [
            {"card": {"rows": rows}} if rows else
            {"card": {"icon": "✅", "big": "No warnings", "sub": "Nothing official for the house right now",
                      "tone": "ok"}}]
        return [*out, *(self._radar(s) if rows else [])]

    def _one_day(self, s: Subject, want: str, fc: dict[str, Any], text: list[dict[str, Any]]) -> dict[str, Any]:
        days = self._ahead(fc)
        d = next((d for d in days if d["date"] == want), None)
        if d is None:
            raise PageError(404, "not_found", "The forecast doesn't reach that day")
        today = self._now().date()
        at = date.fromisoformat(want)
        bar = days[:DAYS_ON_BAR] if d in days[:DAYS_ON_BAR] else days[-DAYS_ON_BAR:]
        rows = [h for h in fc["hourly"] + (fc.get("later") or []) if h["t"][:10] == want]
        facts = [("☔", "Chance of rain", f"{round(d['rain_chance'])}%" if d.get("rain_chance") is not None else None),
                 ("💧", "Rain", _inches(d["precip"]) if d.get("precip") else None),
                 ("❄️", "Snow", f"{d['snow']:g} in" if (d.get("snow") or 0) >= 0.1 else None),
                 ("💨", "Wind", _wind(d) or None), ("🧴", "UV", f"{d['uv']:g}" if d.get("uv") else None),
                 ("🌅", "Sunrise", self._clock(d.get("sunrise"))), ("🌇", "Sunset", self._clock(d.get("sunset")))]
        # A day's own words: its day and its night, found by the date they start on.
        words = [{"title": p["name"], "card": {"text": p["text"]}} for p in text
                 if str(p.get("start") or "")[:10] == want and p.get("text")]
        sections: list[dict[str, Any]] = [
            {"card": {"icon": icon(d.get("symbol")), "art": d.get("art"),
                      "sub": str(d.get("condition") or "").capitalize(),
                      "big": f"{_deg(d.get('high'))} / {_deg(d.get('low'))}"}}, *words[:2]]
        if len(rows) >= 2:
            sections += [self._columns(rows, now=at == today), self._temps(rows, fc), self._chances(rows, fc)]
            if (d.get("gust") or 0) >= GUSTY:
                sections.append(self._winds(rows, fc))
        sections.append({"title": "The day", "side": True,
                         "card": {"rows": [{"icon": i, "name": k, "value": v} for i, k, v in facts if v]}})
        name = "Today" if at == today else "Tomorrow" if at == today + timedelta(days=1) else f"{at:%A}"
        return {"title": name, "sub": f"{at:%B} {at.day}", "icon": icon(d.get("symbol")), "art": d.get("art"),
                "refresh_s": REFRESH_S, "tab": want, "sections": sections,
                "tabs": [{"id": x["date"], "title": _day(date.fromisoformat(x["date"]), today)} for x in bar]}

    def _warning(self, s: Subject, aid: str) -> dict[str, Any]:
        if s.is_child_like:
            raise PageError(403, "forbidden", "Ask a grown-up")
        a = next((a for a in self.hub.forecasts.cached_home_alerts() if a["id"] == aid), None)
        if a is None:
            raise PageError(404, "not_found", "That warning is over")
        when = alert_when(a, self._now(), self.hub.policy.tz)
        tone = "alert" if a.get("level") == "warning" else "warn" if a.get("level") == "watch" else None
        sections: list[dict[str, Any]] = [{"card": {"icon": "🌩️", "big": a["event"], "sub": when, "tone": tone}}]
        for title, k in (("What to do", "instruction"), ("What to expect", "description")):
            if a.get(k):
                sections.append({"title": title, "card": {"text": a[k]}})
        about = (("📍", "Where", a.get("area")), ("🏛️", "From", a.get("sender")))
        rows = [{"icon": i, "name": n, "sub": v} for i, n, v in about if v]
        sections += [{"side": True, "card": {"rows": rows}}, *({**r, "side": True} for r in self._radar(s))]
        return {"title": a["event"], "sub": when, "icon": "🌩️", "refresh_s": 120, "sections": sections}


def pages(hub: Any) -> dict[str, Any]:
    return {"weather": WeatherPages(hub).page, "radar": None}   # the app draws the radar (hub/wallradar.py)
