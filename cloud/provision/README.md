# TCTV provisioning server

A small server for **TCTV outside the house**: the hub-free build of the TV app
(`thomascreek-tv`, built with `-Ptctv.distribution=outside`). On start such a TV asks this server which
playlists to load, by its device id, and keeps what it has when the server can't be reached.

## How a TV gets its lists

1. TCTV starts and signs a small request with its own key: `POST /v1/device` with its id
   (`mac:aa:bb:cc:dd:ee:ff`, or `aid:<hex>` where the system hides the network address, which is most
   Android 11+ TVs) and a short code worked out from the id (`Z1R-4QY`), shown on the TV's screen. When Android
   exposes the card address it rides along in an optional `mac` field even when the id is `aid:…`; that extra
   field is display information only, never an identity or a substitute for the signature.
2. A TV the server doesn't know is added as **waiting**, with no playlists or provider credentials. Its first key is
   kept: a later ask for the same id with another key (a reinstall, "clear data", or someone who knows the address)
   gets no lists: the TV shows its code as waiting and the admin page shows **Accept new key** with the asker's model.
   Accepting moves the id to the new key; Reset key forgets both, and the next TV to ask keeps the id.
3. On the admin page, a discovered TV shows **Adopt & save**. Name it and give it one or more playlists (an Xtream
   login or an M3U address, kept once and given to as many TVs as needed), apps and launcher settings. Mark one list
   **main**: the TV shows that one; the others are in its Settings > Playlists. Saving with no list, app or launcher
   leaves it waiting. The page shows the card address for a `mac:…` id, otherwise the TV's optional reported address,
   otherwise "address hidden by the TV".
4. The TV answers `ready` with the lists and loads them. It asks again every 6 hours and on each start (a
   waiting TV every 30 s while its setup screen is open). A list taken away here, or a TV switched off,
   leaves the TV the next time it asks. Lists the person added by hand on the TV are never touched.

TVs can also be added before they ever call, by their network address.

## Apps, updates and the launcher

- **Apps** (admin page, Apps): upload an APK. The server reads its package, name and version from the file and
  keeps it under `STATE_DIR/apks`, served at `/apk/<sha256>.apk` (the address is the file's checksum; the TV
  checks it again). An uploaded TCTV (`TCTV_PACKAGE`, default `me.dlewis.tctv`) becomes the update for every TV
  older than it, unless the TV is held back. Other apps are installed only on the TVs ticked for them.
- **Release upload**: `curl -H "Authorization: Bearer $RELEASE_TOKEN" -F apk=@app.apk <server>/v1/release`
  does the same as an upload on the page, for a release script. Off unless `RELEASE_TOKEN` is set.
- **Launcher** (per TV): TCTV as the home screen, which of the TV's apps show as tiles, and "only these apps".
  The TV reports its apps and version with every ask, so the page offers the apps the TV really has.

## Activation panel logins

The admin page can turn a **new** M3U login from an activation panel's reseller API into an ordinary Xtream
playlist. Set `PANEL_API_URL` to the panel's HTTPS API endpoint and `PANEL_API_KEY` to the reseller key on the
server (in Coolify, not in the app or this repository). Then **Activation panel → Pull new login** makes one
explicit `action=new` request, reads the username and password from the returned M3U address, saves them as a
playlist, and can assign that playlist to a TV in the same step. Giving a newly discovered waiting TV its
first login also adopts it, so that case requires the separate **Adopt the waiting TV** tick. It can spend
panel credit, so it happens only when that form is submitted; `PANEL_SUB` (1, 3, 6 or 12 months), `PANEL_PACK`
and `PANEL_NOTE` set its defaults.
**Check panel connection** calls only the read-only `reseller_info` operation. The key is never rendered, sent
to the TV, or included in an application error or log line.

The documented reseller API has no operation to list existing usernames and passwords: `device_info` needs the
username and password already and its example masks the password. To use a login you already hold, enter it in
**Playlists** as an Xtream login. Do not enable request logging for this service's outbound panel calls; the
panel protocol carries the API key and returned credentials in URL query parameters.

## Run it

Environment:

| Name | Default | |
|---|---|---|
| `ADMIN_PASSWORD` | (none) | Required for `/admin`. Set it in Coolify; never in the repository. |
| `STATE_DIR` | `/data` | SQLite database and the cookie secret. Keep it on a volume. |
| `TRUST_PROXY` | `1` | Client address = last hop of `X-Forwarded-For` (Traefik). `0` when exposed directly. |
| `RELEASE_TOKEN` | (none) | Enables `POST /v1/release`. Set it in Coolify; never in the repository. |
| `PUBLIC_URL` | (request) | The https address used in APK links, when the proxy hides it. |
| `TCTV_PACKAGE` | `me.dlewis.tctv` | Which uploaded package is TCTV itself (its updates). |
| `MAX_WAITING` | `200` | Unknown TVs kept before new ones are turned away. |
| `PANEL_API_URL` | (none) | The panel's HTTPS API endpoint. Panel creation stays off until this and the key are set. |
| `PANEL_API_KEY` | (none) | Reseller API key. Server-only; never in the app, page HTML, or logs. |
| `PANEL_SUB` | `12` | New-login subscription: `1`, `3`, `6` or `12` months. |
| `PANEL_PACK` | `all` | New-login package id, or `all`. |
| `PANEL_NOTE` | (none) | Optional note stored with a newly created panel login. |
| `PORT` | `8080` | |

Coolify: a Dockerfile application from this folder (`cloud/provision`), port 8080, a persistent volume on
`/data`, HTTPS on its own domain. Lists carry provider logins, so it must be served over HTTPS only.

## Safety notes

- The admin page signs in with one password (5 tries per 5 minutes per address), a 12-hour cookie
  (HttpOnly, Secure, SameSite=Strict) and a form token on every change. Passwords and M3U addresses are never
  shown back on the page.
- `/v1/device` checks the TV's ECDSA P-256 signature over `tctv-provision:<id>:<ts>`, a clock within 10
  minutes, and refuses a signature it has seen before; 30 asks per minute per address.
- Nothing logs a login, a password, a list address or a key. TVs are logged by their short code.
- Panel API calls happen only inside the authenticated admin actions. The reseller key and any returned M3U
  credentials are excluded from error messages; new-login creation is never a connectivity check or a side effect
  of rendering the admin page.

Tests: `server/tests/test_cloud_provision.py` (part of the hub suite and `scripts/premerge.sh`).
