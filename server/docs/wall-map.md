# The house map on the wall tablets

`hub/wallmap.py` (what is where, what goes on), `hub/wallmapplan.py` (shapes), `hub/routes/wallmap.py`. The page opens
with the ref `map:` or `map:<floor or room id>` (navigation: kind `map`, the app's own full-screen drawing).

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
      "drawn": "scan | sketch | yard | house",
      "outline": [[0, 0], [4.6, 0], [4.6, 5.2], [0, 5.2]], "label": [2.3, 2.6],
      "walls": [[0, 0, 1.2, 0]], "doors": [[1.2, 0, 2.1, 0]], "windows": [], "furniture": [[[1, 1], [2, 1], [2, 2]]],
      "stairs": [{"outline": [[0, 0], [1, 0], [1, 3], [0, 3]], "steps": [[0, 0.3, 1, 0.3]]}],
      "pins": [{"id": "light.sink", "kind": "light", "name": "Sink", "at": [1.1, 0.7], "placed": false,
                "open": "device:light.sink"}]
    }]
  }],
  "layers": [{"id": "lights", "name": "Lights", "kinds": ["light"]}],
  "start": "main", "here": "kitchen", "every_s": 5,
  "not_scanned": ["Kitchen"], "message": null
}
```

- `floors` come top floor first, then what has no floor, then outside. `start` is the floor to open on, `here` the
  tablet's own room (null on a phone).
- `drawn`: `scan` is measured and has walls, doors, windows, furniture and stairs (all absent on the others).
  `sketch` is a guess: draw it dashed. `yard` and `house` make the outside, which is never to scale.
- `open` null means a press does nothing: a scanned room with no room in the app, a contact, a movement sensor.
- Pin kinds: `light lock garage door climate media speaker fan motion camera`. At most 14 a room; the room's page has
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
                                  "params": {"on": false}}}}
}
```

- `glow` 0 to 1 is how brightly the room is lit; `color` only when most of what is lit has one.
- `tap` is what a press does. Without one a press opens `open`. `confirm` asks for a second press in those words
  (unlocking). The garage door has no `tap`: its page opens.
- A room or pin missing here is drawn plain. A camera has `frame_url`.
- Movement in a guest's own rooms is left out, and outside the cameras tell it.

## Where rooms and devices are

Scanned rooms come from the Room Scanner's whole-house plan (`/v1/scans/house`); a scan is matched to a room by its name
("Basement Bath" is Basement Bathroom). A room without a scan is a box of a likely size, set out under the scanned ones,
and the floor's `note` names it. A new scan replaces the box by itself.

`/admin/wall/map` on the hub's web page moves things: drag a sketched room or its corner, choose its floor, drag a device
or an outside camera, or say which room a scan is of. Scanned rooms are moved with the scans' own layout. A device's place
is kept as a share of its room, so it survives a new size. Nothing here moves a device to another room in the house.

`GET/PUT /v1/agent/wall/map` does the same for rooms with an agent login (`scans.read`, `scans.layout`): body
`{"rooms": {"kitchen": {"floor": "main", "x": 0, "z": 0, "w": 4.6, "d": 5.2}}, "links": {"Library": ""}}`; null puts a room
back. It sees no devices and can't place them.
