# The family's pages on the wall tablets

Calendar, chores, dinner, shopping, kitchen timers and notes, opened from their tiles through `GET /v1/wall/page`
(`docs/wall.md`, "Subpages"). The pages are in `hub/wallfamily.py`, offered by `hub/wallpages/family.py`; timers are in
`hub/walltimers.py` and notes in `hub/wallnotes.py`.

| Ref | Page |
|---|---|
| `family:` | Tabs `today`, `calendar`, `chores`, `food`, `notes` |
| `calendar:` | Seven days, or one day with a column per person |
| `event:<id>` | One event: when, who, where, the weather that day |
| `person:<id>` | One person's chores and days ahead |
| `meals:` | The week's dinners |
| `recipe:<slug>` | Ingredients and steps, with a button for each time a step names |
| `shopping:` | The list, with what was ticked at the end |
| `timers:` | Kitchen timers |
| `notes:` | The note board, the only one of these a child's tablet opens |

Anyone in the house can read a wall tablet. The pages show only what the family board and the shared tiles already
show. **An event's own notes never leave the hub**, and a trip hidden from the children is left out on every tablet.

## Beside the sections

Every page is ordinary sections, so an app without the drawings below still shows it all. The same things also come as
data under `family`, for the app's own drawing. The app shows little at once (today only, five dinners, one step of a
recipe) and keeps the rest a tap away; what is left out there is still in the body.

- `today`: `{events[], line, dinner{title, line, image, open, start}, dinner_line, notes[]}`. `events` are the ones still to
  come, timed ones first. `start` ("Start at 5:15 pm") is there while beginning is still ahead, from the recipe's own time
  and the house's dinner time. `line` and `dinner_line` say why there is nothing.

- `calendar`: `{view: week|day, from_hour, to_hour, now_min, previous, next, views, days[]}`. A day is `{date, name,
  short, number, today, range, all_day[], events[]}`, an event `{id, ref, title, time, from_min, to_min, until, who[{name,
  color}], color, place, done, lane, lanes}`. Minutes count from midnight; events at the same time share the width as
  `lane` of `lanes`. One day also has `columns[{name, color, events[]}]`, a column for each person who has something on,
  with their own lanes. `previous`, `next` and `range` go back as `?range=` (`week:<date>`, `day:<date>`), up to 28 days
  ahead. One day also has `week[{name, short, number, today, on, range}]`, the seven days it lies among.
- `chores`: `[{id, name, color, line, items[], open}]`, one for each child, `open` being that child's page; `items` are rows with a `tick`, as in the sections.
- `person`: `{name, color, chores, days[], line}`, with only the days that have something on.
- `meals`: `{days[{name, short, number, today, meals[{title, line, image, open}]}], ideas[{title, open}]}`: seven evenings,
  planned or not, dinner first.
- `shopping`: `{lists[{id, name}], shown[{name, line, items[]}]}`.
- `timers`: `{running[], quick_min[]}`, the timers as `GET /v1/wall/now` tells them.
- `recipe`: `{image, ingredients[], steps[{text, timers[{title, action, target, params}]}], add}`.
- `notes`: `{items[], writers[], colors[], until[]}`.

## Timers

Actions `timer.start` (`params.seconds`, `params.title`), `timer.more`, `timer.pause`, `timer.stop`, with the timer's id
as the target. 10 seconds to 12 hours, eight at once. They live on the hub, so a restart keeps them, and every grown-up
tablet lists them. A timer rings for 5 minutes. `GET /v1/wall/now` carries `timers[{id, title, state: running | paused |
ringing, left_s, total_s, at, here}]` while there are any; `here` marks the tablet that started it, the one that makes
the sound. No phone is told.

## Notes

`GET /v1/wall/notes`, `POST /v1/wall/notes {text?, ink?, color?, person?, until?}`, `POST /v1/wall/notes/{id} {up}`.

- A note is typed, drawn, or both. `ink` is a list of strokes `[x, y, x, y, …]` on a sheet of 1000 x 750, at most 300
  strokes and 12000 numbers. Text is up to 280 characters. 24 notes fit on the wall.
- `until` is `tonight`, `week` or `stay`.
- A shared tablet picks who signs; a person's own device signs as that person. A child takes down only their own notes.
- A note taken down can go back up for a day. The activity log says that a note was left, never what it says.

## Changes

`timers:` and `notes:` are announced with a `wall_page` event; the other pages are read again after a tap and every
`refresh_s`. New tiles: `timers` and `notes`.
