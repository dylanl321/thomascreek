# Devices and rooms on the wall tablets

Three kinds of subpage (`wall.md`, "Subpages"), all worked out in `hub/walldevices.py` and offered by
`hub/wallpages/devices.py`. The app draws them from their sections; nothing here needs an app build.

| Ref | Page |
|---|---|
| `devices:` | What needs a look first, then every room. The id names the tab it opens on: `lights`, `doors`, `climate`, `cameras`, `batteries`, `appliances`. A tab with nothing in it for this caller is left out. |
| `room:<area id>` | All its lights as one bar, then each light, scenes, the heating, doors, switches. Tabs have the temperature over time and the sensors. |
| `device:<entity id>` | How it is now, its controls, its history, then the other readings of the same device, its last change, its room and its make. |

## The floor plan beside a page

`plan: {show, room?}` says that the app may draw the floors (`wall-map.md`) beside the sections and what their colour means:
`all`, `light`, `heat` or `doors`. `room` is the one the page is about: a room's own page, or the
room a device stands in. A caller who may not see the map gets no `plan`. A section with `on_plan: true` says what the
plan shows already; an app that draws the plan leaves it out.

A control can say how it is best drawn. An app that doesn't know a `look` draws the control by its `kind`.

| Field | Meaning |
|---|---|
| `look` | `lamp` (a bar to pull), `dial` (a ring to turn), `slide` (a door) |
| `hue`, `color` | what it is about (`light`, `heat`, `shut` ...), and the colour a lamp shines in |
| `state`, `now`, `busy` | how it is in words, the temperature now, whether it heats or cools at this moment |
| `slide`, `press` | a door has one of them: "Slide to unlock" for what needs care, "Lock" for what is always safe |
| `switch` | the parameter that turns a slider's lamp on or off |
| `whole` | stands for all lamps of a room, action `room.lights` |

`room.lights` takes `brightness` 0 to 100 or `on`. Every lamp is planned as a `light.set` of its own, so nobody reaches a lamp
that way they couldn't reach alone. A brightness goes to the lamps that are on; with none on, to all.

The `cameras` tab adds `cameras` and `lead` in the shape of the camera tile, by the camera tile's rules for who sees which.

## Who sees what

One rule decides, `WallDevices.may`, for rows, pages, charts and buttons alike.

- A thing needs a room that isn't hidden. Phones and bed sensors have no room in Home Assistant, so they are nowhere.
- A child-like caller sees their own rooms only, and of the sensors only temperature, humidity and battery.
- Locks, garage doors, contact and movement sensors need the `doors` right.
- A camera's own sensors are left out: cameras have their own pages and their own rules.
- Reading a page never calls a service. A button or control is sent only when `actions.plan` allows it for this caller,
  so there are no dead ones. Unlocking and moving the garage door carry `confirm`.

The rows of the batteries, thermostats, lights and left-open tiles open their device; a row of the room temperatures
opens its room.

## One row a device

Home Assistant has several entities per device, and some devices twice through two integrations. `rows_of` picks one: what
can be controlled, else the sensor that says most. The same sensor name in the same room counts once.

The Doors page reads the door and window sensors as the map does: one seen through two integrations is open when either
says so, and a locked door that stands open counts as open. Its line names the one thing that is not shut or counts them,
and says how many locks are not answering. "All locked and closed" means the drawing shows nothing open either.

## Needs a look

In this order: leak, smoke and gas; doors, locks and the garage left open; devices quiet for ten minutes or more;
batteries at 20% or less. Devices the hub already hides for being dead for days (`hub/devsweep.py`) are only counted.
The garage row has no button: closing it is on its own page. A child gets no such list.

## History

| Range | Read from |
|---|---|
| 6 h, 24 h, 7 d, and 3 d of a thing that is on or off | Home Assistant's recorder, `/api/history/period` |
| 3 d, 7 d, 30 d of a measuring sensor | its long-term averages, `recorder/statistics_during_period` |
| Thermostats | `hub/climate.py`, the same as the iPhone's chart |

- 30 d is offered only where averages are kept. A line has at most 300 points, thinned so that peaks stay.
- No answer is a gap, never a straight line. Things that are on or off are a strip.
- The page waits 0.25 s for a chart, then goes out with "Reading the history" and a `wall_page` event brings the tablet
  back when it is read. A chart is kept 60 s; one that failed is asked for again after 15 s.
- A device that stopped answering shows its last number and when that was heard.
