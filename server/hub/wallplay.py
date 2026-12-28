"""What a child does on the tablet in their own room (Dec 2026): stars, a timer, a quiz, jokes and light colours.

Dylan, Dec 23 2026: "just make it amazing". Two children use these alone, one who reads and one who is only starting to.
So every card has a picture, a press answers in words at once, a wrong answer is never a dead end, and nothing here is
bought, counted against a child or shown to anybody else.

- Each is a card (hub/wallcards.py), so it needs no app build. A press is one action, `kid.play`, which only works
  from a kids' wall tablet (`play`). It touches nothing in the house and isn't written to the activity log.
- The quiz follows the child: five right answers in a row make it a little harder, two misses on one question tell the
  answer and make it easier again. It keeps the question on the screen and that level, not who missed what.
- A star is one thing ticked today, a step or a chore. Nothing takes one away but unticking it.
"""

from __future__ import annotations

import random
import time
from datetime import date, datetime, timedelta
from typing import Any

from .home import iso
from .policy import Subject
from .wallkids import is_school_bus

PLAY = "kid.play"
KV_PLAY = "wall.kid_play"           # {child or device id: {quiz, decks, timer}}
KV_STARS = "wall.kid_stars"         # {child id: {date: stars}}
STAR_DAYS = 21
RIGHT_FOR_MORE = 5
TOP_LEVEL = 5
WEEK_DAYS = 5
TIMER_SAYS_S = 3 * 60               # how long "Time's up" stays

# (id, picture, name, minutes)
TIMERS: tuple[tuple[str, str, str, int], ...] = (
    ("teeth", "🪥", "Teeth", 2), ("tidy", "🧹", "Tidy up", 5), ("read", "📖", "Reading", 20),
    ("play", "🧩", "Playing", 30))

COLORS: tuple[tuple[str, str, str], ...] = (
    ("🔴", "Red", "#ff2a1a"), ("🟠", "Orange", "#ff7a00"), ("🟡", "Yellow", "#ffd000"), ("🟢", "Green", "#18d048"),
    ("🔵", "Blue", "#1f5bff"), ("🟣", "Purple", "#8a2bff"), ("⚪", "White", "#ffd9a8"))
COLOR_MODES = {"hs", "rgb", "rgbw", "rgbww", "xy"}

JOKES: tuple[tuple[str, str], ...] = (
    ("What do you call a bear with no teeth?", "A gummy bear!"),
    ("Why did the banana go to the doctor?", "It wasn't peeling well!"),
    ("What do you call a sleeping dinosaur?", "A dino-snore!"),
    ("Why can't a bicycle stand up by itself?", "It is two-tired!"),
    ("What do you get when you cross a snowman and a dog?", "Frostbite!"),
    ("Why did the cookie go to the nurse?", "It felt crumby!"),
    ("What is a cat's favorite color?", "Purr-ple!"),
    ("How do you make an octopus laugh?", "With ten-tickles!"),
    ("What do you call cheese that isn't yours?", "Nacho cheese!"),
    ("Why did the teddy bear say no to dessert?", "It was stuffed!"),
    ("What kind of tree fits in your hand?", "A palm tree!"),
    ("Why do bees have sticky hair?", "They use honeycombs!"),
    ("What do you call a fish without an eye?", "A fsh!"),
    ("Where do cows go on Friday night?", "To the moo-vies!"),
    ("Why was six afraid of seven?", "Because seven, eight, nine!"),
    ("What falls in winter but never gets hurt?", "Snow!"),
    ("What did one wall say to the other wall?", "I'll meet you at the corner!"),
    ("Why did the math book look sad?", "It had too many problems!"),
    ("What do elves learn at school?", "The elf-abet!"),
    ("What has hands but can't clap?", "A clock!"),
    ("How does the moon cut its hair?", "Eclipse it!"),
    ("What is a snake's favorite subject?", "Hiss-tory!"),
    ("Why did the scarecrow win a prize?", "He was outstanding in his field!"),
    ("What do you call a dog magician?", "A labracadabrador!"),
    ("What gets wetter the more it dries?", "A towel!"),
    ("Why are ghosts bad liars?", "You can see right through them!"),
    ("What do you call a train that sneezes?", "Achoo-choo train!"),
    ("What has four wheels and flies?", "A garbage truck!"),
)

FACTS: tuple[tuple[str, str], ...] = (
    ("🐙", "An octopus has three hearts."), ("🪐", "A day on Venus is longer than a year on Venus."),
    ("🍌", "A banana is a berry, but a strawberry isn't."), ("🍯", "Honey almost never goes bad."),
    ("🐋", "The blue whale is the biggest animal we know of, bigger than any dinosaur."),
    ("🦋", "Butterflies taste with their feet."), ("🦦", "Sea otters sometimes hold paws while they sleep."),
    ("🧊", "Wombats make poop shaped like cubes."), ("☀️", "Sunlight takes about eight minutes to reach us."),
    ("🦥", "A sloth can take weeks to digest one meal."), ("🦩", "Flamingos are pink because of what they eat."),
    ("🦈", "There were sharks before there were trees."), ("👶", "Babies have more bones than grown-ups."),
    ("🐦", "Hummingbirds can fly backwards."), ("🌕", "Footprints on the Moon can stay for millions of years."),
    ("🐜", "Ants don't have lungs."), ("🐌", "A snail can have thousands of tiny teeth."),
    ("🗼", "The Eiffel Tower gets a little taller in summer."), ("🐄", "Cows can have best friends."),
    ("🌊", "Seahorse dads carry the babies."), ("🐻‍❄️", "Under its white fur, a polar bear has black skin."),
    ("🪶", "An ostrich's eye is bigger than its brain."), ("⚡", "Lightning is hotter than the surface of the Sun."),
    ("🐬", "Dolphins have their own whistles, a bit like names."),
    ("🦒", "A giraffe has as many neck bones as you do: seven."), ("🐐", "Goats have pupils shaped like rectangles."),
    ("🦉", "Owls can't move their eyes, so they turn their heads."), ("🌌", "Jupiter has more than 90 moons."),
)

MOVES: tuple[tuple[str, str], ...] = (
    ("🐸", "Hop like a frog 5 times"), ("🦩", "Stand on one leg and count to 10"),
    ("🐻", "Walk like a bear across the room"),
    ("⭐", "Do 10 star jumps"), ("🐢", "Move as slowly as a turtle"), ("🌳", "Stretch as tall as a tree"),
    ("🐍", "Slide like a snake"), ("🕺", "Dance until you count to 20"), ("🦀", "Walk like a crab"),
    ("🎈", "Take 3 big, slow breaths"), ("🐘", "Stomp like an elephant"), ("🪁", "Spin around 3 times"),
    ("🤗", "Give somebody a hug"), ("🐧", "Waddle like a penguin"), ("🐇", "Hop to the door and back"),
    ("👣", "Touch your toes 5 times"),
)
THINGS = ("🍎", "🐞", "🎈", "🐟", "🌟", "🚗", "🍪", "🐥")


def question(little: bool, level: int, rng: random.Random) -> dict[str, Any]:
    """One question with three answers: `{big, say, answer, options, sub?}`. `say` is the whole of it in words."""
    r = rng.randint
    if little:
        kind = rng.choice(("count", "count", "next") if level < 3 else ("count", "next", "add"))
        thing = rng.choice(THINGS)
        if kind == "count":
            n = r(1, min(10, 3 + level * 2))
            return _three(rng, thing * n, "How many?", n, f"There are {n}" if n > 1 else "There is 1", low=1)
        if kind == "next":
            n = r(1, 7 if level < 3 else 17)
            return _three(rng, f"{n}, {n + 1}, …", "What comes next?", n + 2, f"{n}, {n + 1}, {n + 2}", low=1)
        a, b = r(1, 5), r(1, 5)
        return _three(rng, f"{thing * a} + {thing * b}", "How many together?", a + b, f"{a} and {b} make {a + b}",
                      low=1)
    if level <= 1:
        kind = rng.choice("+-")
        a, b = r(3, 12), r(2, 9)
    elif level == 5:
        kind = rng.choice("+-×÷")
        a, b = (r(3, 12), r(3, 12)) if kind in "×÷" else (r(20, 80), r(11, 49))
    else:
        kind = "×" if level < 4 else rng.choice("×÷")
        a, b = r(2, 10), rng.choice((2, 5, 10) if level == 2 else tuple(range(2, 11)))
    if kind == "+":
        big, n = f"{a} + {b}", a + b
    elif kind == "-":
        a, b = max(a, b), min(a, b)
        big, n = f"{a} − {b}", a - b
    elif kind == "×":
        big, n = f"{a} × {b}", a * b
        return _three(rng, big, None, n, f"{big} is {n}", near=(a, b))
    else:
        big, n = f"{a * b} ÷ {b}", a
    return _three(rng, big, None, n, f"{big} is {n}")


def _three(rng: random.Random, big: str, sub: str | None, n: int, say: str, low: int = 0,
           near: tuple[int, ...] = ()) -> dict[str, Any]:
    wrong = {n + d for d in (-2, -1, 1, 2, *near, *(-x for x in near)) if n + d >= low and d}
    options = sorted([n, *rng.sample(sorted(wrong), 2)])
    return {"big": big, "sub": sub, "answer": n, "options": options, "say": say}


class PlayCards:
    hub: Any

    # ------------------------------------------------------------ what is kept

    @staticmethod
    def _me(s: Subject) -> str:
        return s.person_id or s.device_id or "preview"

    def _kept_play(self, s: Subject) -> dict[str, Any]:
        row = (self.hub.db.kv_get(KV_PLAY) or {}).get(self._me(s))
        return dict(row) if isinstance(row, dict) else {}

    def _keep_play(self, s: Subject, **changed: Any) -> None:
        rows = dict(self.hub.db.kv_get(KV_PLAY) or {})
        rows[self._me(s)] = {**self._kept_play(s), **changed}
        self.hub.db.kv_set(KV_PLAY, rows)

    def _press(self, s: Subject, title: str, icon: str | None = None, **params: Any) -> list[dict[str, Any]]:
        b = self._button(s, title, PLAY, None, params)  # type: ignore[attr-defined]
        return [{**b, "icon": icon} if icon else b] if b else []

    # ------------------------------------------------------------ stars

    def _stars_today(self, child: dict[str, Any]) -> int:
        steps = sum(len(v) for k, v in self.hub.wall_tiles._steps().items() if k.startswith(f"{child['id']}:"))
        chores = (self.hub.smart.chores.get(child["id"]) or {}).get("items") or []
        return steps + sum(1 for x in chores if x.get("done") or x.get("waiting"))

    def count_stars(self, child: dict[str, Any]) -> dict[str, int]:
        """This child's stars by day, today's counted afresh. Also run at every tick, so the ones at bedtime count."""
        today = self.hub.policy.now().date()
        rows = dict(self.hub.db.kv_get(KV_STARS) or {})
        mine = dict(rows.get(child["id"]) or {})
        n = self._stars_today(child)
        if mine.get(today.isoformat(), 0) != n:
            mine[today.isoformat()] = n
            since = (today - timedelta(days=STAR_DAYS)).isoformat()
            mine = {k: v for k, v in mine.items() if k > since}
            self.hub.db.kv_set(KV_STARS, {**rows, child["id"]: mine})
        return mine

    def kid_stars(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """A star for each thing ticked: today's for a little one, else the week's, a day at a time."""
        kids = self.hub.wall_kids.together(s)
        if kids:
            day = self.hub.policy.now().date().isoformat()
            return {"title": "Our stars", "open": "kid_stars:", "card": {"rows": [
                {"icon": "🏆" if n >= 5 else "⭐", "name": str(k["name"]).split()[0],
                 "value": f"{n} today" if n else "None yet"}
                for k in kids for n in [self.count_stars(k).get(day, 0)]]}}
        child = self.hub.wall_kids.child(s)
        if child is None:
            return {"line": "For the tablet in a child's room", "card": {}}
        mine, today = self.count_stars(child), self.hub.policy.now().date()
        n = mine.get(today.isoformat(), 0)
        if (tile.get("params") or {}).get("style") == "today":
            return {"title": "My stars", "open": "kid_stars:", "card": {
                "icon": "🏆" if n >= 5 else None, "big": "⭐" * min(n, 10) or "No stars yet",
                "sub": f"{n} star{'s' if n != 1 else ''} today" if n else "Tick something off to get one"}}
        monday = today - timedelta(days=today.weekday())
        days = [monday + timedelta(days=i) for i in range(7)]
        got = [mine.get(d.isoformat(), 0) for d in days]
        return {"title": "My stars", "line": f"{sum(got)} this week", "open": "kid_stars:", "card": {"columns": [
            {"top": "Today" if d == today else d.strftime("%a"), "icon": "⭐" if v else "·",
             "big": str(v) if v else " ", "tone": "accent" if d == today else None}
            for d, v in zip(days, got, strict=True)]}}

    # ------------------------------------------------------------ timer

    def kid_timer(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        t = self._kept_play(s).get("timer") or {}
        until, now = float(t.get("until") or 0), time.time()
        if until > now:
            return {"title": "Timer", "card": {
                "rows": [{"icon": t["icon"], "name": t["name"], "at": iso(until), "value": "Time's up!",
                          "tone": "accent"}],
                "buttons": self._press(s, "Stop", do="stop")}}
        buttons = [b for id_, pic, name, m in TIMERS
                   for b in self._press(s, f"{name}, {m} min", pic, do="timer", id=id_)]
        if until and now - until < TIMER_SAYS_S:
            return {"title": "Timer", "card": {"icon": "🎉", "big": "Time's up!", "tone": "ok", "sub": t["name"],
                                               "choices": True,
                                               "buttons": buttons}}
        return {"title": "Timer", "card": {"choices": True, "buttons": buttons}}

    # ------------------------------------------------------------ quiz

    def _quiz(self, s: Subject) -> dict[str, Any]:
        q = self._kept_play(s).get("quiz") or {}
        little = self.hub.wall_kids.little(s)
        if q.get("ask") and q.get("little") == little:
            return q
        level = int(q.get("level") or 1)
        q = {"level": level, "little": little, "row": int(q.get("row") or 0), "n": int(q.get("n") or 0) + 1,
             "missed": False, "ask": question(little, level, random.Random())}
        self._keep_play(s, quiz=q)
        return q

    def kid_quiz(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        if not self.hub.wall_kids.on(s):
            ask, row, n = question(False, 2, random.Random(3)), 0, 0  # what the page shows a grown-up
        else:
            q = self._quiz(s)
            ask, row, n = q["ask"], q["row"], q["n"]
        streak = f"{row} in a row {'⭐' * min(row, 5)}" if row else None
        return {"title": "Numbers", "line": streak, "card": {
            "big": ask["big"], "sub": ask["sub"], "choices": True,
            "buttons": [b for o in ask["options"] for b in self._press(s, str(o), do="answer", n=n, pick=o)]}}

    def _answer(self, s: Subject, n: Any, pick: Any) -> str:
        q = self._quiz(s)
        if n != q["n"]:
            return "Here is the next one"  # a second tap on the one just answered
        ask, right = q["ask"], pick == q["ask"]["answer"]
        level, row = q["level"], q["row"]
        if not right and not q["missed"]:
            left = [o for o in ask["options"] if o != pick]
            self._keep_play(s, quiz={**q, "missed": True, "row": 0, "ask": {**ask, "options": left}})
            return "Not that one. Try again!"
        if right and not q["missed"]:
            row += 1
            if row % RIGHT_FOR_MORE == 0:
                level = min(TOP_LEVEL, level + 1)
        elif not right:
            level = max(1, level - 1)
        self._keep_play(s, quiz={**q, "ask": None, "level": level, "row": row})
        self._quiz(s)
        return f"Yes! {ask['say']} 🎉" if right else f"{ask['say']}. Here is another one."

    # ------------------------------------------------------------ jokes, facts, moves

    def _card_no(self, s: Subject, deck: str, size: int) -> int:
        d = (self._kept_play(s).get("decks") or {}).get(deck) or {}
        return (self.hub.policy.now().date().toordinal() * 5 + int(d.get("at") or 0)) % size

    def _turn(self, s: Subject, deck: str, tell: bool) -> None:
        decks = dict(self._kept_play(s).get("decks") or {})
        d = decks.get(deck) or {}
        at = int(d.get("at") or 0)
        decks[deck] = {"at": at, "told": self._card_no(s, deck, len(JOKES))} if tell else {"at": (at + 1) % 10_000}
        self._keep_play(s, decks=decks)

    def kid_joke(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The question first; the answer waits for a press."""
        i = self._card_no(s, "joke", len(JOKES))
        ask, answer = JOKES[i]
        if ((self._kept_play(s).get("decks") or {}).get("joke") or {}).get("told") == i:
            return {"title": ask, "card": {"icon": "😂", "big": answer,
                                           "buttons": self._press(s, "Another", do="next", deck="joke")}}
        return {"title": "Joke", "card": {"text": ask, "buttons": self._press(s, "Tell me!", do="tell", deck="joke")}}

    def kid_fact(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        pic, words = FACTS[self._card_no(s, "fact", len(FACTS))]
        return {"title": "Did you know?", "card": {"text": f"{pic} {words}",
                                                   "buttons": self._press(s, "Another", do="next", deck="fact")}}

    def kid_move(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        pic, words = MOVES[self._card_no(s, "move", len(MOVES))]
        return {"title": "Can you…", "card": {"text": f"{pic} {words}",
                                              "buttons": self._press(s, "I did it!", do="next", deck="move")}}

    # ------------------------------------------------------------ my room, my week

    def my_colors(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The room's lights in a colour. Nothing at all in a room whose lights only do white."""
        home = self.hub.home
        areas = [str(a) for a in [(tile.get("params") or {}).get("area"), *s.areas[:1]] if a][:1]
        ids = sorted(eid for eid, st in home.states.items()
                     if eid.startswith("light.") and home.entity_area.get(eid) in areas and home.listed(eid, s)
                     and st.get("state") in ("on", "off")
                     and COLOR_MODES & set((st.get("attributes") or {}).get("supported_color_modes") or []))
        if not ids:
            return {"hide": True, "card": {}}
        buttons = []
        for icon, title, color in COLORS:
            b = self._button(s, title, "steps.run", None, {"label": "My lights", "steps": [  # type: ignore[attr-defined]
                {"action": "light.set", "target": e, "params": {"on": True, "brightness": 60, "color": color}}
                for e in ids]})
            if b:
                buttons.append({k: v for k, v in b.items() if k != "confirm"} | {"icon": icon})
        return {"title": "Light colors", "card": {"choices": True, "buttons": buttons}}

    async def week_events(self, s: Subject) -> dict[date, list[dict[str, Any]]]:
        """What is on for this child, by day. Somebody else's plans stay theirs, a surprise most of all."""
        now = self.hub.policy.now()
        child = self.hub.wall_kids.child(s)
        names = [n for k in self.hub.wall_kids.together(s) or [child or {}]
                 if (n := str(k.get("name") or "").split(" ")[0].lower())]
        if not self.hub.family_board.enabled:
            return {}
        try:
            got = await self._kept("calendar", 300, 3600,  # type: ignore[attr-defined]
                                   lambda: self.hub.family_board.calendar(8, self.hub.config.hub.timezone), "")
        except Exception:  # noqa: BLE001  which days are school days is worth showing without it
            return {}
        out: dict[date, list[dict[str, Any]]] = {}
        for e in got.get("events") or []:
            who = str(e.get("who") or "").lower()
            if who and "everyone" not in who and "family" not in who and not any(n in who for n in names):
                continue
            try:
                at = datetime.fromisoformat(str(e.get("start")).replace("Z", "+00:00"))
            except ValueError:
                continue
            out.setdefault((at.astimezone(now.tzinfo) if at.tzinfo else at).date(), []).append(e)
        return out

    def day_events(self, events: dict[date, list[dict[str, Any]]], day: date) -> list[dict[str, Any]]:
        """That day's events, without the school bus on a day it doesn't come."""
        got = events.get(day, [])
        return got if self.hub.housemode.school_day(day)[0] else [e for e in got if not is_school_bus(e)]

    def day_name(self, day: date) -> str:
        away = (day - self.hub.policy.now().date()).days
        return "Today" if away == 0 else "Tomorrow" if away == 1 else day.strftime("%A")

    def school_row(self, day: date) -> dict[str, Any]:
        school, _ = self.hub.housemode.school_day(day)
        return {"icon": "🎒", "name": "School"} if school else {"icon": "🎈", "name": "No school"}

    def event_row(self, e: dict[str, Any]) -> dict[str, Any]:
        return {"icon": "📅", "name": str(e.get("title") or ""),
                "value": None if e.get("all_day") else self._clock(e.get("start"))}  # type: ignore[attr-defined]

    async def my_week(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The next five days: school or not, and what is on for this child. A day opens (hub/wallpages/kids.py)."""
        events = await self.week_events(s)
        rows: list[dict[str, Any]] = []
        for i in range(WEEK_DAYS):
            day = self.hub.policy.now().date() + timedelta(days=i)
            rows.append({"group": self.day_name(day), **self.school_row(day), "open": f"kid_day:{day.isoformat()}"})
            rows += [self.event_row(e) for e in self.day_events(events, day)[:3]]
        return {"title": "Our week" if self.hub.wall_kids.together(s) else "My week", "card": {"rows": rows}}

    # ------------------------------------------------------------ a press

    def play(self, s: Subject, p: dict[str, Any]) -> str:
        """`kid.play` from a kids' wall tablet, answered in words. What it doesn't know changes nothing."""
        do = p.get("do")
        if do == "answer":
            return self._answer(s, p.get("n"), p.get("pick"))
        if do == "timer":
            t = next((x for x in TIMERS if x[0] == p.get("id")), None)
            if t is None:
                return "Pick one of the timers"
            self._keep_play(s, timer={"icon": t[1], "name": t[2], "until": time.time() + t[3] * 60})
            return f"{t[1]} {t[3]} minutes. Go!"
        if do == "stop":
            self._keep_play(s, timer=None)
            return "Timer stopped"
        deck = str(p.get("deck") or "")
        if deck in ("joke", "fact", "move") and do in ("next", "tell"):
            self._turn(s, deck, do == "tell" and deck == "joke")
            return "Well done! 🎉" if deck == "move" else "😂" if do == "tell" else "Here is another one"
        return "Try another button"
