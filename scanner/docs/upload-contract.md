# Room Scanner: package v3 and hub upload contract

Dec 23 2026. Dylan wants scans to go straight from the app to the hub (no AirDrop), furniture photos for
designing, stairs, doors assigned to rooms, one walk through several rooms split automatically, and spoken notes
while scanning ("this door leads to the basement stairs", "this is the entryway", "these are two glass doors").

## Package additions (schemaVersion 3, all optional: readers treat a missing file as none)

| File | Manifest field | Body |
|---|---|---|
| `objectphotos.json` + `objects/<objectId>.jpg` | `objectPhotosFile` | `{"photos": [{"id": "<RoomPlan object UUID>", "roomIndex": 0, "category": "sofa", "file": "objects/<id>.jpg", "sourcePhoto": "photos/0007.jpg", "box": [x0, y0, x1, y1], "score": 0.83}]}`. `box` is in source-photo pixels. One best crop per object; objects never seen clearly have no entry. |
| `voicenotes.json` + `voice/<id>.m4a` | `voiceNotesFile` | `{"notes": [{"id": "n1", "roomIndex": 0, "text": "this door leads to the basement stairs", "start": 123.4, "end": 126.0, "audioFile": "voice/n1.m4a", "camera": [16 floats, camera-to-world, column-major, at the first word], "position": [x, y, z], "forward": [x, y, z], "target": {"kind": "door|window|opening|wall|object|floor|none", "id": "<live RoomPlan id>", "category": "door", "center": [x, y, z], "dimensions": [w, h, d], "point": [x, y, z], "distance": 1.8}}]}`. World space, metres, same frame as the captured rooms. `position` is the camera position and `forward` its viewing direction (ARKit camera -Z, unit vector), both read from `camera`. `target` is what the phone was pointed at when the note started; its id may not survive RoomPlan's final build, so readers match by geometry. Transcribed on the phone; `audioFile` optional. Owned by the voice notes thread. |
| `doorlinks.json` | `doorLinksFile` | `{"links": [{"roomIndex": 0, "doorId": "<RoomPlan door or opening UUID, or null>", "leadsTo": "Basement stairs", "leadsToRoomIndex": null, "outside": false, "position": [x, y, z], "source": "user|marked|voice"}]}`. `source` is `user` (picked in the Doors list after the scan), `marked` (a Door marker while standing in the doorway, `position` set, `doorId` resolved to the nearest door when possible) or `voice`. `leadsTo` is a free name; when it equals another scanned room's name (or `leadsToRoomIndex` is set) the two rooms are joined through that door. Editing after the scan rewrites this file and re-zips the package. |

Manifest also gains, all optional:

- `stairs`: `[{"position": [x, y, z], "roomIndex": 0, "end": "bottom|top", "timestamp": 123.4}]`, marked during the scan; paired with RoomPlan's own `stairs` objects and floor heights.
- `startFloor`: the floor the scan started on, picked before it: -1 basement, 0 main floor, 1 upstairs. `rooms[].level` counts from it. Missing: guessed from names and doors.
- `scanMode`: `"rooms"` (one pass per room, started with Next room; an open space is one pass with an `areas` marker in each part) or `"walkthrough"` (older app versions: several unnamed rooms per pass, split automatically).
- `objectPhotosFile`, `voiceNotesFile`, `doorLinksFile` as in the table.

`currentSchemaVersion` becomes 3 (one bump for all of the above, set by the upload thread).

RoomPlan objects of category `stairs` are kept and carried into the plans.

## Hub routes (server/hub/routes/scans.py)

All take the house app's device bearer (`Authorization: Bearer ...` from `/v1/auth/token`). Admin or adult only.
Error bodies are the hub's usual `{"error", "message"}`.

| Route | Body / answer |
|---|---|
| `POST /v1/scans` | Raw zip body (`Content-Type: application/zip`, at most 600 MB). Headers `X-Scan-Id` (manifest id, makes a retry safe: same id replaces the earlier upload) and optional `X-Scan-Name`. Answers `{"scan": Scan}` once the zip is stored and checked; conversion runs after. |
| `GET /v1/scans` | `{"scans": [Scan]}`, newest first. |
| `GET /v1/scans/{id}` | `{"scan": Scan}` |
| `GET /v1/scans/{id}/plan.svg` | The 2D floor plan of everything in the scan (`image/svg+xml`), 404 until ready. |
| `PUT /v1/scans/{id}/doors` | `{"links": [{"room_index": 0, "door_id": "...", "leads_to": "Kitchen"}]}` replaces the user's door links (voice links stay unless the same door is given) and converts again. Answers `{"scan": Scan}`. |
| `PUT /v1/agent/scans/{id}/doors` | The same `links` from an agent login (scope `scans.layout`, home only): where doors lead, as a person described them. Each door needs its `door_id`. It adds to what was there door by door, an empty `leads_to` forgets that door, and the person's own edits in the app win. |
| `PUT /v1/scans/{id}/areas` | `{"areas": [{"room_index": 0, "name": "Library", "outline": [[0, 0], [4, 0], [4, 3], [0, 3]]}]}` draws the scan's rooms by hand, for an open plan or an opening the scan saw no wall in. Outlines are `[x, z]` in the scan's own metres (RoomPlan's world frame). Each area becomes one room, trimmed at the scanned walls inside it; a side with no wall is open; on the whole-house plan the rooms stay exactly where they were drawn; floor outside every area is left out. An empty list goes back to cutting at the scanned walls. Converts again and answers `{"scan": Scan}`. Uploading the scan again clears it. Agent twin: `PUT /v1/agent/scans/{id}/areas`, scope `scans.layout`, home only. |
| `DELETE /v1/scans/{id}` | Admin only. |
| `GET /v1/scans/house` | Every ready scan joined into one house: `{"house": {"rooms": [{"name", "scan_id", "story", "placed_by", "joined_to"}], "stories", "notes", "scans", "built_at"}, "plan_url"}`. A door whose "leads to" names a room in another scan joins the two (and puts a one-room scan on the other's floor); a room scanned twice keeps the newest scan. Rebuilt after each conversion and delete. |
| `GET /v1/scans/house/plan.svg` | The whole-house floor plan, 404 until a scan is ready. |
| `PUT /v1/scans/house/layout` | `{"rooms": {"Basement Bath": {"beside": "Basement Office", "side": "below", "align": "start"}}}` places rooms by hand, as seen on the plan (side above, below, left or right; align start, end or center). `turn` (0, 90, 180 or 270, clockwise on the plan) says which way a room faces; it can be sent alone, without `beside`, and so can `story` (-1 basement, 0 main floor, 1 upstairs), which puts every room of that room's scan on that floor. `null` for a room puts it back to its doors. A room placed by hand goes on the floor of the room it sits beside and is never joined by a doorway guess. Answers `{"house", "layout", "plan_url"}`. |
| `GET /v1/scans/house/fixes` | `{"fixes": {room: ...}, "rooms": [{"name", "outline", "openings": [{"id", "kind", "a", "b", "leads_to"}], "objects": [{"id", "category", "outline"}]}]}`: the corrections made by hand, and what the scans put in each room, all in the whole-house plan's metres (`[x, z]`, as drawn). |
| `PUT /v1/scans/house/fixes` | `{"rooms": {"Library": {"hide": ["sofa_1"], "openings": [{"kind": "door", "a": [0, 0], "b": [1.6, 0], "leads_to": "Closet", "double": true}], "stairs": [{"a": [foot], "b": [top], "width": 0.9}], "items": [{"name": "Desk", "outline": [[x, z], ...], "under": false}], "spaces": [{"name": "Garage", "outline": [...]}], "label": [x, z], "title": "Library"}}}` corrects what a scan missed or got wrong on the whole-house plan. Each room given is replaced as a whole; `null` takes its corrections away. `walls` (`[{"a", "b"}]`) close a side of the room drawn open where there is a wall; its doors go in `openings`. `spaces` are places nobody scanned, drawn dashed. `label` moves the room's name and `title` shortens it on the drawing (`""` for none). Corrections move with the room; a new scan of it, or its areas drawn again, sets them aside with a note in `house.notes`. They change the drawing only, never the room plans or how rooms join. Answers `{"house", "fixes", "rooms"}`. Agent twins: `/v1/agent/scans/house/fixes`, `GET` with scope `scans.read`, `PUT` with `scans.layout`, home only. |
| `GET /v1/agent/scans`, `GET /v1/agent/scans/{id}/zip`, `GET /v1/agent/scans/{id}/result.zip` | Agent login with scope `scans.read`, home only (for the Mac tools). |

`Scan`:

```json
{"id": "scan_...", "client_id": "<manifest id>", "name": "Main floor", "by": "<person name>",
 "received_at": "2026-12-23T14:00:00Z", "bytes": 48211000, "status": "converting|ready|failed",
 "message": "one line when failed", "photos": 120, "object_photos": 31, "voice_notes": 4,
 "rooms": [{"name": "Entryway", "story": 0, "area_m2": 7.9, "stairs": 0,
            "doors": [{"id": "<door UUID>", "room_index": 0, "kind": "door|opening", "leads_to": "Basement stairs", "source": "voice"}]}],
 "plan_url": "/v1/scans/scan_.../plan.svg"}
```

## Converter entry point (server/hub/roomkit/pipeline.py)

```python
def convert(package_path: str, out_dir: str, *, door_links: list[dict] | None = None,
            names: list[dict] | None = None) -> dict
```

- `door_links`: `[{"room_index", "door_id", "leads_to", "leads_to_room_index", "outside", "position", "source"}]` (file links, user edits and voice links merged by the hub; a link with no `door_id` is matched to the door nearest `position`).
- Stair markers, `scanMode` and the manifest's `areas` are read from the package itself.
- `names`: `[{"room_index", "position": [x, y, z], "name"}]`, area or room names from voice ("this is the entryway"),
  used like named area markers.
- Writes `out_dir/<slug>/plan.json` per separated room, `out_dir/house.json` and `out_dir/plan.svg`.
- Returns `{"rooms": [{"name", "slug", "story", "area_m2", "stairs", "doors": [{"id", "room_index", "kind", "leads_to", "source"}]}], "svg": "plan.svg"}`.
- Pure Python standard library, no network.

## Who owns what (Dec 23 2026)

| Part | Owner |
|---|---|
| Hub routes, storage, voice interpretation (`hub/scans.py`, `hub/scanvoice.py`, `hub/routes/scans.py`) | upload thread |
| Converter (`server/hub/roomkit/*`, `pipeline.py`, room separation, stairs, door links), `scanner/tools`, `models/dollhouse/scanned` | upload thread (in progress), then the multi-room thread reviews and extends |
| Phone: hub sign-in and Send to hub, furniture crops, schema number, project signing, TestFlight | upload thread |
| Phone: Door and Stairs markers, Doors list, walkthrough mode | multi-room thread |
| Phone: voice notes (mic, transcription, `voicenotes.json`) | voice notes thread |
| Phone: fixes from the review | review thread |
