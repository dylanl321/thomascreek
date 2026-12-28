# The house map on the wall tablets

`hub/wallmap.py` (what is where, what goes on), `hub/wallmapplan.py` (shapes), `hub/routes/wallmap.py`. The page opens
with the ref `map:` or `map:<floor or room id>` (navigation: kind `map`, the app's own full-screen drawing).

Ways in, for whoever may see it: the house line (`summary`), the card `house_3d` (the House page of the starters; each
floor opens on its own), "See it in 3D" on a room's page, and "The house" first in the app's rooms bar. All but the
card reach a screen somebody has already saved, since the hub and the app add them as they are drawn.

Who: a grown-up or a shared wall tablet, at home. A child, a child's tablet, a guest, a TV and anyone away get 403 with
a sentence to show. Within it, locks, the garage and contacts need the `doors` right and cameras the `cameras` right.

## GET /v1/wall/map: the drawing

Lengths are metres, x to the right and z down, the origin anywhere. ETag; ask with `If-None-Match`. It changes only when
a room is scanned, moved, renamed or gets a device, so keep the last one and draw it at once.

```json
{
  "floors": [{
    "id": "main", "name": "Main Floor", "level": 1, "bounds": [0, 0, 14.2, 11.6],
    "note": "Not scanned yet. Room sizes and places are a guess.",
    "rooms": [{
      "id": "kitchen", "area": "kitchen", "name": "Kitchen", "open": "room:kitchen",
      "drawn": "model | scan | sketch | yard | house",
      "outline": [[0, 0], [4.6, 0], [4.6, 5.2], [0, 5.2]], "label": [2.3, 2.6],
      "walls": [[0, 0, 1.2, 0]], "doors": [[1.2, 0, 2.1, 0]], "windows": [], "furniture": [[[1, 1], [2, 1], [2, 2]]],
      "stairs": [{"outline": [[0, 0], [1, 0], [1, 3], [0, 3]], "steps": [[0, 0.3, 1, 0.3]]}],
      "pins": [{"id": "light.sink", "kind": "light", "name": "Sink", "at": [1.1, 0.7], "placed": false,
                "open": "device:light.sink", "up": 1.4, "lamp": 0}],
      "model": {"url": "/v1/wall/map/model/kitchen-1a2b3c4d5e6f.bin", "bytes": 714000, "x": 0, "z": 6.82, "turn": 0,
                "height": 2.96, "lamps": [{"name": "dining_pendant", "color": "#ffce92"}],
                "view": {"position": [-15.6, 10.9, 12.6], "target": [-2.3, 0.5, 5.0], "fov": 30}}
    }],
    "model": null
  }],
  "layers": [{"id": "lights", "name": "Lights", "kinds": ["light"]}],
  "start": "main", "here": "kitchen", "every_s": 5,
  "not_scanned": ["Kitchen"], "message": null
}
```

- `floors` come top floor first, then what has no floor, then outside. `start` is the floor to open on, `here` the
  tablet's own room (null on a phone).
- `drawn`: `scan` is measured and has walls, doors, windows, furniture and stairs (all absent on the others).
  `model` is a room with a hand-made 3D model, also where it was scanned: the scan says where it is and how large, the
  model how it looks. `sketch` is a guess: draw it dashed. `yard` and `house` make the outside, which is never to scale.
- `open` null means a press does nothing: a scanned room with no room in the app, a contact, a movement sensor.
- Pin kinds: `light lock garage door climate media speaker fan motion camera`. At most 14 a room, its lights first; the room's page has
  the rest. `placed` false is the hub's own arrangement.
- `message` is the sentence to show when there are no floors.

## GET /v1/wall/map/now: what goes on

ETag. Ask every `every_s` while the map shows, and right after an action.

```json
{
  "line": "Closet open. 3 lights on. Movement in Living Room",
  "rooms": {"kitchen": {"line": "2 lights on, 71°", "tone": "on | off | warn", "lights": 3, "lights_on": 2, "glow": 0.6,
                        "color": "#ffd9a0", "temp": "71°", "moving": false, "moved": "Moved 4 min ago",
                        "open": ["Closet"], "playing": "Netflix"}},
  "pins": {"light.sink": {"line": "50%", "on": true, "tone": null, "available": true, "level": 50, "color": null,
                          "tap": {"title": "Turn off", "action": "light.set", "target": "light.sink",
                                  "params": {"on": false}}}},
  "lamps": {"kitchen": [[0.5, null], [0, null]], "property": [[0.7, null]]},
  "sun": {"up": -12, "from": 252}
}
```

- `level` 0 to 100 is the average of the room's lit lamps. `dim: {action, target, param}` is there when this caller may dim
  the room as one; the app adds only the number. A room whose lamps are only on or off has `switch` instead, the same three
  fields; the app adds true or false (tablets from the version after 0.9.1). `open_line` says in a few words what stands open or unlocked.
- `glow` 0 to 1 is how brightly the room is lit; `color` only when most of what is lit has one.
- A light somebody may press has `switch` (param `on`), and `dim` (param `brightness`, 0 is off) where it can be dimmed: the
  same three fields as a room's, for that one light. Tablets from the version after 0.9.9 bring a pressed room close and make
  each of its lights a button there.
- `tap` is what a press does. Without one a press opens `open`. `confirm` asks for a second press in those words
  (unlocking). The garage door has no `tap`: its page opens.
- A room or pin missing here is drawn plain. A camera has `frame_url`.
- Movement in a guest's own rooms is left out, and outside the cameras tell it.

- `lamps`: for each 3D room (and `property`, the lot), one `[level 0 to 1, colour or null]` for each of its model's
  `lamps`, in the same order. Null means the lamp's own colour. A room raised from the plan has one lamp, its `glow`.
- `sun`: degrees above the horizon and compass direction, for the daylight. Null when the house doesn't know.

## The 3D rooms

Every room has a `model` (null only if it couldn't be made), and the outside floor has one for the whole lot. The mesh is
at `url`, which is kept for good: a changed mesh has a new name. An old name answers 404 `map_changed`; ask for the map
again. Turn the mesh a quarter `turn` times (x becomes z, z becomes -x), then move it to `x`, `z` on the floor. `view`
is the camera the house app opens the room with, in the mesh's own metres. A pin with `up` is that far off the floor; one with
`lamp` is that lamp of the mesh, so a press can light it before the hub has answered.

The tablet works out no light. Every corner carries its shade and how much of each lamp reaches it, both traced ahead of
time, so a room is one draw call without a texture. The file, little endian:

| bytes | what |
|---|---|
| 4 | `TCH1` |
| 4, 4, 4, 4 | corners (u32), indices (u32), scale (f32), bytes in an index: 2 or 4 (u32) |
| 20 a corner | x, y, z (i16, times scale is metres), the lamp it belongs to or -1 (i16), colour r, g, b, 255 (u8, as shown on screen), shade (u8), 7 lamp shares (u8, stored as square roots) |
| 2 or 4 an index | triangles, wound so the side to see is counter-clockwise; leave the backs out |

The light on a corner is `sky * shade + sum(lamp colour * level * share²)`, times the colour squared, then the tone curve
`k / (k + 0.62) * 1.62` and a square root for the screen. Walls have no outside: whichever way the house is turned, no
wall is in front of a room.

- `tools/wall_model.py` makes `hub/wall_model/` from the house app's models (`ios/Rooms`). Run it again when one changes.
- Other rooms are raised from the plan by `hub/wallmodel.py`: real walls and furniture for a scan, a low tray for a guess.
- A model of a scanned room is made to fit: turned the way its furniture lies on the scan's (or as `turn` says), and
  stretched to the scan's size as long as that is within 0.7 to 1.4 of its own.
- A model only this hub has wins over those, and lives in the data folder: `PUT /v1/agent/wall/map/model/<room or
  property>` (`scans.layout`) with `{"about": the .json, "mesh": the .bin in base64}`. The real house's shape goes there
  and never into the repository. A room only a scan knows goes by its id on the map, such as `scan:hallway`. An `about`
  with `turn` was drawn after its scan and stands that way unless the map says otherwise. The lot's lamps have `words`: the windows shine as the brightest room those words name.
- The living room and the kitchen share an opening, so their places are known. The movie room and the basement bedroom sit
  beside the scans until someone places them on the hub's web page; the floor's `note` says so.

## Where rooms and devices are

Scanned rooms come from the Room Scanner's whole-house plan (`/v1/scans/house`); a scan is matched to a room by its name
("Basement Bath" is Basement Bathroom). A room without a scan is a box of a likely size, set out under the scanned ones,
and the floor's `note` names it. A new scan replaces the box by itself. A room somebody drew on the house plan because no
scan has it (`spaces` in `/v1/scans/house/fixes`) stands where it was drawn; the other corrections made there count here too.
A scan of several rooms that the hub cut by itself stays off this map while any of them still has a made-up name ("Room 4",
"Bathroom 2") that is no room of the house: the floor stays as it was and its `note` says a new scan is waiting. It shows
once its rooms are drawn (`PUT /v1/scans/<id>/areas`) or `links` says which rooms they are ("" for none of them).
The kitchen's model has the laundry in it: a scanned Laundry beside the kitchen is part of the kitchen here (`PART_OF`),
and the model stands over both.
The Movie Room and Basement Bedroom scans belong to the models `basement_main_room` and `dylans` unless a link says otherwise
(`SCANNED_AS`), and those two are in the basement. Rooms without a floor are called Main Floor when Home Assistant has no floor there.
A scan of the story above the main floor is on Home Assistant's upper floor, or on `upstairs` when it has none, never on
top of the main floor. A room without a scan goes there with `"floor": "upstairs"` in the layout. An area that holds only
speakers and is named after another room ("Basement Office Connect") is no room here.
Parts of a floor that have no rooms between them, such as the rooms over a garage and the other bedrooms, stand at most
3 m from each other here, so both stay large enough to press. The house plan keeps their true places.

`/admin/wall/map` on the hub's web page moves things: drag a sketched room or its corner, choose its floor, drag a device
or an outside camera, or say which room a scan is of. Scanned rooms are moved with the scans' own layout. A device's place
is kept as a share of its room, so it survives a new size. Nothing here moves a device to another room in the house.

`GET/PUT /v1/agent/wall/map` does the same for rooms with an agent login (`scans.read`, `scans.layout`): body
`{"rooms": {"kitchen": {"floor": "main", "x": 0, "z": 0, "w": 4.6, "d": 5.2}}, "links": {"Library": ""}}`; null puts a room
back. It sees no devices and can't place them.
