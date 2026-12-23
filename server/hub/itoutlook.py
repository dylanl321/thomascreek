"""House IT outlook: when the NAS fills up, which disks are wearing, and whether a backup was missed.

One line for admins, once a week in the House upkeep list (hub/selffix.py) and its Sunday reminder, so the NAS
doesn't surprise anyone. It only reads: nothing here changes the NAS, the backups or the off-site server.

Every CHECK_S the hub reads the NAS once and keeps the answer (`latest`), so the upkeep list and
GET /v1/nas/outlook cost nothing:

- **Storage**: each pool's used bytes are sampled (at most one sample every SAMPLE_EVERY_S, kept KEEP_DAYS). A
  straight line through the last FIT_DAYS of samples says when the pool reaches NEARLY_FULL (where ZFS slows
  down) and when it is full. The line needs MIN_SPAN_DAYS of samples first; before that the outlook says when
  the forecast starts.
- **Disks**: TrueNAS 25.10 has no SMART attribute API (no power-on hours, reallocated sectors or SSD wear level:
  checked on the live NAS Dec 23 2026). So a disk counts as wearing when ZFS counted read, write or checksum
  errors on it, when those counts grew since last week, when it ran hot over the past week
  (`disk.temperature_agg`), or when TrueNAS raised a SMART, temperature or disk alert for it.
- **Backups**: the local nightly copy of the hub's data to the HDDs (TrueNAS replication tasks: last run and
  state), and the off-site copy (the NAS app `hub-offsite-backup`, see hub/adapters/truenas.py and the infra
  notes): its last saved restic snapshot is read from the app's own log. Older than OFFSITE_LATE_S counts as
  missed.

Nothing here logs an address, a password or a repository path: only pool, disk and app names, counts and times.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.itoutlook")

KV_SAMPLES = "itoutlook.samples"
KV_ERRORS = "itoutlook.disk_errors"
KV_LATEST = "itoutlook.latest"
CHECK_S = 6 * 3600.0
FIRST_CHECK_S = 120.0
SAMPLE_EVERY_S = 12 * 3600.0
KEEP_DAYS = 400
FIT_DAYS = 90
MIN_SPAN_DAYS = 7.0
NEARLY_FULL = 0.90
SOON_DAYS = 90       # nearly full within this many days: warn
VERY_SOON_DAYS = 21  # nearly full within this many days: bad
ERRORS_WEEK_S = 7 * 86400.0
OFFSITE_LATE_S = 36 * 3600.0   # the off-site copy runs once a day; a day and a half is a missed one
LOCAL_LATE_S = 36 * 3600.0
# Hottest reading over the past week, by disk type: (warn, bad) in degrees C.
HOT = {"HDD": (50, 55), "SSD": (65, 70)}
DISK_ALERT = re.compile(r"smart|temperature|disk|zfs", re.I)
DEFAULT_OFFSITE_APP = "hub-offsite-backup"
# `restic snapshots --compact` prints a row per snapshot: "1a2b3c4d  2026-12-23 08:45:01  host  tags  size".
SNAPSHOT_ROW = re.compile(r"^\s*([0-9a-f]{8})\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\b")
SAVED = re.compile(r"\bsnapshot [0-9a-f]{8} saved\b")
FAILED = re.compile(r"\bbackup failed\b|\bFatal:", re.I)


# -- storage ---------------------------------------------------------------
def add_sample(samples: dict[str, list[list[float]]], pools: list[dict[str, Any]], now: float) -> bool:
    """Adds one [t, used, size] per pool when the last is old enough. True when anything was added."""
    added = False
    for p in pools:
        name, size, used = p.get("name"), p.get("size") or 0, p.get("allocated") or 0
        if not name or not size:
            continue
        rows = samples.setdefault(str(name), [])
        if rows and now - rows[-1][0] < SAMPLE_EVERY_S:
            continue
        rows.append([round(now), float(used), float(size)])
        added = True
    cutoff = now - KEEP_DAYS * 86400
    for name in list(samples):
        samples[name] = [r for r in samples[name] if r[0] >= cutoff]
    return added


def forecast(rows: list[list[float]], now: float) -> dict[str, Any]:
    """Growth per day and the days left to NEARLY_FULL and full, from a least-squares line.

    {used_pct, per_day (bytes), nearly_days, full_days, span_days, ready}; days are None when the pool isn't
    growing, or before MIN_SPAN_DAYS of samples (ready False)."""
    if not rows:
        return {"used_pct": None, "per_day": None, "nearly_days": None, "full_days": None, "span_days": 0.0,
                "ready": False}
    t_last, used, size = rows[-1]
    pct = round(100 * used / size, 1) if size else None
    recent = [r for r in rows if r[0] >= now - FIT_DAYS * 86400] or rows[-1:]
    span = (recent[-1][0] - recent[0][0]) / 86400
    out: dict[str, Any] = {"used_pct": pct, "per_day": None, "nearly_days": None, "full_days": None,
                           "span_days": round(span, 1), "ready": span >= MIN_SPAN_DAYS and len(recent) >= 4}
    if not out["ready"]:
        return out
    xs = [(r[0] - recent[0][0]) / 86400 for r in recent]
    ys = [r[1] for r in recent]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / var if var else 0.0
    out["per_day"] = round(slope)
    if slope <= 0:
        return out
    since = (now - t_last) / 86400
    nearly = (NEARLY_FULL * size - used) / slope - since
    full = (size - used) / slope - since
    out["nearly_days"] = max(0, round(nearly)) if used < NEARLY_FULL * size else 0
    out["full_days"] = max(0, round(full))
    return out


def _gb(n: float) -> str:
    n = abs(n)
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.0f} GB"


def _when(days: int, now: float, tz: ZoneInfo) -> str:
    if days <= 0:
        return "now"
    if days < 14:
        return f"in {days} days" if days > 1 else "tomorrow"
    d = datetime.fromtimestamp(now + days * 86400, tz)
    if days > 330:
        return d.strftime("%B %Y")
    return f"{d.strftime('%b')} {d.day}"


def storage_items(samples: dict[str, list[list[float]]], now: float,
                  tz: ZoneInfo) -> tuple[list[dict[str, Any]], list[str]]:
    """(items, words): one item per pool that will be nearly full soon, and a few words per pool for the line."""
    items: list[dict[str, Any]] = []
    words: list[str] = []
    for name in sorted(samples, key=lambda n: -(samples[n][-1][2] if samples[n] else 0)):
        rows = samples[name]
        f = forecast(rows, now)
        if f["used_pct"] is None:
            continue
        pct = round(f["used_pct"])
        if not f["ready"]:
            start = rows[0][0] + MIN_SPAN_DAYS * 86400 if rows else now
            words.append(f"{name} {pct}% full (forecast starts {_when(max(1, round((start - now) / 86400)), now, tz)})")
            level = "bad" if pct >= 95 else ("warn" if pct >= 90 else None)
            if level:
                items.append({"key": f"itoutlook:pool:{name}", "level": level, "title": f"{name} is {pct}% full",
                              "why": "ZFS slows down past 90%. Free space or add disks.", "short": "Nearly full"})
            continue
        nd, fd = f["nearly_days"], f["full_days"]
        if nd is None:
            words.append(f"{name} {pct}% full, not growing")
            continue
        if nd == 0:
            when_full = _when(fd, now, tz)
            words.append(f"{name} {pct}% full, full {when_full}")
            items.append({"key": f"itoutlook:pool:{name}", "level": "bad", "title": f"{name} is {pct}% full",
                          "why": f"Growing {_gb(f['per_day'])} a day, full {when_full}. ZFS slows down past 90%.",
                          "short": "Nearly full"})
            continue
        when = _when(nd, now, tz)
        words.append(f"{name} {pct}% full, 90% by {when}" if nd >= 14 else f"{name} {pct}% full, 90% {when}")
        if nd <= SOON_DAYS:
            items.append({"key": f"itoutlook:pool:{name}", "level": "bad" if nd <= VERY_SOON_DAYS else "warn",
                          "title": f"{name} reaches 90% {'by ' if nd >= 14 else ''}{when}",
                          "why": f"{pct}% full and growing {_gb(f['per_day'])} a day. Free space or plan more disks.",
                          "short": "Filling up"})
    return items, words


# -- disks -----------------------------------------------------------------
def disk_errors(pools: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """{disk: {pool, errors, status}} from the pools' topology (ZFS's own read/write/checksum counts)."""
    out: dict[str, dict[str, Any]] = {}
    for p in pools:
        for v in ((p.get("topology") or {}).get("data") or []):
            for d in (v.get("children") or [v]):
                name = d.get("disk")
                if not name:
                    continue
                st = d.get("stats") or {}
                out[str(name)] = {"pool": p.get("name"), "status": d.get("status"),
                                  "errors": sum(int(st.get(k) or 0) for k in ("read_errors", "write_errors",
                                                                             "checksum_errors"))}
    return out


def disk_items(found: dict[str, dict[str, Any]], kinds: dict[str, str], temps: dict[str, Any],
               alerts: list[dict[str, Any]], week_ago: dict[str, int]) -> tuple[list[dict[str, Any]], str]:
    """(items, words) for the disks in pools: one item per wearing disk, and a few words for the line."""
    items: list[dict[str, Any]] = []
    flagged: set[str] = set()
    for name in sorted(found):
        d = found[name]
        reasons: list[str] = []
        level = "warn"
        if d["status"] not in (None, "ONLINE"):
            reasons.append(f"ZFS says {str(d['status']).lower()}")
            level = "bad"
        if d["errors"]:
            grew = d["errors"] - int(week_ago.get(name, d["errors"]))
            reasons.append(f"{d['errors']} ZFS errors" + (f", {grew} new this week" if grew > 0 else ""))
            if grew > 0:
                level = "bad"
        t = temps.get(name) or {}
        hot = t.get("max")
        warn_at, bad_at = HOT.get(kinds.get(name, "HDD"), HOT["HDD"])
        if isinstance(hot, (int, float)) and hot >= warn_at:
            reasons.append(f"ran up to {round(hot)}°C this week")
            if hot >= bad_at:
                level = "bad"
        for a in alerts:
            if re.search(rf"\b{re.escape(name)}\b", a.get("formatted") or ""):
                reasons.append("TrueNAS alert: " + re.sub(r"<[^>]+>", " ", a.get("formatted") or "")[:140].strip())
                if a.get("level") in ("CRITICAL", "ALERT", "EMERGENCY"):
                    level = "bad"
        if reasons:
            flagged.add(name)
            items.append({"key": f"itoutlook:disk:{name}", "level": level,
                          "title": f"Disk {name} in {d['pool']} is wearing",
                          "why": "; ".join(reasons)[:300] + ". Order a spare.", "short": "Disk wearing"})
    total = len(found)
    if not total:
        return items, ""
    hottest = max((t.get("max") for n, t in temps.items() if n in found and isinstance(t.get("max"), (int, float))),
                  default=None)
    warm = f" (warmest {round(hottest)}°C)" if hottest is not None else ""
    if not flagged:
        return items, f"all {total} disks fine{warm}"
    return items, f"{len(flagged)} of {total} disks wearing"


# -- backups ---------------------------------------------------------------
def _ts(v: Any) -> float | None:
    if isinstance(v, dict) and "$date" in v:
        return float(v["$date"]) / 1000
    if isinstance(v, (int, float)):
        return float(v) / (1000 if v > 1e11 else 1)
    if isinstance(v, str) and v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    return None


def offsite_from_log(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """{last_ok, failed_at} from the off-site app's log: the newest snapshot row restic printed after a backup
    (its times are UTC; the container has no time zone), else the log time of a "snapshot … saved" line."""
    last_ok: float | None = None
    failed_at: float | None = None
    for ln in lines:
        text = str(ln.get("text") or "")
        m = SNAPSHOT_ROW.match(text)
        if m:
            t = datetime.strptime(m.group(2), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
            last_ok = max(last_ok or 0, t)
        elif SAVED.search(text):
            t2 = _ts(ln.get("t"))
            if t2:
                last_ok = max(last_ok or 0, t2)
        elif FAILED.search(text):
            t3 = _ts(ln.get("t"))
            failed_at = max(failed_at or 0, t3 or time.time())
    if failed_at and last_ok and failed_at < last_ok:
        failed_at = None
    return {"last_ok": last_ok, "failed_at": failed_at}


def _ago(seconds: float) -> str:
    h = seconds / 3600
    if h < 1:
        return "under an hour ago"
    if h < 36:
        return f"{round(h)} h ago"
    return f"{round(h / 24)} days ago"


def backup_items(offsite: dict[str, Any], local: list[dict[str, Any]],
                 now: float) -> tuple[list[dict[str, Any]], list[str]]:
    items: list[dict[str, Any]] = []
    words: list[str] = []
    state = offsite.get("state")
    last = offsite.get("last_ok")
    if state == "missing":
        pass  # no off-site app on this NAS: nothing to judge
    elif state in ("CRASHED", "STOPPED", "STOPPED_UNEXPECTEDLY"):
        items.append({"key": "itoutlook:offsite", "level": "bad", "title": "Off-site backup isn't running",
                      "why": f"The NAS app {offsite.get('app')} is {str(state).lower().replace('_', ' ')}"
                             + (f"; last copy {_ago(now - last)}" if last else "") + ".",
                      "short": "Backup stopped"})
        words.append("off-site backup stopped")
    elif last is None:
        if offsite.get("failed_at"):
            items.append({"key": "itoutlook:offsite", "level": "bad", "title": "Off-site backup is failing",
                          "why": "The last tries failed and its log shows no saved copy.", "short": "Backup failing"})
            words.append("off-site backup failing")
        elif state:
            words.append("off-site backup: no copy in its log yet")
    elif now - last > OFFSITE_LATE_S:
        items.append({"key": "itoutlook:offsite", "level": "bad", "title": "Off-site backup missed",
                      "why": f"The last copy left {_ago(now - last)}; it should run daily"
                             + (" and the last try failed" if offsite.get("failed_at") else "") + ".",
                      "short": "Backup missed"})
        words.append(f"off-site backup missed (last {_ago(now - last)})")
    else:
        words.append(f"off-site copy {_ago(now - last)}")
    bad_local = []
    for r in local:
        when = r.get("last_at")
        if not r.get("enabled"):
            continue
        if r.get("state") == "ERROR" or (when and now - when > LOCAL_LATE_S):
            bad_local.append(r)
    for r in bad_local:
        why = "Its last run failed" if r.get("state") == "ERROR" else f"It last ran {_ago(now - r['last_at'])}"
        items.append({"key": f"itoutlook:local:{r['name']}", "level": "bad", "title": f"Backup \"{r['name']}\" missed",
                      "why": why + ".", "short": "Backup missed"})
    if bad_local:
        words.append(f"{len(bad_local)} local backup{'s' if len(bad_local) > 1 else ''} missed")
    elif local:
        words.append("local copies on time")
    return items, words


def replication_rows(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in tasks or []:
        st = t.get("state") or {}
        job = t.get("job") or st.get("job") or {}
        state = st.get("state") or job.get("state")
        when = _ts(st.get("datetime")) or _ts((job or {}).get("time_finished"))
        out.append({"name": t.get("name") or f"task {t.get('id')}", "enabled": bool(t.get("enabled", True)),
                    "state": "ERROR" if state in ("ERROR", "FAILED") else state, "last_at": when})
    return out


def line(storage: list[str], disks: str, backups: list[str]) -> str:
    parts = [", ".join(storage[:2])] if storage else []
    if disks:
        parts.append(disks)
    parts.extend(backups)
    text = ". ".join(p[:1].upper() + p[1:] for p in parts if p)
    return (text + ".") if text else "No NAS readings yet."


class ITOutlook:
    """Reads the NAS every CHECK_S, keeps the outlook, and hands its problems to the House upkeep list."""

    def __init__(self, hub: "Hub"):
        self.hub = hub
        kept = hub.db.kv_get(KV_LATEST)
        self.latest: dict[str, Any] | None = kept if isinstance(kept, dict) else None
        self._task: asyncio.Task[None] | None = None

    # The House upkeep list (hub/selffix.py) calls this: fast, no network, the kept answer only.
    def upkeep_items(self, hub: "Hub", now: float) -> list[dict[str, Any]]:
        out = self.latest
        if not out:
            return []
        items = [dict(i, ref="thomascreek://nas", link="/admin") for i in out.get("items") or []]
        items.append({"key": "itoutlook:line", "level": "info", "title": out["line"], "why": "House IT outlook",
                      "ref": "thomascreek://nas", "short": "Outlook"})
        return items

    def config(self) -> dict[str, Any]:
        raw = (self.hub.config.truenas.extra or {}).get("outlook")
        return raw if isinstance(raw, dict) else {}

    async def read(self) -> dict[str, Any]:
        """Everything the outlook needs from the NAS, in one session (and the off-site app's log in a second)."""
        nas = self.hub.truenas
        async with nas.session() as (call, _ws):
            pools = await call("pool.query", [])
            disks = await call("disk.query", [[], {"select": ["name", "type", "pool"]}])
            alerts = await call("alert.list", [])
            try:
                repl = await call("replication.query", [])
            except Exception:  # noqa: BLE001 - a key without the replication role still gives the rest
                repl = []
            in_pools = [d["name"] for d in disks or [] if d.get("pool") and d.get("pool") != "boot-pool"]
            try:
                temps = await call("disk.temperature_agg", [in_pools, 7]) if in_pools else {}
            except Exception:  # noqa: BLE001 - older TrueNAS, or no sensors
                temps = {}
            app_name = str(self.config().get("offsite_app") or DEFAULT_OFFSITE_APP)
            apps = await call("app.query", [[["name", "=", app_name]]])
        offsite: dict[str, Any] = {"app": app_name, "state": "missing"}
        if apps:
            offsite["state"] = apps[0].get("state")
            try:
                got = await nas.logs(app_name, None, tail=400, wait_s=3.0)
                offsite.update(offsite_from_log(got.get("lines") or []))
            except Exception as exc:  # noqa: BLE001
                log.info("outlook: off-site log unread: %s", type(exc).__name__)
        return {"pools": pools or [], "disks": disks or [], "alerts": alerts or [], "replication": repl or [],
                "temps": temps if isinstance(temps, dict) else {}, "offsite": offsite}

    def build(self, raw: dict[str, Any], now: float) -> dict[str, Any]:
        db = self.hub.db
        tz = self.hub.policy.tz
        samples = db.kv_get(KV_SAMPLES) or {}
        pools = [p for p in raw["pools"] if p.get("name") != "boot-pool"]
        if add_sample(samples, pools, now):
            db.kv_set(KV_SAMPLES, samples)
        s_items, s_words = storage_items(samples, now, tz)

        found = disk_errors(pools)
        history = db.kv_get(KV_ERRORS) or {}
        week_ago = history.get("counts") or {}
        if now - float(history.get("t") or 0) >= ERRORS_WEEK_S or not history:
            db.kv_set(KV_ERRORS, {"t": now, "counts": {n: d["errors"] for n, d in found.items()},
                                  "prev": week_ago})
            week_ago = week_ago or {n: d["errors"] for n, d in found.items()}
        kinds = {str(d.get("name")): str(d.get("type") or "HDD") for d in raw["disks"]}
        open_alerts = [a for a in raw["alerts"]
                       if not a.get("dismissed") and DISK_ALERT.search(str(a.get("klass") or ""))]
        d_items, d_words = disk_items(found, kinds, raw["temps"], open_alerts, week_ago)

        b_items, b_words = backup_items(raw["offsite"], replication_rows(raw["replication"]), now)
        items = sorted(b_items + d_items + s_items, key=lambda i: 0 if i["level"] == "bad" else 1)
        return {"as_of": now, "line": line(s_words, d_words, b_words), "items": items,
                "pools": {n: forecast(r, now) for n, r in samples.items()},
                "offsite": {k: raw["offsite"].get(k) for k in ("app", "state", "last_ok", "failed_at")}}

    async def check(self, now: float | None = None) -> dict[str, Any] | None:
        if not self.hub.truenas.enabled:
            return None
        now = time.time() if now is None else now
        out = self.build(await self.read(), now)
        self.latest = out
        self.hub.db.kv_set(KV_LATEST, out)
        log.info("outlook: %d item(s)", len(out["items"]))
        return out

    def start(self) -> None:
        try:  # the House upkeep list may not be on this hub yet
            from . import selffix  # type: ignore[attr-defined]

            add = getattr(selffix, "add_upkeep_source", None)
            if add:
                add("IT outlook", self.upkeep_items)
        except ImportError:
            pass
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_CHECK_S)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the next pass tries again
                log.info("outlook check: %s", type(exc).__name__)
            await asyncio.sleep(CHECK_S)
