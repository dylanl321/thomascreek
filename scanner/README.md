# Room Scanner

A small iPhone app for scanning rooms of the house with LiDAR so they can be turned into the
stylized dollhouse models used by the Thomas Creek app. It's a separate app (bundle id
`me.dlewis.roomscanner`) and doesn't share code with `ios/`.

## How it works

1. **Say which room it is.** One line, typed or dictated with the keyboard mic, e.g.
   "Guest bath, through the door on the left wall of the bedroom." The room name comes from the
   first phrase ("Guest Bath").
2. **Scan.** Apple's RoomPlan coaching UI. The app takes photos on its own about every 1.5 s
   when the phone has moved or turned enough (up to 40 per room).
3. **Done.** RoomBuilder processes the room, colors are sampled from the photos, and a cartoony
   dollhouse preview appears that you can spin around.
4. **Send.** The share button sends the zip (AirDrop to the Mac, Save to Files, iCloud Drive).
   Every scan is also in Files › On My iPhone › Room Scanner (`Rooms/` unzipped, `Exports/` zips).

The screen stays awake while scanning, and Cancel asks first once there is something to lose.
On a saved scan, the **…** menu renames it (fixes a name the description got wrong; the zip is
rewritten, the folder id stays) or deletes it after a confirmation. The **ⓘ** button on the home
screen has scanning tips, space used and the app version.

**Next room** (optional) finishes the current room and keeps the same AR session, so rooms line up
automatically and are merged with StructureBuilder. The app then waits: walk to the next room (or up
or down the stairs) and tap **Start**, so the walk there isn't scanned into either room. The chip at
the top ("Room 3 · Kitchen") opens the list of rooms finished so far.

**Several rooms in one walk** (switch on the first screen) is the walkthrough mode: **New room**
starts the next room at once with no questions, as you step into it. Unnamed rooms take the name of
the first spot marked in them ("Room 2" otherwise), and the hub splits each pass further by its
walls and doors.

**Stairs.** The app watches the phone's height. Going up or down a floor (more than 1.7 m, held for
1.5 s) starts a new room on its own, because RoomPlan builds one floor per pass, and records both
ends of the stairs (`manifest.stairs`, `source: "auto"`). Each room records its floor in
`rooms[].level` (0 where the scan started, 1 one up, -1 one down). **Mark › Bottom/Top of the
stairs** marks the ends by hand.

**Doors.** Standing in a doorway, **Mark › Door to …** says where it goes ("Kitchen", "Basement
stairs", outside); the marker is tied to the nearest door RoomPlan built (within 1.5 m). After the
scan, **Doors** on the scan's page shows each room's plan with numbered doors and openings; pick
another room of the scan, Outside, or any name. Picking a room of the same scan joins the two
rooms through that door; any other name labels a place not scanned yet. Edits rewrite
`doorlinks.json` and re-zip the package.

**Mark › This room is…** (optional) names the spot you're standing in. In a big open space, stand in each part
and mark it ("Kitchen", "Dining nook"): the Mac tools split the space there. When the scan reaches
through a doorway into a hall or the next room, stand there and tap **Not this room**: the tools cut
that part off. If RoomPlan can't build one room of a multi-room session, that room is skipped with a
short notice, and its description, photos and markers go with it.

## Scan package (schema version 2)

| File | What it is |
| --- | --- |
| `manifest.json` | schema version, room name, the one-line description, timestamp, device, units (meters), coordinate system, room list, area markers (`areas`: name, camera position, room index, `exclude`), file list |
| `capturedroom.json` | RoomPlan `CapturedRoom` (Codable JSON). Extra rooms: `capturedroom_2.json`, … |
| `room.usdz` | RoomPlan parametric USDZ. Extra rooms: `room_2.usdz`, … |
| `structure.json`, `structure.usdz` | merged `CapturedStructure`, only when "Next room" was used |
| `photos/photo_NNN.jpg` | auto-captured camera frames (landscape sensor orientation) |
| `photos.json` | per photo: camera-to-world transform (4x4 column-major), intrinsics (3x3 column-major, full-res pixels), timestamp, room index |
| `colors.json` | sampled sRGB hex per wall, floor, door, window, opening and object, keyed by RoomPlan identifier. A photo only counts when it sees the room side of a surface and no furniture or wall is in the way |
| `objectphotos.json`, `objects/*.jpg` | schema 3: one crop per RoomPlan object (furniture, appliances, stairs) from the photo that sees it best (box fills 15-60% of the frame, central, from the front, close, not hidden by other objects or walls). Projected box plus 12% padding, turned upright, at most 1280 px, JPEG 0.85. `box` is in source-photo pixels. See `docs/upload-contract.md` |
| `worldmap.arworldmap` | `ARWorldMap` (NSKeyedArchiver) for relocalizing later scans |
| `thumbnail.png` | dollhouse preview render |
| `doorlinks.json` | which room each door or opening leads to: `{"links": [{"roomIndex", "doorId", "leadsTo", "leadsToRoomIndex", "outside", "position", "source": "user/marked/voice", "timestamp"}]}`. Manifest: `doorLinksFile`. Also `manifest.stairs` (`position`, `roomIndex`, `end`: bottom/top, `timestamp`, `source`: marked/auto), `manifest.scanMode` (`rooms`/`walkthrough`) and `rooms[].level`. Full contract: `scanner/docs/upload-contract.md` |

World space is RoomPlan/ARKit: meters, right-handed, +Y up, origin where the session started.

## Not in v1

- **LLM review.** `RoomScanner/Review/RoomReviewer.swift` defines the `RoomReviewer` protocol and
  `RoomReview` format (labels, materials, smart devices, questions only when unsure). The plan is
  to write `review.json` into the package and set `manifest.reviewFile`. Nothing calls it yet.
- Cloud upload and relocalizing with a saved world map. Rooms from different days are lined up on
  the Mac through their shared doorways instead (see below).

## From scan to dollhouse and floor plan

`scanner/tools/` (plain Python 3) turns scan zips into tidy dollhouse room plans, splits shared
spaces, trims doorway bleed, assembles the whole-house floor plan, and installs a room or the floor
plan into the Thomas Creek app's House tab. `models/dollhouse/scanned/` builds and exports the
three.js rooms. Start with `scanner/tools/README.md`.

## Build

```sh
brew install xcodegen
cd scanner && xcodegen && open RoomScanner.xcodeproj
```

TestFlight: `BUILD=4 scanner/scripts/upload_appstore.sh` on the Mac (bump `BUILD` each time; 0.2.0 (3)
is the first build, uploaded Nov 15). It signs and uploads with the App Store Connect API key in
`~/.appstoreconnect` (same layout as `ios/scripts/upload.sh`); the key needs the Admin role for
cloud-managed distribution signing. App Store Connect app "Thomas Creek Room Scanner" (id 6835111468),
internal TestFlight group "Family" with automatic distribution. `build_testflight.sh` is the older
variant that relies on the Apple ID signed in to Xcode.

The icon is drawn by `swift scripts/make_icon.swift RoomScanner/Assets.xcassets/AppIcon.appiconset/AppIcon.png`.
