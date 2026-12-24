# Music on the wall tablets (Dec 24 2026)

The Music page: every speaker in the house, what plays on it, how loud, which play together, and the library to pick
from. Hub: `hub/wallmusic.py`, `hub/routes/wallmusic.py`, the tile in `hub/wallcards.py`. App: `MusicPage.kt`, parsed by
`WallMusic.kt` in `:tc-shared`. The rest of the wall's contract is in `wall.md`.

- Opens as `music:` (this tablet's own room) or `music:<speaker id>`. The app draws it (`hub/wallpages/music.py` is None).
- For the household's own devices at home that may use every speaker (`media.all`); 403 for a child or a kids' tablet:
  music isn't sorted by age.
- Every POST goes through the house's rules, activity log and practice mode, as `media.command`, `media.volume`,
  `media.play` or `speaker.group`.

## Where it comes from

A speaker is Home Assistant's own player for it (Sonos, HEOS). Music Assistant has a second player for the same speaker,
with the same unique id: the hub starts music through that one and steers it while Music Assistant itself plays. A speaker
without that twin has volume, groups and the buttons, and `library: false`. The library, search and the songs in a list are
Music Assistant's.

## Reads

`GET /v1/wall/music`. The `wall_music` event on `/v1/events` says to read it again.

```json
{"title": "Music", "line": "Ice · Snow in Office, and 1 more", "mine": "media_player.office",
 "sleep_min": [15, 30, 45, 60, 90],
 "groups": [{"id": "media_player.office", "name": "Office + 1", "members": ["media_player.office", "media_player.den"],
   "state": "playing", "title": "Ice", "artist": "Snow", "album": "Winter", "art_url": "/v1/...", "line": "Ice · Snow",
   "buttons": [{"key": "prev", "title": "Previous song"}, {"key": "pause", "title": "Pause"}],
   "position_s": 50, "position_age_s": 20, "duration_s": 200, "seek": true, "shuffle": false, "repeat": "off",
   "volume": 30, "sleep_s": 840, "everywhere": "Play in 3 more rooms?"}],
 "speakers": [{"id": "media_player.office", "name": "Office", "group": "media_player.office", "volume": 30,
   "muted": false, "kind": "sonos", "line_in": true, "library": true}]}
```

- `groups`: everything that plays as one, playing first. A speaker alone is a group of one. `state`: `playing`, `paused` or
  `idle` (also what was paused over two hours ago). `line` is always there.
- What a group can't do is left out: no `seek` is no dragging, no `shuffle` or `repeat` is no button.
- The place now is `position_s + position_age_s` when it came, and runs on from there while playing.
- `room_id`: the room it stands in, as in `GET /v1/wall/map`, so the page can offer the house itself to pick a room from.
  None: no room is known for it.
- `kind`: only speakers of the same kind can play together. None: this one can't at all.
- `everywhere`: the question to ask before every quiet speaker joins. Missing when there is none.

| read | answer |
|---|---|
| `/library` | `{rows: [{id, title, items: [{ref, kind, title, line, art_url?}]}], pending, line?}`. `pending`: ask again in 2 s. |
| `/search?q=` | `{q, rows, line?}`, at least two letters |
| `/item?ref=` | an item with `plays: [{how, title}]`, `kept`, `items?` (its songs) |
| `/art/{key}` | a cover, at most 480 px. Its address never changes what it shows. |

A `ref` is only good when the hub gave it.

## Presses

Each answers `{ok, message?, dry_run?, now}` with `now` as the first read, so the tablet needn't ask again.

| POST | body |
|---|---|
| `/play` | `{speaker, ref, how, inside?}`. `how`: `now`, `shuffle`, `next`, `add`, `like` (goes on with music like it). `inside`: the list a song was pressed in, which goes on after it. |
| `/press` | `{speaker, key, position_s?, on?}`. `key`: `play`, `pause`, `next`, `prev`, `seek`, `shuffle`, `repeat`, `mute`, `everywhere`, `apart`, `line_in` |
| `/volume` | `{speaker, volume, group?}`. `group`: the whole group moves by the same amount, so the mix stays. |
| `/together` | `{speaker, speakers[]}`: exactly these play what `speaker` plays. |
| `/move` | `{speaker, to}`: goes along to another room and stops here. |
| `/sleep` | `{speaker, minutes}`: pauses by itself. 0 takes it back. |
| `/keep` | `{ref, on}`: the "Kept on the wall" row of every tablet. Answers `{ok, kept, message}`. |

"Everywhere" leaves alone every room that has its own sound on, and says so.

## The tile

`music`, 4 x 3: what this room hears, else what plays elsewhere, with its buttons. `params.player` names the speaker by name
or id; without it, the one in the tablet's room. A tap opens the page there. The card has no picture and no rows, because the app then
leaves out the words and the buttons; what else plays is its `line`. In the starter screens it stands on the first page of
Basement and Any room (in place of `now_playing`), Kitchen and Master.
