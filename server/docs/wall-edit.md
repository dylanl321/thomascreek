# Changing a wall tablet's screen at the tablet (Dec 24 2026)

Hub: `hub/walledit.py`, `hub/routes/wall_edit.py`. App: `EditMode.kt`, tc-shared `WallEdit.kt` (wall 0.7.0).
The screens are the ones `/admin/wall` edits, with the same checks and the same list of earlier versions.

## Who may, and for how long

`screen.edit: true` in `GET /v1/wall/screen` says a press and hold on the bar at the bottom may open the editor. It
opens **locked**. "Ask" sends every grown-up's phone Approve and Not now; an admin can also allow it on the Wall tablets
page. A yes is for that one tablet, for 30 minutes after the last save, or until Done or 3 minutes without a touch. An ask lasts
5 minutes, a Not now holds for 5. A tablet in a child's room never gets `edit` and can't ask. No code to type on the
wall, since a child would soon know it.

## Calls

`?id=` names another screen, for an admin's own phone or test device only (it needs no yes).

- `GET /v1/wall/edit`: `{state: off|locked|waiting|declined|open, line?, left_s?}`. Ask again every 3 s while `waiting`.
  While `open` also: `id, name, rev, grid, note?, max_pages, max_tiles, icons[],`
  `pages[{ref, name, icon, background, tiles[{ref, tile, x, y, w, h, params?, access}]}]`,
  `gallery[{title, items[{key, tile, name, about?, w, h, params, access}]}]`,
  `options{tile: [{key, title, options[{id, title}]}]}`, `backgrounds[{key, name, background}]`,
  `versions[{id, at, by?}]` (at: epoch seconds, the moment it was replaced).
- `POST /v1/wall/edit/ask`, `POST /v1/wall/edit/done`.
- `POST /v1/wall/edit/previews` `{tiles: [{id, ref|key, w, h, set?}]}`, up to 24: `{tiles: {id: body}}`, the bodies of
  `GET /v1/wall/data`. A tile the app fills from `/v1/home` isn't in the answer.
- `PUT /v1/wall/edit` `{rev, pages: [{ref?, name, icon?, background?, tiles: [{ref|key, x, y, w, h, set?}]}]}`: the whole
  draft. `{id, rev, message}`. 409 `changed` when the screen was changed elsewhere since it was read.
- `POST /v1/wall/edit/restore` `{version}`.

The tablet never sends a tile's settings: a tile that was there goes by its `ref` (on any page, and more than once for a
copy), a new one by its gallery `key`. `set` is what was picked from `options`; `""` clears it. A page's `background` is a
`key`; left out, the page keeps the one it had by its `ref`.

## What it changes

The tablet's own screen, also while a house moment shows another. Its theme, screensaver, night, links, moments and
activities stay. A screen of another room, or the one every room without its own shows, is copied for this room at the
first save (`note` says so), so no other wall changes.

Every save here or on the page keeps what was there before, the last ten per screen (`wall.versions:<id>`). Putting one
back keeps the present one too.
