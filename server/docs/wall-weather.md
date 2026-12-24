# Weather in full on the wall tablets

What opens from a weather tile, and the radar you can move. The way between screens is in `wall.md` ("Subpages").

## Pages: `GET /v1/wall/page?ref=weather:…`

Code: `hub/wallpages/weather.py`. Every number is the Weather page's own (`hub/forecast.py`), read once for the house.

| Ref | Shows |
|---|---|
| `weather:` or `weather:hours` | The next hours: temperature and how it feels, sunrise and sunset, rain chance |
| `weather:days` | Ten days, each row opening `weather:day/<date>` |
| `weather:rain` | When it rains, how likely, how much |
| `weather:wind` | Wind and gusts, the windiest hour first |
| `weather:warnings` | Official warnings, each row opening `weather:warning/<id>` |
| `weather:day/<date>` | One day by the hour, with the forecaster's words. The tabs are the days, nine at most |
| `weather:warning/<id>` | One warning in full: until when, what to do, where |

A warning in force is on top of every tab. Children see the forecast and a warning's name, not its text and no radar.
A forecast that doesn't answer is a 503 with words to show; a day or warning that has passed is a 404.

Rain the radar shows over the house and the forecast missed is put right everywhere on the wall (`with_rain_seen` in
`hub/forecast.py`, the reading in `WallRadar.over_home`): the hour now, the line about the next two hours, the rain tile
and page say that it is raining, seen on the radar, and give no end. United States only, from a scan of the last twenty
minutes. A forecast that already has the rain is left alone, and the phones' Weather page does not have this yet.

Rows, columns and cards may carry `art`, the name of a moving icon in the app (`hub/weather.py`), next to `icon`, the
emoji an app without that picture shows.

## The radar to move: ref `radar:`

The app draws this one. Grown-ups only (403 for a child). Code: `hub/wallradar.py`.

`GET /v1/wall/radar/map`

```json
{"home": [0.27, 0.38], "tile": 256, "snap": 64, "step": 20, "max": [1280, 1280], "reach": 0.022,
 "zoom": {"min": 5, "max": 10, "start": 8},
 "picture": "/v1/wall/radar/map/{id}/{z}/{x}/{y}/{w}x{h}.jpg",
 "frames": [{"id": "202612240150", "at": 1782265800, "kind": "past", "label": "8:50 PM"}],
 "shapes": [{"name": "Flood Watch", "tone": "warn", "points": [[0.27, 0.38], [0.28, 0.38], [0.27, 0.37]]}],
 "ms": 400, "hold_ms": 2500, "credit": "…"}
```

- Places are parts of the whole web map, 0 to 1 from the left and from the top, the same at every zoom. At zoom `z` the
  whole map is `tile × 2^z` pixels wide.
- `picture`: `x` and `y` are the pixel in the picture's middle divided by `snap`, whole numbers. `w` and `h` are whole
  numbers of `step`, 160 to `max`. A picture never changes for its id, so it can be kept.
- `kind`: `past`, `now` (the newest scan) or `ahead` (a forecast from NOAA's HRRR model, every half hour for six
  hours). The app says that a frame ahead is a forecast.
- A picture has no words, no house and no outlines: the app draws those, since they must not move with an old picture.
- 404 for a picture means the scan has passed or its radar didn't come. The app leaves it out.
- The middle may go `reach` from the house, as a part of the whole web map (the hub draws up to 700 miles away).
- Read `map` again every five minutes while the radar is on screen, and nothing when it is not.

Pictures for the zoom the map opens at are made ahead of time, for the sizes a tablet asked for in the last day.

Sources: NEXRAD and HRRR tiles from the Iowa Environmental Mesonet, the map from the U.S. Geological Survey.
