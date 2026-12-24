# Devices and rooms on the wall tablets

Three kinds of subpage (`wall.md`, "Subpages"), all worked out in `hub/walldevices.py` and offered by
`hub/wallpages/devices.py`. The app draws them from their sections; nothing here needs an app build.

| Ref | Page |
|---|---|
| `devices:` | What needs a look first, then every room. The id names the tab it opens on: `lights`, `doors`, `climate`, `batteries`, `appliances`. A tab with nothing in it for this caller is left out. |
| `room:<area id>` | Scenes and "All off", each light, fan and switch as one control, the other devices, the sensors. A second tab has the room's temperature over time. |
| `device:<entity id>` | How it is now, its controls, its history, then the other readings of the same device, its last change, its room and its make. |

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
