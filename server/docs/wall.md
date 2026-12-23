# Wall tablet screens: the contract (Dec 23 2026)

Mirror of the shared design contract. Keep the two in step.

Owner of the format and the app: thread "Build our own wall tablet app". Looks (themes, layouts): thread "Design the
wall tablet screens". Hub code: `server/hub/wallscreens.py`, routes `server/hub/routes/wall.py` (hub repo).
The tablet app is native Kotlin/Compose (no web view). It draws exactly what this body says.

## What the tablet reads

`GET /v1/wall/screen` (bearer of a device given to a "Shared tablet" person; ETag, 304 when unchanged)

```json
{
  "screen": {
    "id": "kitchen", "name": "Kitchen", "room": "kitchen", "theme": "creek",
    "layout": [{"tile": "clock", "x": 0, "y": 1, "w": 3, "h": 2, "params": {}, "access": "full"}],
    "idle": {"after_s": 90, "dim": 0.35, "layout": [ ...tiles... ]},
    "night": {"from": "22:00", "to": "06:30", "brightness": 0.15}
  },
  "theme": { ...see Theme... },
  "grid": {"cols": 12, "rows": 8},
  "tiles": {"clock": {"label": "Clock"}, "...": {}},
  "picked": {"screen": "family_day", "why": "School morning", "by": "rules|ai|moments"},
  "house_mode": {"id": "morning_rush", "name": "Morning rush", "...": "..."},
  "light": {"color": "#FFAA00", "level": 0.5, "pulse": true},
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

## Screen (what a design saves)

`PUT /v1/wall/screens/{id}` (admin) with:

| key | rule |
|---|---|
| `name` | up to 60 characters |
| `room` | Home Assistant area id or null; a tablet without an assigned screen gets the screen for its room |
| `theme` | a theme id |
| `layout` | 1 to 24 tiles on a **12 x 8 grid** (landscape). Each `{tile, x, y, w, h, params?, source?}`; x 0-11, y 0-7, w/h at least 1, inside the grid, **no overlaps**. Empty cells show the theme background. |
| `idle` | optional `{after_s 15-3600, dim 0-0.9, layout}`: shown after that long without a touch; a tap or motion wakes the main layout |
| `moments` | optional `{house mode id: screen id}`, e.g. `{"morning_rush":"family_day","dinner":"dinner_time"}`: while the house is in that mode the tablet shows that screen instead (body then carries `moment` and `home_screen`). House mode (rules + AI) decides the moment. |
| `night` | optional `{from "HH:MM", to "HH:MM", brightness 0.01-1}`: screen brightness and the theme's night colors in that window |

A bad screen is refused with one plain line saying which tile and why.

## Tiles (fixed set)

`params` is free-form per tile (up to 2 KB), e.g. `style` (hero/line/dots/list/one_big), `scenes`, `area`/`areas`,
`player`, `volume`, `scope`, `dim`. Unknown params are ignored by the app.

`summary, rooms_bar, clock, weather, room, scenes, people, doors, cameras, now_playing, today, dinner, chores, alerts,
tree, energy, ask`

- `summary`: the hub's one-line house sentence (the phone's Now line).
- `rooms_bar`: room chips with a short state; a tap opens that room's panel.

- `room`: `params.area` (HA area id): lights, climate and scenes of one room.
- `alerts`: a full-width strip; house mode, the doorbell and safety items take it over. Put it at the top row.
- Every tile comes back with `access`, from the caller's own rights. Dylan chose **full control** on the wall tablets
  (Dec 23 2026): our wall app (enrolled with `platform: "android-wall"`, given to a "Shared tablet" person, calling
  from home) gets locks, garage and cameras, so its tiles are all `full`. Any other device with that role (an iPad, a
  wall tablet away from home) gets `doors` as `look` (state only) and `cameras` as `doorbell` (doorbell picture while
  it rings). The app draws all three; designs need no special look-only variant.
- A child-like caller never gets `doors`, `cameras` or `energy`; their cells stay empty.
- Tiles read the hub's existing bodies: `/v1/home`, `/v1/family/presence`, weather, `/v1/dinner`, `/v1/tree`.
  `source` is optional and only for a tile that needs a different list.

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
basement; themes calm_dark, calm_light). Swapping the look is replacing that file, or saving screens and themes on the
hub with the same ids.

## Hardware to design for

Three tablets (Kitchen, Master, Basement main room), landscape, assume 1280x800 at about 160 dpi and weak GPUs: no
blur, no video backgrounds, still images only. One grid cell is about 106 x 100 dp at 1280x800.

## Hub web page

`/admin/wall` (hub/routes/wall_web.py) shows every wall tablet with its room, app version, last call and reported
problems, the screen it shows right now and why (its own, a house-mode rule, the AI, or a screen's moment), drawn from
this body in its theme. It lists the tablets still on Fully Kiosk (read from Home Assistant), gives setup steps while
none run our app, draws every screen, and edits screens (tiles, theme, night, idle; saved through the same checks as
`PUT /v1/wall/screens`) and themes. The drawings are the layout the hub sends; tablet cameras are never used.
