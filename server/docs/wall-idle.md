# Wall tablets: the screensaver

Hub: `hub/wallidle.py` (by the hour), `wallscreens.compose_idle` (the ready-made looks), `hub/wallglance.py` (the glance
line). App: `Screensaver.kt`. What a tile or a line opens is `open`, as in `wall.md`, "Subpages". Everything here is
optional: an app that doesn't know it goes on as before.

## What a person chooses (saved on a screen's `idle`, set on the Wall tablets page)

| key | |
|---|---|
| `style` | `clock` big clock · `scene` clock in the sky, the lowest quarter left clear for the picture · `photo` everything low · `dashboard` · `blank` |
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

## `glance`

A card with up to three `rows`, the most pressing first: out of the door on a school morning (and what to put on), the
next event within two hours, rain on its way, a finished machine, a bedtime coming up, dinner, a holiday within a week,
today's or tomorrow's weather. `hide` when there is nothing. The app shows one at a time; an older one shows them as chips.

## Ending it

A finger ends it, on the way up: on something with `open` that opens over the first page, anywhere else the first page
shows. The same touch never presses what lies underneath. Somebody near only makes it brighter.

## The pictures

`tools/wall_scenes.py` draws them (needs `cairosvg`, which the hub does not). A changed picture gets a new address.
