# Wall tablet screens: the contract (Dec 23 2026)

Mirror of the shared design contract. Keep the two in step.

Owner of the format and the app: thread "Build our own wall tablet app". Looks (themes, layouts): thread "Design the
wall tablet screens". Hub code: `server/hub/wallscreens.py`, routes `server/hub/routes/wall.py` (hub repo).
The tablet app is native Kotlin/Compose (no web view). It draws exactly what this body says.

## What the tablet reads

`GET /v1/wall/screen` (bearer of a device given to a "Shared tablet" person; ETag, 304 when unchanged)

The app adds `?app=<its version>`: the hub keeps it, shows it on the Wall tablets page and sends only what that version
draws.

```json
{
  "screen": {
    "id": "kitchen", "name": "Kitchen", "room": "kitchen", "theme": "creek",
    "layout": [{"tile": "clock", "x": 0, "y": 1, "w": 3, "h": 2, "params": {}, "access": "full"}],
    "idle": {"after_s": 90, "dim": 0.35, "layout": [ ...tiles... ]},
    "night": {"from": "22:00", "to": "06:30", "brightness": 0.15},
    "links": [{"id": "steam_shower", "name": "Steam shower"}]
  },
  "theme": { ...see Theme... },
  "grid": {"cols": 12, "rows": 8},
  "tiles": {"clock": {"label": "Clock"}, "...": {}},
  "picked": {"screen": "family_day", "why": "School morning", "by": "rules|ai|moments"},
  "house_mode": {"id": "morning_rush", "name": "Morning rush", "...": "..."},
  "light": {"color": "#FFAA00", "level": 0.5, "pulse": true},
  "sleep": {"on": true, "from": "22:00", "to": "06:30", "wake_s": 10, "set": true},
  "rev": "3f2a9c01d4e5b6a7"
}
```

`picked`, `house_mode` and `light` are optional. House mode (`hub.housemode.wall_for`) picks the screen for the moment
(rules first, then AI once per mode change, among saved screens by name and tiles); a saved screen with id
`family_day`, `dinner`, `wind_down`, `night`, `away` or `guests` is what its rules look for. `light` is the tablet's own
RGB strip, never a house light.

```
```

When an admin saves a screen or theme, `/v1/events` sends `{"type":"wall_screen","data":{"id":..}}` and the tablet
asks again with `If-None-Match`. It also asks again on every `house_mode` event, since the mode can swap the screen.

## Hours with the screen off

`sleep` (`hub/wallsleep.py`, app 0.9.7) is one setting per tablet, whichever screen is up. While `on`, the screen is off from
`from` to `to`, by the tablet's own clock in the house's time zone, so a hub that is away changes nothing. A touch lights it and
does nothing else; `wake_s` after the last touch it is off again. The doorbell lights it, and so does a kitchen timer started
on that tablet; movement and somebody walking past don't. The tablet's edge light is off with it. Without a screen from the hub (just started, not joined) the
tablet stays lit, so it never stands dark in the day.

A tablet in a bedroom, or in a child's room, starts with 10 PM to 6:30 AM; every other one stays on until somebody chooses. It is
set on the Wall tablets page and, where `set` is true, on the tablet: the moon on the bottom bar opens the page `sleep:`, whose
controls send the action `wall.sleep` with one of `on, from, to, wake_s`. It changes only the tablet it is sent from. A child's
tablet can't. A change sends `wall_screen` and `wall_page`.

A screen may have `bed_scene: {ends_with, after_min, to}` (the basement: a scene ending in "Sleep", 15 minutes, 06:30). Once
such a scene of the screen's floor ran between 8 PM and 5 AM, `sleep` has the rest of that night, lit 60 s after a touch,
unless the tablet has hours of its own. And `activities` takes `{"when": "steam", "screen": …}`: the steam shower is on.

## A child's own room: the kids' version

The same app and the same calls (`hub/wallkids.py`). A wall tablet whose room is called after a child, or was
picked for one on the Wall tablets page, acts as that child in that room only: `role` child, no locks, garage, cameras,
steam, whole-house lights or other rooms, and nothing a parent granted the child elsewhere. Two children in one room get the stricter one's bedtime. A
room called after the kids (a playroom, "Kids Living Room"), or given to "All the kids together", is for every child: its day
screen is `play_day`, which names each child, and it goes to `kid_night` with the first of them. The Wall tablets page says who each tablet is for and can choose otherwise ("Who it is for", kv `wall.kid_rooms`).

Its screens carry `kids: true` in the store, are never offered to a shared room, and ignore the house's moments. The
child's own bedtime and the school morning pick one: `kid_morning`, `kid_day` (or `little_day` for a little one, whose
words are a fifth larger), `kid_bedtime` in the wind-down, `kid_night` until the wake-up time. A screen saved for the
room or assigned to the tablet replaces the day one. A change sends `wall_screen`; `?id=` never gets around bedtime.

Cards for it: `my_day`, `wear`, `my_lights` (`area`), `sleep`, `call_grownup` (action `grownup.call`: a time-sensitive
push to the grown-ups, once per five minutes and tablet). `chores` takes `person: "me"`, `countdown` takes
`target: "my_bedtime"`. A child's tablet ticks only that child's steps and chores. The pages a child plays and reads on,
the answers to a call and `choices` are in `wall-kids.md`.
From bedtime to the wake-up time `/v1/wall/now` sends it nothing but a hazard's light (leak, smoke, gas).

## Screen (what a design saves)

`PUT /v1/wall/screens/{id}` (admin) with:

| key | rule |
|---|---|
| `name` | up to 60 characters |
| `room` | Home Assistant area id or null; a tablet without an assigned screen gets the screen for its room |
| `theme` | a theme id |
| `layout` | 1 to 24 tiles on a **12 x 8 grid** (landscape). Each `{tile, x, y, w, h, params?, source?}`; x 0-11, y 0-7, w/h at least 1, inside the grid, **no overlaps**. Empty cells show the theme background. |
| `idle` | optional `{after_s 15-3600, dim 0-0.9, layout}`: shown after that long without a touch; a tap or motion wakes the main layout. Also `background`, and `style`, `shows`, `face`: the Wall tablets page's own notes, from which the hub arranges the layout when none is sent (`compose_idle`); they are not sent to the tablet |
| `page_name`, `pages` | optional: the first page's name, and up to eight more, `[{name, layout, background?}]`, each on the same grid. The tablet swipes between them and goes back to the first with the screensaver. |
| `bar` | optional `"pictures"`: the pages as large picture buttons along the bottom instead of names, for children |
| `background` | optional, what lies behind the tiles (see Backgrounds); without one the theme's own |
| `moments` | optional `{house mode id: screen id}`, e.g. `{"morning_rush":"family_day","dinner":"dinner_time"}`: while the house is in that mode the tablet shows that screen instead (body then carries `moment` and `home_screen`). House mode (rules + AI) decides the moment. A screen that names itself for a mode, or for every mode with `"*"`, stays up through it, whatever the rules or the AI say (the basement). The kitchen names itself for `"*"`: a press there always finds its overview. A moment screen without `pages` of its own keeps the tablet's, so Cook is still in the bar at dinner. The `dinner` starter is the main page with dinner and the chores under the clock; the house stays where it is. The `family_day` starter is the clock, the time left until the door, and both children's get-ready lists. |
| `moment_pages` | optional `{house mode id: screen id}`: in that mode the other screen's first page comes right after this one's own, under its `page_name` (the kitchen: `morning_rush` gives "Get ready", the school lists). The tablet only sees one page more. |
| `links` | optional, up to four screen ids this screen opens (a pill on the top strip; Back or the idle time returns). A tablet may open those with `?id=`, no others. Left out on a saved starter, the starter's links stay. |
| `activities` | optional, up to six, the most important first: `{when: "playing", player, screen}` or `{when: "console", console, screen}`. That screen shows while it goes on in the room, before any house moment (`hub/wallactivity.py`). Left out on a saved starter, the starter's stay. |
| `night` | optional `{from "HH:MM", to "HH:MM", brightness 0.01-1}`: screen brightness and the theme's night colors in that window |

A bad screen is refused with one plain line saying which tile and why.

## Backgrounds

On a screen, a page or the screensaver (a page or screensaver without one shows the first page's):
`{"kind": "gradient", "colors": ["#0b1430", "#27406b"], "angle": 180, "motion": "snow", "dim": 0, "blur": 0, "glass": 0.6}`

- `kind`: `color` (one colour), `gradient` (2 to 4, `angle` 0-360 as in CSS), `sky` (the app draws it from the time of day
  and `/v1/home`'s weather), `photo`, `album` (`every_s` 5-3600).
- `photos`: ids of the family's pictures (`hub/wallphotos.py`, added on the Wall tablets page). The tablet gets `images`
  instead: paths under `/v1/wall/photos/`. An album with none chosen is every picture.
- `motion`: `none, weather, snow, rain, stars, leaves, bubbles, fireflies`. `dim` 0-0.9, `blur` 0-25 (made once on the
  picture, never per frame), `glass` 0-1: how solid the tiles are over it.
- **The weather behind the tiles.** `sky` with `motion: weather` is the weather outside, moving: `/v1/home` gives
  every screen `weather.sky` (`hub/wallsky.py`), corrected by the radar: `{clouds, rain, snow, fog: 0-1, wind: mph, below zero
  blows to the left, thunder: bool, moon: degrees past the new moon}`. The app draws what it says and decides nothing. The
  kitchen, basement, master and default starters have it behind every page; one of them saved before it had a sky gets it
  too, and `background: null` on a saved one is plain on purpose. Behind tiles it is sent from app 0.8.0 on: earlier ones
  painted the whole wall again for every drop.

## Tiles (fixed set)

`params.bare: true` on any tile leaves its box out. `clock` takes `face`: `digital, bold, stacked, analog, words`.

`params` is free-form per tile (up to 2 KB), e.g. `style` (hero/line/dots/list/one_big), `scenes`, `area`/`areas`,
`player`, `volume`, `scope`, `dim`. Unknown params are ignored by the app.

`summary, rooms_bar, clock, weather, room, scenes, people, doors, cameras, now_playing, today, dinner, chores, alerts,
tree, energy, ask, steam, countdown, media, floor, coming_up, plans, dinners, week, day_board`

- `floor` (app 0.9.0): a floor of the house to touch, from `/v1/wall/map` and `/now`: the main page of the kitchen, basement,
  master and default starters. The app draws it; the body fills nothing.
- `coming_up` (app 0.9.0): one card row, or `hide`: a timer, a warning, a door left open, dinner within the hour, an event
  within an hour and a half, in that order.
- `plans`, `dinners`, `week` (app 0.9.13, `hub/wallday.py`): the kitchen's overview beside `floor`: what is still to come today
  and the children's jobs, tonight's dinner and the next ones, the next seven days. Each has `open` (`family:`, `meals:`,
  `calendar:`), rows in `card`, and under `family` the same parts as the family's pages (`wall-family.md`): `today` and
  `chores`; `today.dinner` and `meals`; `calendar`. When today is done `plans` is titled "Tomorrow" and has tomorrow's. `week` leaves out
  getting up, the bus, bedtimes and what is over today: the calendar behind it has them.
- `day_board` (app 0.9.13): the day on the screensaver, see `wall-idle.md`, "The day".
- `clock` with `params.line: "weather"` has the weather in the line under the time, and `scenes` with `bare` shows only
  the scenes named in `params.scenes`, as words.
- A starter's `before` is its main page for an app older than 0.9.0, `before_day` for one older than 0.9.13. It never reaches a tablet, and a screen somebody saved
  is sent as they saved it.

- `summary`: the hub's one-line house sentence (the phone's Now line). A tap opens the house in 3D (`map:`).
- `rooms_bar`: room chips with a short state; a tap opens that room's panel.

- `room`: `params.area` (HA area id): lights, climate and scenes of one room.
  Scenes that hold the steam shower are left out on a wall tablet and refused there (403); a switch Home Assistant files as
  a device's own setting is in no room unless the person starred it.
- `alerts`: a full-width strip; house mode, the doorbell and safety items take it over. Put it at the top row.
- Every tile comes back with `access`, from the caller's own rights. Dylan chose **full control** on the wall tablets
  (Dec 23 2026): our wall app (enrolled with `platform: "android-wall"`, given to a "Shared tablet" person, calling
  from home) gets locks, garage and cameras, so its tiles are all `full`. Any other device with that role (an iPad, a
  wall tablet away from home) gets `doors` as `look` (state only) and `cameras` as `doorbell` (doorbell picture while
  it rings). The app draws all three; designs need no special look-only variant.
- A child-like caller never gets `doors`, `cameras`, `energy`, `steam` or the cards that run the house
  (only what `CHILD_TILES` names, so a new tile stays off until somebody decides); their cells stay empty.
- Tiles read the hub's existing bodies: `/v1/home`, `/v1/family/presence`, weather, `/v1/dinner`, `/v1/tree`.
  `source` is optional and only for a tile that needs a different list.

## What the hub's own tiles show

`GET /v1/wall/data?id=` answers `{"tiles": {"<tile>@<x>,<y>": {...}}}` for the screen the tablet shows (every
page and the screensaver). A tile with `data` (the same kind in the same place on two pages, set up
differently) is found at that key instead. Read it on a new screen, about every 30 s, and on the `wall_data` event. Every tile may carry `line`, the
plain words to show when there is nothing else (one that fails never takes the others down). A tile that takes longer than
0.7 s answers with what it last showed that caller, at most ten minutes old, and is up to date at the next read. A tile with nothing kept yet is
left out after 1 s (draw "reading"); `wall_data` on the events stream says when it is there. The steam
shower, countdowns, chores and the shopping list are always read first, and what a TV plays is always this second's.

| tile | body | presses |
|---|---|---|
| `steam` | `available, on, temp, target, ends_at, lengths_min, temp_range, start_temp, can_start, can_ask, asking` | `POST /v1/wall/steam` `{on: true, minutes, temp}` after a press and hold; `{on: false}` |
| `countdown` | `title, at, warn_min, alert_min` (`params.target`: `school_bus`, `first_kid_bedtime` or `my_bedtime`) | |
| `chores` | `title, items[{id, title, done, kind, person, who, list, locked, waiting}]` | `POST /v1/wall/tick` with the item's `kind, id, person, list` and `done`; a chore can't be unticked |
| `cameras` | `style, lead, cameras[{id, name, online, snapshot_url, frame_url, every_s, active, seen}]` | see Cameras |
| `tree` | `available, on, brightness, vibe, vibes[{id, name}]` | the phone's `/v1/tree/power`, `/v1/tree/vibe` |
| `energy` | `watts` (whole house, or null), `rows[{name, watts}]` | |
| `media` | `title, media{now, items[]}` | see Watch |
| `ask` | `ready, chips[text], voice` | the phone's `POST /v1/assistant`; with `voice` a microphone button (below) |

### Cards

Every other tile the hub fills (`hub/wallcards.py`, `CARDS`) is a card: `{title, line?, hide?, card}`. The tablet draws the
card and doesn't know what it is about, so **a new kind of tile is a function on the hub and no app build**. A card has any
of `icon, art, big, sub, tone, progress` · `text` · `columns[{top, icon, art, big, sub, tone}]` ·
`rows[{group, icon, name, value, sub, tone, at, progress, done, tick, buttons}]` · `buttons[{title, action, target, params, confirm}]` (`confirm`: the first tap only shows these words; a second one within a few seconds sends it)
(sent to `POST /v1/actions` as they stand) · `images[path], every_s` · `loop{ms, hold_ms, views[{name, frames[path]}]}`. `art` names one of the app's own moving weather pictures (`hub/weather.py` `art`; the app's `assets/weather`), drawn in place of `icon`; an app without that picture draws the `icon`. `/v1/home` `weather.art` is the same.
`tone` is `ok, warn, alert, accent`; `at` counts down;
`tick` goes back to `POST /v1/wall/tick` with `done`; `hide: true` draws nothing at all.

`radar, rain, outside, hourly, forecast, warnings, wear, sun, moon, outlook, calendar, meals, shopping, appliances, ovens, printer, thermostats, house_3d, lights_on, goodnight, open_things, heads_up,
bins, trips, days_until, games, bedtimes, house_mode, activity, systems, room_temps, fridge, batteries, question, note, photo,
my_day, my_lights, sleep, call_grownup`

- `goodnight` is one button that asks for a second tap: lights off outside the children's rooms and doors locked, or the
  hub's `goodnight_mode` where one is set. It never closes the garage; with nothing left to do it names one left open.
- `music` with a `player` stays with that speaker; without one it shows what plays elsewhere while its own is quiet.
- `loop` is pictures played as a film: one every `ms`, the last held `hold_ms`, and a tap shows the next of its `views`. An
  app that can't play one shows `images`, the newest picture. Each picture's address holds its time and never changes.
- **Radar** (`hub/wallradar.py`): `GET /v1/wall/radar/{near|region}/{UTC time}/{w}x{h}.jpg`, the Weather page's radar over a
  U.S. Geological Survey map with the house in the middle, made to the tile's size. 404 when that scan has passed (a loop
  leaves it out). Never for a child-like caller, whose Weather page has no radar either. While a
  wall tablet is in use the hub makes these pictures as each scan arrives, for every radar tile on the wall screens.
- Settings: `radar.view` (near, region), `hourly.step` (1, 2), `shopping.list`, `days_until.title/date/yearly/icon`, `note.text`,
  `photo.photos/every_s`, and `title` on any card.
- `heads_up` is hidden unless there is a weather warning or watch, a door, garage or oven left open, or bins tonight.
- A trip kept from the children never shows on a wall. `activity` is words only, and only what the children are told too.
- An app older than 0.3.0 gets its screens without cards and pages.

### Subpages

One thing in full (a lamp, a day, a recipe), opened over the page from a tile (app 0.7.0; older ones ignore all of this).

- What opens is a **ref**, `kind:id`: `device:light.kitchen`, `weather:days`, `page:1` (that page of the screen), `screen:<id>`
  (one of its `links`). The hub sends it as `open` on a tile of a layout, a tile's body in `/v1/wall/data` (wins), a card's
  row, column or button, and only when the caller may open it. Without `open` nothing opens. A button with `open` needs no `action`.
  What the app lists itself from `/v1/home` (rooms, lamps) it opens as `room:<id>` and `device:<id>`, when that kind is in the
  screen body's `opens`.
- `GET /v1/wall/page?ref=&tab=&range=` answers `{ref, title, sub?, icon?, refresh_s, hold_s, tabs?[{id, title}], tab?, sections[]}`.
  `wall_page` on the events stream, `{"ref"}`, says to read it again. `hold_s` (up to 1800) keeps it open that long without a
  touch; otherwise it closes after two minutes.
- A section is `{title?, line?, side?}` and one of: `card` (as above, nothing cut off) · `controls[{id, kind: toggle|slider|
  stepper|choice, title, value, sub?, available?, min?, max?, step?, unit?, options?[{id, title}], action, target?, param,
  params?, confirm?}]` (a press sends `POST /v1/actions` with `params[param]` set to the new value; a slider when it is let go) · `chart`
  · `picture{path, w, h, caption?}`, a hub path the tablet can zoom. `side: true` goes to a second column where there is room.
- `chart`: `{unit?, from, to, min?, max?, series[{name, tone?, kind: line|step|bars|band, dash?, points[[t, value]]}],
  spans?[{name, items[[from, to, label, tone]]}], marks?[{at, label}], stats?[{name, value}], ranges?[{id, title}], range?, line?}`.
  Times are epoch seconds, a `band` has `[t, low, high]`, a null value is a gap, at most 300 points a series.
- A new kind is a file in `hub/wallpages/` with `pages(hub)`, and `wallpages.check(body)` in its tests. No app build. A child's
  tablet opens only the kinds the file names in `CHILDREN`.

**Watch.** Films and shows, played on the room's TV (Dylan, Dec 23 2026: "press a show and have it play on the projector. Via
Apple TV"). `params.player` is that TV's media player in Home Assistant (or the TV's own name), `params.name` what the room
calls it ("Projector"); without `player` it is the only TV in the tablet's room. Only sent to app 0.4.0 and newer. What is
offered is that TV's own Home for whoever it plays for (its Continue watching, its rows, a child's level when the TV is a
kids' one or a child is picked on it), and never the provider's grown-up section. Which TV comes from the tile, never the call.
`params.style: "now"` shows only what is on and its buttons (sent back as `style`), for a page that is up while something plays.

- An item is `{id, title, line?, poster_url?, progress?, play?}`: `id` opens its page; `play` (an episode in Continue
  watching) starts at once.
- `now` is `{name, tv, ready, state, line, title?, poster_url?, position_s?, duration_s?, position_age_s?, buttons[{key,
  title}]}`. `state` is `off, idle, playing, paused, working` (a start under way: `line` says where it is; ask again every
  1 to 2 s) or `failed` (`line` says what to do). Draw only the buttons sent.
- `GET /v1/wall/media`: `{title, now, rows[{id, title, items}]}`. `GET /v1/wall/media/now`: `now`.
- `GET /v1/wall/media/title?ref=<id>`: `{id, kind: movie|series, title, line?, plot?, poster_url?, note?, play?{id, label},
  seasons?[{number, title, episodes[{id, number, title, line?, plot?, progress?}]}], shuffle?{id, label}}`.
- `GET /v1/wall/media/search?q=`: `{q, items[]}`, two letters or more.
- `POST /v1/wall/media/play` `{ref}`: a film's id, an episode's id or a `play` id. Answers at once with `message` and `now`; the
  hub turns the TV on, opens Thomas Creek TV from the Apple TV's list of apps (its link makes tvOS ask first) and hands it
  the title. A start that fails is taken back, so nothing plays later. With `shuffle: true` and the title's `shuffle.id` a
  show plays in a random order, each episode once (specials left out). The TV app gets the order with the title
  (`shuffle {order, seasons}` on the `tv_command`); one that doesn't know it plays the first and then goes on as usual.
- `POST /v1/wall/media/pick` `{skip?, wait?}` ("Pick for me"): `{title, line, items[{…an item, why?, key}], more, pending}`,
  up to 8 titles, each with its reason. The first answer comes at once; when it says `pending`, ask the same again with
  `wait: true` for the model's own picks (up to 6 s). `skip` holds the `key` of what was shown, for others.
- `POST /v1/wall/media/something` ("Put something on"): the hub picks one title from what it chose for that TV's viewer
  and starts it, a show where they stopped. Answers like `play`. It doesn't repeat what it put on lately. While its pick
  starts or plays, `now` has `why` and an `another` button ("Something else"), which picks and starts the next one.
- `POST /v1/wall/media/press` `{key, position_s?, track?}`: a key from `now.buttons` or `now.pad`, `seek` with `position_s`, or
  `track` with an id from `now.audio` or `now.subtitles`. The answer's `now` already shows what the press changed.
- The rest of the remote, in `now`, each only when it works right now: `seek: true` (the timeline can be dragged), `next
  {id, title}` (with a `next` button), `audio[]` and `subtitles[]` `{id, name, detail?, on}` (from a TV app that lists its
  tracks), `pad[{key, title}]` (the arrows, OK, Back and Home of the TV's own remote, also for other apps). The skip buttons
  are `skip_back` (10 s) and `skip_forward` (30 s). A TV app that says it is paused gets one `play` or `pause` button and `state: paused`.
- The projector itself (`hub/projector.py`, PJLink, its address and password on the admin page): a tile whose `params.name`
  says "projector" gets `now.projector` (`on, off, warming, cooling`), a line that says when it and the TV disagree, and a
  `power_on` or `power_off` button then. HDMI-CEC keeps switching it; the hub steps in 20 s after a start when it is still
  off, and 45 s after a turn-off here when it is still on and shows the Apple TV's input.

**Cameras.** `params.cameras` lists camera ids or names, in order; without it the doors come first and cameras without a
picture last. `params.style` is `grid` (default), `one_big` (the `lead` large, the rest beside it) or `single` (only the
`lead`; a tile of up to 6 cells is always this). A tile shows 6 cameras, one that fills the screen 12. `lead` is the
camera with the newest visit (person, package, animal) while it lasts, else the first; a grid keeps its order. `seen` is
the last thing in plain words ("Someone, 4 min ago"). `every_s` is how often a picture is worth asking for: 10, or 2
while something is happening; a tablet asks less when idle and not at all for a page nobody sees. A visit sends
`wall_data`, at most every 5 s.

- `GET /v1/wall/cameras/{id}/frame.jpg?h=<pixels>`: the latest picture at the size of the tile (steps of 180 to 1080, never
  more than the camera has), shared between tablets for 0.8 s. 404 while the camera sends no picture.
- `GET /v1/wall/cameras/{id}`: an opened camera: the row above plus `live_url` (HLS, or null: use pictures every
  `every_s`) and `recent[{id, what, at, thumb_url, clip_url}]`.
- `GET /v1/wall/cameras/{id}/clips/{event}`: a `clip_url` from `recent`, passed on as it is written, so it starts before
  all of it has arrived. 404 when it is gone or is another camera's.
- Live video is one camera, opened by hand, and stops when it is closed. It is the camera's small stream when
  go2rtc has one under the camera's name with `_sub` added, else the full one.

**Steam shower.** 10, 15, 20 or 30 minutes at 100 to 115 F, and never without an end: the hub stores the switch-off
before it starts the heat, tries every half minute until Home Assistant answers, survives a restart, and runs the blower
afterwards. Anyone may
stop it. A start from a wall tablet only asks: every grown-up's phone gets Approve and Not now, the ask lasts five
minutes, a "Not now" holds for five more, and the wall itself can't answer it. The room's own switches can't turn it on
from a wall either: a small child can stand there (Dec 23 2026).

**Speaking to Ask.** `voice` is true while the hub's speech service answers; only then does the tablet show a microphone.
It records only after a tap, until the speaker stops, "Done", or 20 seconds, and sends the sound to
`POST /v1/assistant/listen` (raw 16 kHz, 16-bit little-endian, one channel; `{"text"}` back, `""` for no words). Then it
shows those words and asks them with `POST /v1/assistant` `{text, spoken: true}`. The sound is turned into words on the
NAS (`speech` in `server/compose.yaml`, `hub/speech.py`), never leaves the house and is not kept or logged. A tablet has
no person: the assistant is told its room and that anyone may be speaking. What it may do is what the tablet may do, and
an unlock or the garage asked for in words comes back as a button to tap. The steam shower still waits for a grown-up's
phone.
## Right now: a camera over the page, and the light

`GET /v1/wall/now` (`hub/wallsignals.py`) answers from what the hub already knows, so it is quick. Read it on a new screen,
about every 15 s, and on the `wall_now` event.

```json
{
  "alert": {"id": "..", "kind": "doorbell|movement", "title": "Someone at Driveway", "big": false, "left_s": 38,
            "camera": {"id": "..", "name": "Driveway", "online": true, "snapshot_url": "..", "frame_url": "..", "every_s": 1}},
  "light": {"color": "#8FB4FF", "level": 0.35, "pulse": false, "why": "Someone at Driveway"}
}
```

- `alert` is null when there is nothing. `big` (the doorbell) takes the screen until the door is answered, `left_s` have passed, or a tap
  on Close. Anything else is movement (people, animals, packages; never traffic): a small card in a corner that goes
  after `left_s`, takes no touches but its own, and never wakes a tablet that is dark. No `camera`: this caller may not see it.
- It follows the door alerts' switch, quiet hours and kids switch. Movement is never shown in quiet hours; the doorbell is.
- `playing` is there only while this tablet's TV plays, is paused (for up to four hours) or is starting something: `now`
  is the body of `GET /v1/wall/media/now`, `idle` the screensaver of the room's film view. A page without the Watch tile
  shows `now` in one line with its pause, and that line opens the remote: the way back from any page. The screensaver
  while it is there is `idle`, with its controls working at a touch.
- `light` is the whole answer for the tablet's edge light, the house mode's colour included; null is off. Most urgent first:
  red pulse for a leak, smoke, gas or carbon monoxide; white flash then blue for the doorbell; amber then red for the last
  minutes before school; soft blue for movement; orange from locking-up time for an open garage or unlocked door; teal
  while the steam shower is on; the house mode; violet for a finished washer, dryer or dishwasher; green for a finished
  3D print. In quiet hours only an alarm, the doorbell and a dim orange. `why` is the line shown beside the colour.

## Views for what goes on

The basement turns to `basement_movie` while something plays on its Apple TV and to `basement_game` while the PlayStation is
on, and back when that is over. The tablet gets the other screen from the same `GET /v1/wall/screen`, with `moment`
(`playing` or `console`), `home_screen` and `picked.by: "activity"`; a `wall_screen` event says when.

**One row of pages.** Nothing takes the wall over: the view's page (`On now`, `PlayStation`) stands in front of the tablet's
own pages, `Home` first among them, all as they always are. Every tablet's own first page is called Home on the bar unless it
has a `page_name`. Only a view with another grid than the tablet's keeps a link home. Stop on the wall ends the view at once.

- `now.about` is the page of what plays, for a press on its picture: `{id, kind, episode?, shuffled?}`; `id` goes to `/title`.
  `now.off` is what "Turn off" offers: `[{key, title, sub?}]`, each `key` a press.
- A console's tile carries `stage` beside `card`, its page laid out as a film's: `{icon, title, line, note?, main?, volume?:
  {words, down, mute, up}, pad?: [{key, ...}], keys?: [...], off?: [{sub, ...}]}`. `main` is the one press that matters now (show it), `pad`
  the controller, `keys` the other presses in words (Open game), `off` what "Turn off" offers. Every button is one of the card's. An app before 0.9.4 gets the Controller page.
- The view's page is one tile over the whole screen. Its `params.clock` asks for the time beside the title, `params.lights`
  (`{area, kind}`) for the lights in the tile's own data: `lights {title, buttons}`, as the card `media_lights` has them, absent
  where the room has no lamps. An app before 0.9.5 draws neither inside: the lights get
  a line of their own under the page while there are lamps to set, and the clock stands beside it on the screensaver (`wallon.beside`).

- What plays is the Watch tile's answer (`hub/wallmedia.py`), or Home Assistant's player when our app isn't on that box.
  Between two episodes the view holds for two minutes; paused for half an hour is over. A film comes before a game.
- A PlayStation is asked on the home network every 15 s while a tablet wants to know (UDP 9302 and 987, no sign-in): on or
  resting. No answer to the searches of a whole minute is off; until the first one ended the tile says `Looking for it`.
- On a projector `now.showing` says whose picture the receiver shows (`{"name": "PlayStation", "ours": false}`), read from
  Home Assistant's one media player of class `receiver`, whose input called Apple something is the Apple TV's (or the
  Watch tile's `params.input`). When it isn't the Apple TV's, `line` says so and the button `show_here` switches it. For
  two and a half minutes after a start on the wall the hub switches back by itself, at most twice, and never while the
  PlayStation runs a game or an app (`hub/wallpicture.py`).
- The receiver itself (Dylan, Dec 26 2026: "We will now need to include the dennon reciever since we disabled the hdmi cec
  stuff"): a start on the wall, or `power_on`, turns it on and puts it on the Apple TV. `power_off` turns it off with the
  Apple TV and the projector, unless it shows something else. While it is on, `now.receiver` is `{"volume": 54, "muted":
  false, "input": "Apple TV"}` as on its own display, and the volume buttons are the receiver's, two points a press and
  never past 80 from a wall. The `mute` button's title is the volume.
- The console's input may be called anything ("Fire TV"). It is told from a name like PS5, picked on the Connections page,
  set as `playstation.receiver_input`, or learned after a game has run for 90 s with the receiver on one input that isn't the Apple TV's.
- `glow` on a screen (`{"color": "#5FD0B2", "level": 0.5}`, or false) is the everyday colour of the tablets whose own screen
  it is, when nothing above lights them. Off in quiet hours, at bedtime, while nobody is home and during a film.
- During a film the edge light is dim, in the colour of the service that plays; alarms and the doorbell still come first.

**In the colour of what is on, and a main page for it** (Dylan, Dec 26 2026: "I like the blue accents and led when its on.
Do we do the same to apple, plex, or any other service"; `hub/wallon.py`). The app draws a theme and a light as before.

- `now.service` is who plays it: `plex`, `house` (our own app's IPTV), `netflix`, `youtube`, `disney` and so on, told from
  the Apple TV's app; `appletv` for one the hub doesn't know. The film view's ground, the theme's `accent` and `light` take
  its colour: 0.12 while it runs, 0.35 while it is paused. The night colours stay.
- A game's name comes from Home Assistant's PlayStation Network integration, where somebody signed in to it. The console
  itself only says that it is on. Without it the tile reads "PlayStation".
- A film left paused gives the view to the console as soon as the receiver shows that; its line stays on every page.
- While the projector is on, a main page made of `clock`, `console` (`style: "power"`), `coming_up` and `floor` gets the left
  third for it: `console` `style: "room"` (title, service, volume, how far along), `style: "keys"` (Quieter, Louder, the
  other box, All off) and the lights, with the house beside it. A page laid out differently only has its `power` tile
  become `room`. From 0.9.0 on; never on a child's tablet.
- `projector.show {to: "tv"|"console", player}` puts that box on the projector and wakes it when it sleeps; `projector.off
  {player}` turns off the Apple TV, the PlayStation, the receiver and the projector.

**Switching the PlayStation** (Dylan, Dec 25 2026: "I still want to control the ps5 tho"; `hub/playstation.py`). No HDMI is
involved, so the console's HDMI Device Link can stay off. Linked once on the Connections page (Sony's sign-in, then the
console's 8 digits), the `console` tile gets buttons; nothing changes for the app, they are a card's own (`POST
/v1/actions`):

- `params.style`: none is the time with volume, `Show it` (only while the receiver shows something else) and `Rest mode`
  (asks once more); `power` is the main page's small one, `Turn on`; `remote` is the Controller page; `look` has no buttons on its card.
  A `power` or `remote` tile isn't sent while the console isn't linked or the helper doesn't answer.
- `console.power {on}`, `console.show`, `console.press {button}`, `console.play` (on if it rests, the
  picture, its home screen, then the game selected there): whoever may switch every TV, so never a child's tablet.
  Turning on wakes the console, turns on the projector if it is off, and puts the receiver on the console's input, turning
  the receiver on first. For 75 s it takes the picture back, at most twice, when the waking projector wakes the Apple TV
  too. What went wrong stands on the tile for a minute.
  `{on: false, all: true}` (`All off`, only while its picture is up) also turns off the projector and the receiver.
- `receiver.volume {by: 1|-1|0}`: a step louder, quieter, or mute.
- The helper (`playstation/`, the `playstation` service in `server/compose.yaml`) is a programme of its own under GPL-3.0. A
  press opens a Remote Play session, which closes 45 s after the last one. The console allows one such session at a time.

**Lights for a film, a show or a game** (Dylan, Dec 26 2026: "Can we add lighting scenairos or scenes to selecte also
when we are starting a media thing like a show or ps5"; `hub/walllights.py`). The card `media_lights` (`area`; `kind: film|game`
on a page about one of them) hides itself while nothing is on. Its buttons are `lights.scene {scene, kind, area?}`:

- `movie`, `cozy`, `game` and `bright` are made from the lamps in the room, sorted by their names; the room's own Home
  Assistant scenes follow, by entity id; `as_it_was` puts the lamps back. A scene that is on has a tick,
  from the press on. Lamps and plugs that get the same setting go to Home Assistant in one call, and all calls at once; only a
  lamp that hasn't changed after about ten seconds is named.
- A screen's `lights_with` (up to eight room names) adds the lamps of rooms that are open to its own: a scene in the basement
  sets the entry and the office too. The scenes from Home Assistant stay those of the room itself.
- `save: true` with `movie`, `cozy`, `game` or `bright` keeps the room's lamps as they stand (on, brightness, colour) as that
  scene, for that room. The card offers it as `Save as Cozy`, with a second tap, once a lamp was changed by hand while the scene
  is on. Not for a child; Home Assistant's own scenes are changed there.
- The last pick for a film, a show and a game is kept per room. A film or show started on the wall sets it once it plays, a
  PlayStation as it is turned on or its picture is brought up. Nothing picked yet, or started with another remote: the lamps are left alone.
- When it is over (two minutes, at once when the TV goes off or with "All off") the lamps go back, but for those changed by hand since. Not
  brighter than 40% at bedtime, not at all while nobody is home.
- `GET /v1/wall/media/title` has `lights {title, on, options [{id, name}]}` for a wall tablet in a room with lamps. `POST
  /v1/wall/media/play` takes the chosen id as `lights`; without it the last pick counts.

## The app's own update

Releases tagged `wall-<version>` on the TV repository carry `ThomasCreekWall.apk` and `wall-update.json`
(`versionCode, versionName, sha256, notes`). The hub keeps the newest (`hub/phoneapp.py`, `WallApp`) and the tablet asks
`GET /v1/wall/update?version_code=` hourly; it checks sha256 and signer, then installs while nobody is using it.

## Theme (tokens only, no CSS)

`PUT /v1/wall/themes/{id}` (admin):

```json
{"name": "Creek",
 "colors": {"bg":"#0F1A17","surface":"#1B2A25","text":"#F2F5F3","muted":"#9DB0A8",
            "accent":"#6FCF97","ok":"#6FCF97","warn":"#F2C94C","alert":"#EB5757"},
 "radius": 20,
 "type": {"scale": 1.0, "family": "rounded"},
 "background": {"image": "/v1/art/...", "dim": 0.2},
 "night": {"colors": {"bg":"#000000","text":"#C9D1CD"}}}
```

All eight colors required (`#RRGGBB` or `#RRGGBBAA`); `radius` 0-48; `type.scale` 0.6-2.0, `family` system | rounded |
serif; `background.image` a hub path or https; `night.colors` overrides any subset at night.

## Starters

The hub ships direction A (Calm) as starters in `server/hub/wall_starters.json` (screens default, kitchen, master,
master_upright for a panel hung upright, basement; themes calm_dark, calm_light). Swapping the look is replacing that file, or saving screens and themes on the
hub with the same ids.

## Hardware to design for

Three tablets (Kitchen, Master, Basement main room), landscape, assume 1280x800 at about 160 dpi and weak GPUs: no
live blur, no video backgrounds, still images only. One grid cell is about 106 x 100 dp at 1280x800.

## Hub web page

`/admin/wall` (hub/routes/wall_web.py) shows every wall tablet with its room, app version, last call and reported
problems, the screen it shows right now and why (its own, a house-mode rule, the AI, or a screen's moment), drawn from
this body in its theme. It lists the tablets still on Fully Kiosk (read from Home Assistant), gives setup steps while
none run our app, draws every screen, and edits screens (tiles, theme, night, idle; saved through the same checks as
`PUT /v1/wall/screens`) and themes. The drawings are the layout the hub sends; tablet cameras are never used.
"Remove this tablet" on a joined tablet's card signs it out for good (an old install or a test one); it joins again
from home Wi-Fi if it should come back.
An agent login with `wall.tablets` does the same from the home network: `GET /v1/agent/wall/tablets` lists the joined
tablets and the rooms, `POST /v1/agent/wall/tablets/{id}/move` takes `{"room": id}`, `DELETE /v1/agent/wall/tablets/{id}`
removes one. It can't approve a waiting tablet, and each use is in the activity log.

The starter screen `all_tiles` holds the tiles no room uses yet. It is there to look at on an admin's or test device
(`?id=all_tiles`); no moment, rule or model puts it on a wall, though an admin may still assign it.
