# Rooms from a plan

A small kit for drawing a room from its measured outline: `src/kit.js` makes the floor, walls, doors and windows,
`src/pieces.js` the furniture. One description gives two models of the same room:

- **phone**: the cutaway of `living-room/style.md`, with the two walls nearest the camera left out.
- **wall**: for the wall tablets, which walk all the way round. All walls, each showing only its inside.

`example.js` is a made-up room. **A real home's rooms never go in this repository.** Keep their file, and everything made
from it, outside (`OUT=folder`). They go to that home's hub and nowhere else.

```
cd models/dollhouse && npm install          # three
cd rooms                                    # Playwright with a Chromium is needed too
node tool.mjs shot example.js all phone     # pictures: phone|wall, dollhouse,close,top,back, all_on|all_off
node tool.mjs export example.js all         # out/glb
pip install usd-core
python3 pack.py out/glb out/rooms           # out/rooms/phone and out/rooms/wall
python3 ../../../server/tools/wall_model.py --rooms out/rooms/wall --out out/wall    # the tablets' meshes
```

Then, with an agent login that has `scans.layout`, at home:

- the iPhone's: `PUT /v1/agent/house-rooms/{id}` with a row of `out/rooms/phone/catalog.json` and that folder's files,
- the tablets': `PUT /v1/agent/wall/map/model/{key}` with `about` (the `.json`) and `mesh` (the `.bin`).

Write the outline in the metres of the house's plan, not the room's own: the tablets then stand the room in the house as
it was drawn. `area` is the Home Assistant area it belongs to; a hallway or closet without one has `key: 'scan:…'`, its id
on the wall map. `wallOnly: true` leaves a room off the phone.
