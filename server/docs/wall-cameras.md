# Looking back on a wall tablet

A camera's past, the visits on it, and zoom (Dec 24 2026). The tile itself and an opened camera are in `wall.md`, "Cameras";
how pages open and close is in `wall.md`, "Subpages". Code: `hub/wallfootage.py`, `hub/routes/wallcameras.py`.

Only at home, only for who may see that camera. A child's tablet and a shared iPad get 403. Everything passes through the hub
and nothing is written down: the small pictures live in the hub's memory, and every answer says `no-store`.
Frigate keeps 14 days.

## Refs

- `camera:<id>`: the camera, live. `camera:<id>/<epoch seconds>`: the same page, playing from that moment.
- `visits:` every camera; `visits:<id>` one camera.

## Calls

- `GET /v1/wall/cameras/{id}` (an opened camera) also carries `live_full_url` (every pixel the camera has, for when somebody
  zooms in; `live_url` is the light one) and `day_url`.
- `GET /v1/wall/cameras/{id}/day?day=YYYY-MM-DD` (today without): all a timeline needs.
  `camera{id, name}, days[{day, title}] (oldest first), day, title, start, end, earlier, later, films[], visits[], footage_url, at_url`. `earlier` and `later` are the
  days beside it, or null. A stretch without a film has no pictures: nothing was recorded, or the camera was off.
  - `films[{start, end, url, step_s, columns, rows}]`: `url` is one JPEG with small pictures. Picture `n` is what the camera
    showed at `start + n * step_s`, counted along the rows. A sheet is about 0.5 MB and an hour long. Ask for the ones in sight.
    The last one of today is the hour that is still going: ask again after 30 s when it is in sight.
- `GET /v1/wall/cameras/{id}/at.jpg?t=<epoch s>&h=<pixels>`: one sharp picture of a moment, for when the finger rests. About
  half a second, so not while it moves. 404: nothing was recorded then.
- `{footage_url}/{start}/{end}/master.m3u8`: the recording as HLS, whole seconds, an hour at most. It is the camera's full size.
- `GET /v1/wall/cameras/visits?day=&kind=&camera=&before=`: newest first.
  `visits[{id, camera, camera_name, kind, what, line, at, day, start, end, count, play_from, thumb_url}], next`. The same kind of
  thing on the same camera within a minute is one visit (`count` events). `line` is a sentence about it, or null. `next` goes
  back as `before`. Without `before` also what to pick from, each with a count: `days[{day, title, count}]`,
  `kinds[{id, name, count}]` (person, package, animal, car), `cameras[{id, name, count}]`. Talking and other sounds are left out.
