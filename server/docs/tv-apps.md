# Putting an app on a TV through the hub

For any app that isn't Thomas Creek's own, on any Android TV that has joined the hub. An agent does all of it; nobody
has to approve the install (Dylan's choice, Dec 27 2026). Apple TVs can't take apps this way.

## What you need

- To be on the home network or home VPN.
- An agent login that holds `tv.apps`. It is a key that starts with `tcagent_`. Keep it in a file only you can read, and
  never print it or put it in a repository. See "A login for another project" below.
- A release APK, one file, signed (v2 or v3), under 200 MB. **Sign every version with the same key**: Android refuses
  an update signed with another one.
- A higher `versionCode` for every new version.

## The steps

Set `HUB` to the hub's address and `KEY` to the login.

1. See the TVs, and what was sent before:

   ```
   curl -s -H "Authorization: Bearer $KEY" "$HUB/v1/agent/tv-apps"
   ```

2. Send the app. `tv` is the TV's id (or its exact name), `name` is what people call the app:

   ```
   curl -s -X POST -H "Authorization: Bearer $KEY" --data-binary @app-release.apk \
     "$HUB/v1/agent/tv-apps?tv=TV_ID&name=Workshop"
   ```

   Add `&sha256=...` to have the hub refuse a file that was damaged on the way.

3. Repeat step 1 until your app's `state` is `installed` or `failed`. `message` says what happened, or what to do.

To update the app, do the same again with the new APK.

| State | Means |
| --- | --- |
| `queued`, `installing` | The hub is on it. |
| `waiting_tv` | The TV is off, asks to allow debugging, or has the app open. Tried every minute for a day. |
| `installed` | The TV reports the version you sent. |
| `failed` | `message` says why. Fix that and send it again. |
| `blocked` | An admin blocked this app on this TV. Stop and ask them. |

## Good to know

- An app that is open isn't closed under someone. With `&now=1` the hub updates it anyway and opens it again. Use it
  only for an app that is meant to stay on the screen, and never while someone is using it.
- Installing never opens the app. It appears on the TV's own home screen, and on Thomas Creek's unless that TV has a
  picked list of apps. On a kids' TV, a parent adds it in the launcher settings.
- The hub reaches the TV over network debugging. A TV that never allowed the hub shows "Allow debugging?" once; someone
  has to press Allow on it, with "Always allow" ticked.
- "Signed with another key" means a copy from elsewhere (a debug build, a cable install) is on the TV. An admin takes
  it off with the TV's settings, or with Take off the TV on the hub web page, which also deletes its data.
- The hub refuses Thomas Creek's own apps, Android's own packages and anything on the TVs' block list.

## Where Dylan sees it

The hub web page, TVs, Other apps: every app sent this way, by which login, with Block and Take off the TV. Every
install is also in the activity log.

## A login for another project

Give each project its own login that can do only this:

1. On the machine that will send the apps, make a key and its hash. Only the hash leaves the machine:

   ```
   (umask 077; printf 'tcagent_%s' "$(openssl rand -hex 32)" > ~/.tv-apps-key)
   printf %s "$(cat ~/.tv-apps-key)" | shasum -a 256
   ```

2. Add `workshop=tv.apps:THE_HASH` to `HUB_AGENT_LOGINS` in the hub's app on the NAS (comma between logins) and restart
   the hub. Or, inside the hub container: `hub agent-login create workshop --scopes tv.apps`, which prints the key once.
3. Turn it off any time on the hub web page, Security, Agent logins.
