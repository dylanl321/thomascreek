# Wall tablets: the screensaver

Hub: `hub/wallidle.py` (by the hour), `wallscreens.compose_idle` (the ready-made looks), `hub/wallglance.py` (the glance
line). App: `Screensaver.kt`. What a tile or a line opens is `open`, as in `wall.md`, "Subpages". Everything here is
optional: an app that doesn't know it goes on as before.

## What a person chooses (saved on a screen's `idle`, set on the Wall tablets page)

| key | |
|---|---|
| `style` | `clock` big clock · `scene` clock in the sky, the lowest quarter left clear for the picture · `photo` everything low · `dashboard` · `day` the day in cards (below) · `blank` |
| `shows`, `face` | what is on it; the clock: `digital, bold, stacked, analog, words, ring, arc` (an app that doesn't know a face draws `digital`) |
| `through_day` | `true`: the hub picks what is on it for the hour (morning, day, evening) and the look stays |
| `at_night` | `clock` (default for a ready-made look): a dim clock · `same`: as by day · `dark`: nothing |
| `background` | any background. `{"kind": "house"}` is the house by the creek |

## What the tablet gets

`idle` as before (`after_s, dim, layout, background`), arranged for this hour, plus:

```json
"night": {"from": "22:00", "to": "06:30", "brightness": 0.05, "dim": 0.0,
          "background": {"kind": "color", "colors": ["#000000"]}, "layout": [ ...tiles... ]}
```

- In that window the screensaver is `night`, else `idle` itself. The hours are the screen's own `night`, else the
  house's quiet hours. No `night`: the day's look all night. An empty `layout` is a dark screen.
- A tile with `params.near: true` shows only while somebody stands there, or on a tablet without a proximity sensor
  after the first touch.
- `house` arrives as `{"kind": "photo", "images": ["/v1/wall/scenes/<name>.<version>.webp"]}`: one picture for each
  season (Christmas in December) and light (dawn, day, dusk, night, by the forecast's sun), wide and tall. An album
  with no photos in it yet arrives as `sky`.
- When the hour changes what a tablet should show, `wall_screen` and `wall_data` say so. The hub notices it when that
  tablet asks for `/v1/wall/now` or its tiles, so within 15 s.

## The house

`{"kind": "house"}` is the family's own house in 3D when its pictures are in the data folder, else the drawn seasons.
Nothing is worked out in 3D on the tablet. Every light was drawn beforehand as a picture of its own (`tools/`), and light
adds up: laid over each other (blend mode *screen*), each in its colour and as strong as the lamp is, they are the room now.

- **Outside**: the hub puts it together into one picture, `/v1/wall/house/far-….webp`, by the real sun, the clouds, the
  windows of rooms with a light on, and the lights along the roof. An older app shows it as any photo.
- **`GET /v1/wall/house`** is for apps that play the walk in:

```json
{"hello": "Good evening", "arrive": true, "again_s": 900, "empty_s": 600,
 "outside": {"picture": "…/far-….webp", "closer": {"picture": "…/near0-….webp", "at": [0.62, 0.56], "times": 5}},
 "room": {"id": "kitchen", "name": "Kitchen", "picture": "…/room-kitchen-….webp", "open": "map:kitchen",
          "lamps": [{"id": "dining_pendant", "name": "…", "at": [[0.64, 0.4]], "level": 0.6, "color": "#ffd29a",
                     "picture": "…/lamp-kitchen-….webp", "switch": ["light.…"]}]},
 "line": {"icon": "…", "name": "…"}}
```

- `closer` is the same view through a lens `times` as long, its middle at `at`. A room with no window on this side goes in
  by the front door. `line` is the first row of `glance`. No `outside`: only the room is shown.
- `arrive: false` (the screen's night, else the quiet hours): no show. The app plays one at most every `again_s`, when
  its proximity sensor or `wall_arrive` says somebody came, and never over a doorbell. Two minutes with nobody: back out.
- `wall_arrive` goes only to the tablet in the room where something moved after `empty_s` of nothing, by the house's
  motion sensors. `wall_house` says a lamp changed: read it again. No camera is used.
- A press on a lamp sends `light.set` for each of its `switch`; elsewhere on the room it opens `open`.

**Fitted to the house.** A screensaver with this house and the look `scene` has `idle.fit: "house"`, and `outside.shape`
says where things stand in the picture: `trees` (the treetops), `roof`, `foot` (of the walls), `far_bank` and `near_bank`
(of the creek), each a list of heights (0 top to 1) in evenly spaced columns from left to right; `roof` and `foot` are 1
where no house stands. The app then lays the tiles out by them instead of by `layout`: the clock in the gap between the
roofs and a little behind them, `weather` in the sky, `glance` before the trees, the rest in two lines each on the lawn
and the creek. An older app, or pictures without `shape`, use `layout`. `tools/wall_outside.py … --shape` adds it to
pictures already drawn. It is of a real house too: it stays out of this repository.

**The pictures.** The rooms are in this repository (`hub/wall_house/<room>`), drawn from `ios/Rooms` by
`tools/wall_house.py`. The outside is a real house, so it is not: `tools/wall_outside.py` draws it from the private model,
and the folder it writes goes to `wall_house/outside/` in the hub's data folder. It shows without a restart.

## A tile with nothing to say

On the screensaver (`bare`) it is sent with `hide`, so "Nothing planned this week" doesn't lie across the picture. In a box on
a page it still says so.

## `glance`

A card with up to three `rows`, the most pressing first: out of the door on a school morning (and what to put on), the
next event within two hours, rain on its way, a finished machine, a bedtime coming up, dinner, a holiday within a week,
today's or tomorrow's weather. `hide` when there is nothing. The app shows them as lines.

## The day

The kitchen's look, `style: "day"` (app 0.9.13; an older app gets `scene` with `through_day`): the clock and the weather in the
sky, and the tile `day_board` with a greeting and up to four cards. The hub picks the cards by the hour (`hub/wallday.py`):

| from | cards |
|---|---|
| 4 am, "Good morning" | one for each child (school or not, what is on for them, jobs), "Also today" for everybody else, dinner. The line says when to be out of the door, or why there is no school |
| 11 am, "Good afternoon" | the same with only what is still to come. The line is the next event |
| 4 pm, "Good evening" | dinner and when to start, "Tonight", "Bedtime", "Tomorrow". Dinner goes an hour after dinner time |

```json
"board": {"part": "evening", "title": "Good evening", "line": "Dinner at 6:15 pm", "cards": [
  {"kind": "dinner", "icon": "🍽️", "color": "#F2994A", "title": "Dinner", "line": "Chili", "image": "/v1/meals/image/r1",
   "rows": [{"time": null, "name": "Start at 5:15 pm"}]},
  {"kind": "person", "color": "#7FD6A4", "title": "Sam", "line": "🎒 School",
   "rows": [{"time": "4 pm", "name": "Swim lesson"}]}]}
```

`kind` is `person, plans, dinner, bed, tomorrow`. A card without an `icon` is about a person: the app draws their face in `color`. A
row may have `who[{name, color}]`. A calendar or recipe list that doesn't answer leaves its part out. On a day without
school the bus and getting up are left out everywhere (the calendar repeats them), and where the house has set a bedtime the calendar's own
isn't said beside it. A child's or guest's
device gets `hide`. The night is a dim clock as ever.

## Ending it

Where the day is on the screensaver (`day_board`) every press gives the first page: the cards are for reading. A walk in is
short there: after 14 seconds the day is back, unless a lamp in the room was pressed.


A finger ends it, on the way up: on something with `open` that opens over the first page, anywhere else the first page
shows. The same touch never presses what lies underneath. Somebody near only makes it brighter.

From the garden a lit window and the lights along the roof fade as the sun climbs, to about a third and an eighth of
their strength: seen, but not brighter than the day.

## Another hour, for a test

An admin's own device (never a tablet on the wall) can look at a screen as it is at another hour: `--13` or `--1330`
after the screen's id, in `/screen`, `/data` and `/house`. On the test tablet: `--es screen basement--13`. The look, the
light, the words and the night follow that hour; the lamps, the weather and the tiles are the real ones of now. The
house's mode and every other tablet stay as they are. An hour in the night sends a night that lasts all day.

## The pictures

`tools/wall_scenes.py` draws them (needs `cairosvg`, which the hub does not). A changed picture gets a new address.
