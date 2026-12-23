# Room Scanner: package v3 and hub upload contract

Dec 23 2026. Dylan wants scans to go straight from the app to the hub (no AirDrop), furniture photos for
designing, stairs, doors assigned to rooms, one walk through several rooms split automatically, and spoken notes
while scanning ("this door leads to the basement stairs", "this is the entryway", "these are two glass doors").

## Package additions (schemaVersion 3, all optional: readers treat a missing file as none)

| File | Manifest field | Body |
|---|---|---|
| `objectphotos.json` + `objects/<objectId>.jpg` | `objectPhotosFile` | `{"photos": [{"id": "<RoomPlan object UUID>", "roomIndex": 0, "category": "sofa", "file": "objects/<id>.jpg", "sourcePhoto": "photos/0007.jpg", "box": [x0, y0, x1, y1], "score": 0.83}]}`. `box` is in source-photo pixels. One best crop per object; objects never seen clearly have no entry. |
| `voicenotes.json` | `voiceNotesFile` | `{"notes": [{"text": "this door leads to the basement stairs", "timestamp": 123.4, "roomIndex": 0, "position": [x, y, z], "forward": [x, y, z]}]}`. World space, metres, same frame as the captured rooms. `forward` is the camera's viewing direction (ARKit camera -Z) as a unit vector. Transcribed on the phone. |
| `doorlinks.json` | `doorLinksFile` | `{"links": [{"roomIndex": 0, "doorId": "<RoomPlan door or opening UUID>", "leadsTo": "Basement stairs", "source": "user"}]}`. `source` is `user` (picked in the app) or `voice`. `leadsTo` is a free name; when it equals another scanned room's name the two rooms are joined through that door. |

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
| `DELETE /v1/scans/{id}` | Admin only. |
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

- `door_links`: `[{"room_index", "door_id", "leads_to", "source"}]` (file links, user edits and voice links merged by the hub).
- `names`: `[{"room_index", "position": [x, y, z], "name"}]`, area or room names from voice ("this is the entryway"),
  used like named area markers.
- Writes `out_dir/<slug>/plan.json` per separated room, `out_dir/house.json` and `out_dir/plan.svg`.
- Returns `{"rooms": [{"name", "slug", "story", "area_m2", "stairs", "doors": [{"id", "room_index", "kind", "leads_to", "source"}]}], "svg": "plan.svg"}`.
- Pure Python standard library, no network.
