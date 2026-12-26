# PlayStation helper

A small service beside the hub that speaks Sony's Remote Play protocol: it wakes a PlayStation, puts it in rest mode
and presses its buttons over the home network. No HDMI is involved, so the console's HDMI Device Link can stay off.

- **Licence: GPL-3.0** (`LICENSE`), because it is built on [pyremoteplay](https://github.com/ktnrg45/pyremoteplay). The
  rest of this repository is MIT: the hub only talks to this service over HTTP and contains none of its code.
- It listens on `127.0.0.1:10311` and nowhere else, and keeps nothing: the hub sends the console's address and keys with
  each call and stores them in its own vault.
- Deployed as `playstation` in `server/compose.yaml`. Without it the wall's PlayStation tile only shows on and off.

| Call | Body | Answer |
|---|---|---|
| `GET /health` | | `{ok}` |
| `GET /sign-in` | | `{url}`: Sony's own sign-in page |
| `POST /account` | `{address}`: the page Sony ends on | `{account, name}` |
| `POST /pair` | `{host, account, pin}` | `{keys}` |
| `POST /wake` | `{host, keys}` | `{ok}` |
| `POST /rest` | `{host, keys}` | `{ok}` once it rests |
| `POST /press` | `{host, keys, button}` | `{ok}` |
| `POST /leave` | | `{ok}`: closes the session |

`keys` is what `/pair` gave: `{id, type, data}`. A refusal is a 4xx or 5xx with `{error}`, one sentence to show.

A press needs a Remote Play session. The first one opens it (a few seconds) and it closes 45 seconds after the last
press. A console takes one such session at a time, so a phone or a PlayStation Portal that is connected comes first.
