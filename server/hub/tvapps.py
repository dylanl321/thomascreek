"""Other apps on the Android TVs, put there by the hub (Dylan, Dec 27 2026: "we need a clear and defined process").

The hub always installed Thomas Creek TV itself (hub/tvapp_builds.py). This is for every other app, for example one
another project made for the workshop's TV. One path, whoever asks:

  1. An agent login with the `tv.apps` scope sends the APK and names the TV (routes/tvapps.py). Nobody has to allow it
     first: Dylan chose "Agents install without asking" (Dec 27 2026).
  2. The hub installs it over network debugging, checks the version the TV reports, and says how it went.
  3. A later version goes the same way. Android refuses it when it is signed with another key.
  4. Every install is in the activity log and on the hub web page (/admin/devices/apps), where an admin can block an
     app on a TV or take it off.

What the hub refuses at the door: an unsigned app, our own apps (they have their own release path), Android's own
packages, anything on the TVs' block list, and an app an admin blocked on that TV.

It never removes an app to make room for another, and never closes an app someone has open unless the sender says so
(`now`), and then it opens it again. A TV that is off or busy is tried again for a day.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import apkinfo, tvstate
from .tvapp_common import MAX_APK, AdbResult, TvAppError, signer_certificates

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.tvapps")

KV = "tv.apps"
RETRY_S = 60.0
GIVE_UP_S = 86400.0
OURS = "me.dlewis.thomascreek"
ANDROIDS_OWN = ("com.android.", "com.google.android.", "android.")
# States: queued, installing, waiting_tv (off or busy, tried again), installed, failed, blocked (by an admin).
OPEN = ("queued", "installing", "waiting_tv")


def check_file(path: Path) -> tuple[apkinfo.ApkInfo, str, str, int]:
    """(what the app is, its signer, its SHA-256, its size) of an uploaded APK. Runs off the loop."""
    data = path.read_bytes()
    if len(data) > MAX_APK:
        raise TvAppError(413, "too_large", "The app is bigger than 200 MB")
    try:
        info = apkinfo.read(data)
        signer = signer_certificates(data)[0]
    except Exception as exc:  # noqa: BLE001 - the file comes from outside; any trouble reading it is the same answer
        raise TvAppError(400, "bad_apk", f"That isn't an app the hub can install: {str(exc)[:160]}") from None
    return info, signer, hashlib.sha256(data).hexdigest(), len(data)


def plain_failure(out: str) -> str:
    """The TV's refusal in words an agent or a person can act on."""
    if "UPDATE_INCOMPATIBLE" in out:
        return ("The TV already has this app signed with another key. Someone has to remove that copy on the TV first; "
                "the hub never removes an app to make room.")
    if "VERSION_DOWNGRADE" in out:
        return "The TV already has a newer version. Raise versionCode and send it again."
    if "INSUFFICIENT_STORAGE" in out:
        return "The TV is out of space."
    if "NO_MATCHING_ABIS" in out:
        return "The app isn't built for this TV's processor. Include armeabi-v7a and arm64-v8a."
    if "OLDER_SDK" in out:
        return "The TV's Android is older than the app allows (minSdk)."
    if "TEST_ONLY" in out:
        return "This is a test-only build. Build the APK without testOnly and send it again."
    if "timed out" in out:
        return "The TV didn't finish the install in five minutes. It may be asking something on its screen."
    return f"The TV refused the install: {out[-200:]}"


class TvApps:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.dir: Path = hub.tv_app.dir.parent / "tvapps"
        self._task: asyncio.Task[None] | None = None
        self._runs: dict[str, asyncio.Task[None]] = {}
        self._turn: dict[str, asyncio.Lock] = {}  # one install at a time per TV

    # -- what is stored --------------------------------------------------------------------------------------------
    def rows(self) -> dict[str, dict[str, Any]]:
        return dict(self.hub.db.kv_get(KV) or {})

    def _save(self, rows: dict[str, dict[str, Any]]) -> None:
        self.hub.db.kv_set(KV, rows)

    def _update(self, key: str, **fields: Any) -> dict[str, Any] | None:
        rows = self.rows()
        if key not in rows:
            return None
        rows[key].update(fields, changed_at=time.time())
        self._save(rows)
        return rows[key]

    def file(self, sha: str) -> Path:
        return self.dir / f"{sha}.apk"

    def incoming(self) -> Path:
        import secrets

        self.dir.mkdir(parents=True, exist_ok=True)
        return self.dir / f"{secrets.token_hex(8)}.part"

    def _keep(self, tmp: Path, sha: str) -> None:
        tmp.replace(self.file(sha))  # a rename in the same folder

    def _prune(self) -> None:
        """Only files some row still needs stay on disk."""
        if self._runs:
            return
        keep = {f"{r['want']['sha256']}.apk" for r in self.rows().values() if r["state"] != "blocked"}
        for path in self.dir.glob("*.apk"):
            if path.name not in keep:
                path.unlink(missing_ok=True)

    def public(self, key: str, row: dict[str, Any]) -> dict[str, Any]:
        want = row["want"]
        return {"key": key, "package": row["package"], "name": row["name"], "tv": row["tv"], "tv_name": row["tv_name"],
                "state": row["state"], "message": row.get("message"), "version_code": want["version_code"],
                "version_name": want["version_name"], "sha256": want["sha256"], "size": want["size"],
                "sent_by": want["by"], "sent_at": want["at"], "installed": row.get("installed")}

    def listing(self) -> list[dict[str, Any]]:
        return sorted((self.public(k, r) for k, r in self.rows().items()), key=lambda r: -float(r["sent_at"]))

    def packages_on(self, tv_id: str) -> list[str]:
        """Apps put on this TV through the hub, for its home screen."""
        return [r["package"] for r in self.rows().values()
                if r["tv"] == tv_id and r["state"] != "blocked" and r.get("installed")]

    def tvs(self) -> list[dict[str, Any]]:
        """The Android TVs an app can go on."""
        joined = self.hub.tv_app.tvs()
        return [{"id": r["id"], "name": str(r["name"]), "room": r.get("room_name"), "ip": joined[r["id"]].get("ip")}
                for r in tvstate.rows(self.hub, include_test=True) if not r["apple"] and not r["copy_of"]]

    def find_tv(self, wanted: str) -> dict[str, Any]:
        wanted = wanted.strip()
        tvs = self.tvs()
        hits = [t for t in tvs if t["id"] == wanted] or [t for t in tvs if wanted and t["ip"] == wanted] or [
            t for t in tvs if t["name"].lower() == wanted.lower()]
        if len(hits) != 1:
            names = ", ".join(sorted(t["name"] for t in tvs)) or "none yet"
            raise TvAppError(404 if not hits else 409, "no_tv" if not hits else "which_tv",
                             f"{'No Android TV' if not hits else 'More than one TV'} called that. Use an id from GET "
                             f"/v1/agent/tv-apps. TVs: {names}")
        return hits[0]

    # -- sending an app --------------------------------------------------------------------------------------------
    async def submit(self, tmp: Path, *, tv: str, name: str | None, by: str, now: bool = False,
                     sha256: str | None = None) -> tuple[str, dict[str, Any]]:
        """Take an uploaded APK for one TV and start putting it on."""
        info, signer, sha, size = await asyncio.to_thread(check_file, tmp)
        if sha256 and sha256.strip().lower() != sha:
            raise TvAppError(400, "bad_hash", f"The file that arrived has SHA-256 {sha}, not the one you gave")
        self._may_be_sent(info.package)
        # Nothing below awaits, so two uploads can't both see the same old row.
        target = self.find_tv(tv)
        key = f"{info.package}@{target['id']}"
        rows = self.rows()
        row = rows.get(key)
        at = time.time()
        if row and row["state"] == "blocked":
            raise TvAppError(403, "blocked", "An admin blocked this app on this TV. Only they can change that, on the "
                                             "hub web page under TVs, Other apps.")
        have = (row or {}).get("installed") or {}
        if info.version_code < int(have.get("version_code") or 0):
            raise TvAppError(409, "older", f"The TV has version code {have['version_code']}; this is "
                                           f"{info.version_code}. Raise versionCode.")
        label = re.sub(r"\s+", " ", name or "").strip()[:60]
        self._keep(tmp, sha)
        row = {**(row or {}), "package": info.package, "tv": target["id"], "tv_name": target["name"],
               "name": label or (row or {}).get("name") or info.package, "signer": signer,
               "state": "queued", "changed_at": at, "tried_since": at, "message": "On its way to the TV.",
               "want": {"sha256": sha, "size": size, "version_code": info.version_code, "at": at, "by": by, "now": now,
                        "version_name": info.version_name, "permissions": list(info.permissions)}}
        rows[key] = row
        self._save(rows)
        self._prune()
        self.kick(key)
        return key, self.public(key, row)

    def _may_be_sent(self, package: str) -> None:
        from .tvfleet import kill_list

        low = package.lower()
        if low.startswith(OURS) or package == self.hub.tv_app.cfg.package:
            raise TvAppError(409, "own_app", "Thomas Creek's own apps are released from their repository, not here")
        if low.startswith(ANDROIDS_OWN):
            raise TvAppError(409, "system_app", "Android's own packages can't be replaced from here")
        if package in kill_list(self.hub)["packages"]:
            raise TvAppError(409, "blocked", "This app is on the TVs' block list, so the TV would remove it again")

    # -- the admin's side -----------------------------------------------------------------------------------------
    def block(self, key: str, by: str | None) -> None:
        """No more of this app on this TV. What is on the TV stays until it is taken off."""
        if self._update(key, state="blocked", message="Blocked by an admin.") is None:
            raise TvAppError(404, "not_found", "That app isn't on the list")
        self.hub.db.log("tvapps.block", "ok", target=key, params={"by": by}, source="admin")
        self._prune()

    def unblock(self, key: str, by: str | None) -> None:
        row = self.rows().get(key)
        if row is None or row["state"] != "blocked":
            raise TvAppError(404, "not_found", "That app isn't blocked")
        self._update(key, state="installed" if row.get("installed") else "failed",
                     message="Agents may send it again.")
        self.hub.db.log("tvapps.unblock", "ok", target=key, params={"by": by}, source="admin")

    def retry(self, key: str) -> None:
        row = self.rows().get(key)
        if row is None or row["state"] == "blocked":
            raise TvAppError(404, "not_found", "That app isn't allowed on this TV")
        if not self.file(row["want"]["sha256"]).is_file():
            raise TvAppError(409, "no_file", "The hub no longer has the file. Send the app again.")
        self._update(key, state="queued", message="Trying again.", tried_since=time.time())
        self.kick(key)

    async def remove(self, key: str, by: str | None) -> None:
        """Take the app off the TV (its data goes too) and off the list."""
        row = self.rows().get(key)
        if row is None:
            raise TvAppError(404, "not_found", "That app isn't on the list")
        async with self._turn.setdefault(row["tv"], asyncio.Lock()):
            serial, why = await self._reach(row["tv"])
            if serial is None:
                raise TvAppError(409, "offline", why)
            r = await self.hub.tv_app.adb.uninstall(serial, row["package"])
            still = await self.hub.tv_app.adb.installed_version(serial, row["package"])
        if still is not None:
            raise TvAppError(502, "not_removed", f"The TV kept the app: {r.out[-160:]}")
        rows = self.rows()
        rows.pop(key, None)
        self._save(rows)
        self._prune()
        self.hub.db.log("tvapps.remove", "ok", target=key, params={"by": by}, source="admin")

    # -- putting it on the TV --------------------------------------------------------------------------------------
    def kick(self, key: str) -> None:
        if key in self._runs:
            return
        task = asyncio.create_task(self._run(key))
        self._runs[key] = task

        def done(t: asyncio.Task[None]) -> None:
            self._runs.pop(key, None)
            if not t.cancelled() and t.exception() is not None:
                log.warning("tv app %s: %s", key, type(t.exception()).__name__)

        task.add_done_callback(done)

    async def _reach(self, tv_id: str) -> tuple[str | None, str]:
        """(adb address, "") for this TV, or (None, what someone has to do)."""
        app = self.hub.tv_app
        tv = app.tvs().get(tv_id) or {}
        ip = tv.get("ip")
        if not ip or tv.get("status") != "approved":
            return None, "The TV isn't on the hub any more."
        if not app.adb.available:
            return None, "The hub can't run adb."
        if ip in app.boxes():
            state = (await app.refresh_box(ip)).get("state")
            serial = app._serial(ip)
        else:
            serial = app._serial(ip)
            state = await app.adb.connect(serial)
            port = (await app.wireless_ports(ip)).get("connect_port") if state == "offline" else None
            if port:
                serial = f"{ip}:{int(port)}"
                state = await app.adb.connect(serial)
        if state == "ok":
            return serial, ""
        if state == "needs_allow":
            return None, "The TV asks about debugging. Press Allow on it, with Always allow ticked."
        return None, "The TV doesn't answer. Turn it on, with network debugging on in Developer options."

    async def _run(self, key: str) -> None:
        while True:
            row = self.rows().get(key)
            if row is None or row["state"] not in OPEN:
                return
            sha = row["want"]["sha256"]
            async with self._turn.setdefault(row["tv"], asyncio.Lock()):
                state, message = await self._install(key, row)
            fresh = self.rows().get(key)
            if fresh is None or fresh["state"] not in OPEN:
                return  # blocked or taken off meanwhile
            if fresh["want"]["sha256"] != sha:
                continue  # a newer file arrived during the install: that one next
            if state == "waiting_tv" and time.time() - float(row["tried_since"]) > GIVE_UP_S:
                state, message = "failed", f"Tried for a day. {message}"
            self._update(key, state=state, message=message)
            if state != "waiting_tv":
                self.hub.db.log("tvapps.install", "ok" if state == "installed" else "error", target=key, source="hub",
                                params={"version": row["want"]["version_name"], "by": row["want"]["by"]},
                                detail=None if state == "installed" else message)
            return

    async def _install(self, key: str, row: dict[str, Any]) -> tuple[str, str]:
        adb, package, want = self.hub.tv_app.adb, row["package"], row["want"]
        path = self.file(want["sha256"])
        if not path.is_file():
            return "failed", "The hub no longer has the file. Send the app again."
        serial, why = await self._reach(row["tv"])
        if serial is None:
            return "waiting_tv", why
        have = await adb.installed_version(serial, package)
        done = row.get("installed") or {}
        if have == want["version_code"] and done.get("sha256") == want["sha256"]:
            return "installed", "This version was on the TV already."
        on_screen = have is not None and await adb.in_foreground(serial, package)
        if on_screen and not want["now"]:
            return "waiting_tv", ("The app is open on the TV. It updates once it's closed; send it with "
                                  "now=1 to not wait.")
        now_row = self.rows().get(key)  # an admin may have blocked it while the TV was answering
        if now_row is None or now_row["state"] not in OPEN:
            return "failed", "Blocked by an admin."
        self._update(key, state="installing", message="Installing.")
        r: AdbResult = await adb.install(serial, path)
        if r.code != 0 or "Success" not in r.out:
            return "failed", plain_failure(r.out)
        got = await adb.installed_version(serial, package)
        if got != want["version_code"]:
            return "failed", f"The TV said yes but reports version code {got}, not {want['version_code']}."
        self._update(key, installed={"version_code": want["version_code"], "version_name": want["version_name"],
                                     "sha256": want["sha256"], "at": time.time()})
        if on_screen and not await adb.open_app(serial, package):
            return "installed", "Installed. The app was open and had to close; open it again on the TV."
        return "installed", "Installed, and the TV reports the new version."

    # -- background -----------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._runs.values()) if t is not None]
        self._task = None
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(RETRY_S)
            try:
                for part in self.dir.glob("*.part"):  # an upload cut off by a restart
                    if time.time() - part.stat().st_mtime > 3600:
                        part.unlink(missing_ok=True)
                for key, row in self.rows().items():
                    if row["state"] in OPEN:
                        self.kick(key)
            except Exception as exc:  # noqa: BLE001 - next minute again
                log.warning("tv apps: %s", type(exc).__name__)
