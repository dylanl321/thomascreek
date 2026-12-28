# The tablet in a child's own room: pages, play and calling

Which tablet is a child's, its rights and its screens over the day are in `wall.md`, "A child's own room". This is what a
child does on it. Code: `hub/wallplay.py`, `hub/wallpages/kids.py`, `hub/wallkids.py`; tests `tests/test_wall_play.py`.

## Pages

| `kid_day` (reads) | `little_day` (doesn't yet) |
|---|---|
| Today: my day, chores, lights, call a grown-up | the same, larger, with what to wear |
| My jobs: chores, stars by day, timer, time to bed | My jobs: chores, today's stars as a row, timer |
| Fun: numbers, joke, fact, something to do | Play: the same with counting |
| My week: five days, weather, meals, games, trip | Outside: weather, what to wear, hours, sun, moon, rain |
| My room: lights, light colors, scenes, music | the same |

`bar: "pictures"` and a page's `icon` (`page_icon` for the first) make the bar of large picture buttons. Bedtime, the
school morning and the night have one page: there is one thing to do then.

A room the children share has `play_day`: today, fun, our jobs, our week, this room. It has no school morning or
getting-ready screen, since those are one child's list. `my_day`, `my_week`, `kid_stars`, `kid_stars:` and `chores` without a
`person` show every child there, by name (`WallKids.together`).

On a day without school the school bus in the calendar ("Morning bus", "Afternoon bus home") is left out of `my_day`,
`my_week` and `kid_day:` (`wallkids.is_school_bus`). Another trip by bus stays.

## Cards

| card | what it does |
|---|---|
| `kid_stars` | one star per step or chore ticked today. `style: "today"` is a row of stars. Opens `kid_stars:`. Kept 21 days |
| `kid_timer` | 2, 5, 20 or 30 minutes (`TIMERS`); a row counting down to `at`, then "Time's up!" for three minutes |
| `kid_quiz` | counting, or sums and times tables. Five right in a row is a level up, two misses on one question a level down |
| `kid_joke`, `kid_fact`, `kid_move` | fixed lists in `wallplay.py`, nothing from outside |
| `my_colors` | the room's lights in a color; no tile where the lights only do white |
| `my_week` | school or not, and this child's own events. A day opens `kid_day:<date>` |
| `call_grownup` | `reasons: true` gives four buttons (come, sick, bad dream, thirsty) |

A press on the play cards is `POST /v1/actions` `{"action": "kid.play", "params": {...}}` as sent with the button. Only a
child's own tablet may. The answer's `message` is what to show, `celebrate: true` asks for confetti. It changes nothing in
the house and is not in the activity log. Quiz: only the open question, the level and the present row of right answers are
kept (kv `wall.kid_play`), nothing about mistakes.

`grownup.call` takes `why` (`help, ill, dream, drink`). The notice on the grown-ups' phones has "On my way" and
"In 5 minutes" in the inbox; the one pressed shows on the tablet with that person's name, until five minutes after the call.

## For the app

A card may carry `choices: true`: its `buttons` are the point of the card, drawn as large picture buttons (`icon` over
`title`, at least 72 dp high) that share the width, in two rows from six on. Without it, and in older apps, they are the usual
buttons. Every button here may have an `icon`.

## Adding something

- A tile is off a child's tablet until it is in `CHILD_TILES` (`hub/wallscreens.py`); a test fails until it is there or in
  `CHILD_NOT`. A subpage is refused until its module names the kind in `CHILDREN`.
- Before allowing one: it shows this child's room and plans only, no camera, lock, other room or somebody else's event, and
  nothing on it needs a grown-up to be there.
