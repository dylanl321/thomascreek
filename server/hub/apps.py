"""One hub-owned directory of every app, system and feature screen in the Thomas Creek house app.

The hub decides which screens a person may see, what live status each card shows, which ones are pinned
(`fav.app`), how the rest are ordered from use (`uselog` `app:<id>`), and which `thomascreek://` links
the assistant and search may offer. The phone draws what this returns.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .policy import Subject

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.apps")

GROUPS: tuple[tuple[str, str], ...] = (
    ("house", "House & Places"),
    ("watch", "Watch & Music"),
    ("kitchen", "Kitchen & Food"),
    ("family", "Kids & Family"),
    ("systems", "You & Systems"),
)


@dataclass(frozen=True)
class AppSpec:
    id: str
    title: str
    detail: str
    symbol: str
    url: str
    group: str
    keywords: str
    cap: str | None = None
    roles: tuple[str, ...] | None = None
    feature: str | None = None
    caps: tuple[str, ...] = ()  # any one of these will do


# Every full-fledged system and feature screen in the app. Preserves existing search.py ids and deep links.
APPS: tuple[AppSpec, ...] = (
    # House & Places
    AppSpec("doors", "Doors and garage", "Garage doors and locks", "door.garage.closed",
            "thomascreek://doors", "house", "doors garage locks lock unlock", cap="doors"),
    AppSpec("cameras", "Cameras", "All cameras and recent events", "video.fill",
            "thomascreek://camera", "house", "cameras frigate live clips events", cap="cameras"),
    AppSpec("climate", "Climate", "Thermostats and steam shower", "thermometer.medium",
            "thomascreek://climate", "house", "climate thermostat heat cool temperature hvac", cap="climate.all"),
    AppSpec("house3d", "House in 3D", "Interactive rooms and map", "cube.transparent",
            "thomascreek://house3d", "house", "3d model house dollhouse map", roles=("admin", "adult")),
    AppSpec("appliances", "Appliances", "Washer, dryer, vacuums and steam", "washer.fill",
            "thomascreek://appliances", "house", "appliances washer dryer vacuum shower steam", cap="appliances"),
    AppSpec("outdoor", "Outdoor", "Sprinklers and irrigation", "drop.fill",
            "thomascreek://outdoor", "house", "outdoor irrigation sprinklers lawn water valves",
            cap="lights.all", roles=("admin", "adult", "tablet")),
    AppSpec("workshop", "Workshop", "3D printers", "printer.fill",
            "thomascreek://workshop", "house", "workshop printer printers 3d bambu print",
            cap="appliances", feature="workshop"),
    AppSpec("print-library", "Print library", "Saved 3D models to print", "cube.box.fill",
            "thomascreek://workshop/library", "house", "print library 3d models plates filament bambu",
            cap="appliances", feature="workshop"),
    AppSpec("holiday", "Holiday lights", "Show, looks and schedule", "sparkles",
            "thomascreek://holiday", "house", "holiday christmas lights show xlights looks",
            roles=("admin", "adult", "child", "tablet"), caps=("holiday.full", "holiday.looks", "holiday.pick")),
    AppSpec("controllers", "Show controllers", "Light controllers and health", "bolt.horizontal.circle.fill",
            "thomascreek://controllers", "house", "controllers falcon fpp holiday lights health", cap="holiday.full"),
    AppSpec("tree", "Christmas tree", "The tree's lights", "tree.fill",
            "thomascreek://tree", "house", "tree christmas lights wled",
            roles=("admin", "adult", "child", "tablet"), feature="tree"),
    AppSpec("weather", "Weather", "Now, hourly, 10 days and radar", "cloud.sun.fill",
            "thomascreek://weather", "house", "weather forecast rain radar temperature alerts"),
    AppSpec("leaving", "Leaving", "Lock up and turn things off", "key.horizontal.fill",
            "thomascreek://leaving", "house", "leaving leave lock up last out away", roles=("admin", "adult")),
    AppSpec("house-guide", "House guide", "How the house works, offline", "book.pages.fill",
            "thomascreek://house-guide", "house", "house guide manual breakers water shutoff fix",
            roles=("admin", "adult", "child"), feature="house_guide"),
    # Watch & Music
    AppSpec("guide", "TV guide", "Live TV, shows and movies on a TV", "play.tv.fill",
            "thomascreek://guide", "watch", "guide tv live channels shows movies watch",
            roles=("admin", "adult", "tablet")),
    AppSpec("watch", "Movies and shows", "Browse the library to play on a TV", "film.stack.fill",
            "thomascreek://watch", "watch", "watch library plex movies shows continue",
            roles=("admin", "adult", "child")),
    AppSpec("teams", "My teams", "Follow teams and their games", "sportscourt.fill",
            "thomascreek://teams", "watch", "teams sport sports games football nfl nba mlb f1 scores follow",
            roles=("admin", "adult")),
    AppSpec("music", "Music", "Speakers around the house", "hifispeaker.2.fill",
            "thomascreek://music", "watch", "music speakers sonos audio volume", cap="media.all"),
    AppSpec("intercom", "Intercom", "Announce on the speakers, call dinner", "megaphone.fill",
            "thomascreek://intercom", "watch", "intercom announce speakers dinner call broadcast",
            roles=("admin", "adult")),
    AppSpec("requests", "Requests", "Films and shows asked for", "tray.and.arrow.down.fill",
            "thomascreek://requests", "watch", "requests request jellyseerr ask", cap="media.request"),
    AppSpec("downloads", "Downloads and storage", "Films and shows saved on this phone", "arrow.down.circle.fill",
            "thomascreek://downloads", "watch", "downloads offline storage space saved",
            roles=("admin", "adult", "child")),
    AppSpec("ambiance", "Ambiance", "Ambient scenes and schedules on TVs", "sparkles.tv",
            "thomascreek://ambiance", "watch", "ambiance ambient scenes background tv screensaver",
            roles=("admin", "adult")),
    AppSpec("door-tv", "Door on the TV", "Doorbell alerts on the TVs", "bell.and.waves.left.and.right",
            "thomascreek://door-tv", "watch", "door doorbell tv alert picture", roles=("admin", "adult")),
    AppSpec("channel-health", "Channel health", "Live TV channel status", "antenna.radiowaves.left.and.right",
            "thomascreek://channel-health", "watch", "channel health live tv streams broken",
            roles=("admin", "adult")),
    # Kitchen & Food
    AppSpec("recipes", "Recipes", "Every recipe in Mealie", "book.fill",
            "thomascreek://recipes", "kitchen", "recipes cookbook mealie cooking",
            cap="family.view", roles=("admin", "adult", "tablet"), feature="recipes"),
    AppSpec("dinners", "Dinners", "This week's meal plan", "fork.knife",
            "thomascreek://dinners", "kitchen", "dinner dinners meals meal plan week tonight",
            cap="family.view", roles=("admin", "adult", "tablet")),
    AppSpec("shopping", "Shopping list", "Add and tick off", "cart.fill",
            "thomascreek://shopping", "kitchen", "shopping list groceries grocery",
            cap="shopping.add", roles=("admin", "adult", "tablet")),
    AppSpec("shop-meals", "Shop for meals", "Build a grocery list from meals", "list.bullet.clipboard",
            "thomascreek://shoplist", "kitchen", "shop meals grocery list ingredients builder",
            cap="shopping.add", roles=("admin", "adult")),
    AppSpec("kitchen", "Kitchen", "Ovens and timers", "oven.fill",
            "thomascreek://kitchen", "kitchen", "kitchen oven ovens preheat timer bake", cap="appliances"),
    AppSpec("feasts", "Holiday feasts", "Menus, prep and cooking timelines", "leaf.fill",
            "thomascreek://feasts", "kitchen", "feasts holidays thanksgiving menu prep cooking",
            cap="family.view", roles=("admin", "adult")),
    # Kids & Family
    AppSpec("kids-devices", "Kids' devices", "Pause, more time, schedules", "wifi",
            "thomascreek://kids", "family",
            "kids devices internet wifi pause bedtime screen time firewalla network", cap="network.manage"),
    AppSpec("kids-online", "Kids online", "What their devices used, in plain words", "network",
            "thomascreek://network", "family", "kids online network activity sites traffic firewalla",
            roles=("admin", "adult")),
    AppSpec("kids-ipads", "Kids' iPads", "Send shows, see what's on them", "ipad.and.arrow.forward",
            "thomascreek://kidsipads", "family", "kids ipads send shows youtube downloads", roles=("admin", "adult")),
    AppSpec("youtube", "YouTube for the kids", "Channels and videos saved for them", "play.rectangle.fill",
            "thomascreek://youtube", "family", "youtube kids channels videos",
            roles=("admin", "adult"), feature="youtube"),
    AppSpec("bedtimes", "Bedtimes", "Kids' night screen and bedtimes", "moon.stars.fill",
            "thomascreek://bedtimes", "family", "bedtime bedtimes kids sleep night", roles=("admin", "adult")),
    AppSpec("tv-bedtime", "Kids' TV", "Daily TV time limits and lock", "tv.and.mediabox",
            "thomascreek://tv-bedtime", "family", "kids tv bedtime daily limit lock", roles=("admin", "adult")),
    AppSpec("ratings", "Kids' ratings", "What each child may watch", "checkmark.shield.fill",
            "thomascreek://ratings", "family", "ratings age kids parental pg", roles=("admin", "adult")),
    AppSpec("chores", "Chores", "Jobs, stars and rewards", "star.fill",
            "thomascreek://chores", "family", "chores jobs stars rewards points",
            roles=("admin", "adult", "child")),
    AppSpec("calendar", "Calendar", "The family calendar", "calendar",
            "thomascreek://calendar", "family", "calendar schedule events today week",
            cap="family.view", roles=("admin", "adult", "tablet")),
    AppSpec("today", "Today", "The day's plan for the family", "sun.max.fill",
            "thomascreek://today", "family", "today plan schedule bus day", roles=("admin", "adult", "tablet")),
    AppSpec("trips", "Trips", "Plans, places and packing", "suitcase.rolling.fill",
            "thomascreek://trips", "family", "trips travel vacation packing holiday trek", cap="trips.view"),
    AppSpec("inventory", "Where things are", "Search the house inventory", "shippingbox.fill",
            "thomascreek://inventory", "family", "inventory homebox where things stuff find",
            cap="inventory.search", roles=("admin", "adult", "tablet"), feature="inventory"),
    AppSpec("guests", "Guest passes", "Let someone in for a while", "ticket.fill",
            "thomascreek://guests", "family", "guest guests pass visitor babysitter", cap="guests"),
    # You & Systems
    AppSpec("inbox", "Inbox and alert history", "Everything from the last 30 days", "bell.badge.fill",
            "thomascreek://inbox", "systems", "inbox alerts history notifications requests"),
    AppSpec("alert-settings", "Alert settings", "Choose what pings you", "bell.badge",
            "thomascreek://alert-settings", "systems", "alerts notifications push settings quiet hours",
            roles=("admin", "adult", "child")),
    AppSpec("routines", "Digest and routines", "Daily digest and learned routines", "wand.and.stars",
            "thomascreek://routines", "systems", "routines digest evening summary automation",
            roles=("admin", "adult", "child")),
    AppSpec("taste", "What you like to watch", "Genres and picks for you", "heart.text.square",
            "thomascreek://taste", "systems", "taste genres likes watch recommendations",
            roles=("admin", "adult", "child")),
    AppSpec("use", "What the house learned", "Most-used things and quiet offers", "hand.tap",
            "thomascreek://use", "systems", "learned habits taps favorites quiet",
            roles=("admin", "adult", "child")),
    AppSpec("suggestions", "Suggestions on Home", "Choose which smart cards appear", "sparkles.rectangle.stack",
            "thomascreek://suggestions", "systems", "suggestions smart cards home mute rules",
            roles=("admin", "adult", "child")),
    AppSpec("vpn", "Away from home", "Off, when I'm away, or always on", "lock.shield.fill",
            "thomascreek://vpn", "systems", "vpn wireguard remote tunnel away from home connect",
            roles=("admin", "adult")),
    AppSpec("profile", "Profile", "Your name, this device, appearance", "person.crop.circle",
            "thomascreek://profile", "systems", "me account settings phone appearance text size"),
    AppSpec("tv-setup", "TVs and remotes", "Add and manage TVs and boxes", "tv.badge.wifi",
            "thomascreek://tvs", "systems", "tvs remotes setup add apple tv android tv", cap="remotes.setup"),
    AppSpec("tv-fleet", "Thomas Creek TV fleet", "Install and update on all Android TVs",
            "square.and.arrow.down.on.square", "thomascreek://tvs/fleet", "systems",
            "fleet install update android tv apk", roles=("admin",)),
    AppSpec("pipeline", "Downloads in progress", "Sonarr and Radarr queue", "arrow.down.doc.fill",
            "thomascreek://pipeline", "systems", "pipeline downloading sonarr radarr queue", cap="pipeline"),
    AppSpec("systems", "Systems", "NAS, apps and services", "server.rack",
            "thomascreek://systems", "systems", "systems nas truenas apps services", cap="systems"),
    AppSpec("storage", "NAS and apps", "Pools, drives, alerts and apps", "externaldrive.fill.badge.checkmark",
            "thomascreek://nas", "systems", "storage nas truenas disk pool space drives scrub", cap="systems"),
    AppSpec("nas-apps", "NAS apps", "Start, stop, restart, logs", "shippingbox.and.arrow.backward.fill",
            "thomascreek://nas/apps", "systems", "apps docker containers restart logs truenas", cap="systems"),
    AppSpec("nas-updates", "App updates", "Update NAS apps", "arrow.triangle.2.circlepath.circle.fill",
            "thomascreek://nas/updates", "systems", "updates upgrade apps docker images", cap="systems"),
    AppSpec("people", "People and phones", "Roles, rooms and devices", "person.2.badge.key.fill",
            "thomascreek://people", "systems", "people phones devices roles permissions family", cap="people"),
    AppSpec("vpn-pool", "VPN configs", "WireGuard configs for phones", "key.fill",
            "thomascreek://vpnpool", "systems", "vpn wireguard pool configs firewalla", cap="people"),
    AppSpec("activity", "Activity", "Who did what", "clock.arrow.circlepath",
            "thomascreek://activity", "systems", "activity log history audit", cap="activity"),
    AppSpec("hidden-devices", "Hidden devices", "Clean up devices and set up rooms", "eye.slash",
            "thomascreek://hidden-devices", "systems", "hidden devices rooms cleanup layout", cap="home.layout"),
    AppSpec("devicenames", "Device names", "Approve plain names for devices", "character.cursor.ibeam",
            "thomascreek://devicenames", "systems", "device names rename tidy model", roles=("admin",)),
    AppSpec("upkeep", "House upkeep", "Chores for the house that can wait", "wrench.and.screwdriver.fill",
            "thomascreek://upkeep", "systems", "upkeep chores keys setup maintenance needs you", roles=("admin",)),
    AppSpec("brain", "House brain", "Background AI: cards, spend, run log", "sparkles",
            "thomascreek://brain", "systems", "brain ai spend cost claude", roles=("admin",)),
    AppSpec("hub-web", "Hub web page", "Sign in on a computer to add keys", "globe",
            "thomascreek://hubweb", "systems", "hub web page admin keys secrets computer", cap="systems"),
)

# What the dock on Home and "Jump to" in search show until a person has pinned or used anything.
STARTERS = ("recipes", "kids-devices", "shopping", "cameras", "doors", "trips")
DOCK = 6

BY_ID: dict[str, AppSpec] = {a.id: a for a in APPS}
BY_URL: dict[str, AppSpec] = {a.url: a for a in APPS}
_ALIAS_URLS: dict[str, str] = {
    "thomascreek://alerts": "inbox",
    "thomascreek://garage": "doors",
    "thomascreek://meals": "dinners",
    "thomascreek://sections": "recipes",
    "thomascreek://holidays": "feasts",
    "thomascreek://printer": "workshop",
    "thomascreek://printers": "workshop",
    "thomascreek://tv-guide": "guide",
    "thomascreek://sends": "kids-ipads",
    "thomascreek://sport": "teams",
    "thomascreek://announce": "intercom",
    "thomascreek://dinner": "intercom",
    "thomascreek://lastout": "leaving",
    "thomascreek://guestpass": "guests",
    "thomascreek://bedtime": "bedtimes",
    "thomascreek://kid-ratings": "ratings",
    "thomascreek://digest": "routines",
    "thomascreek://settings": "profile",
    "thomascreek://storage": "storage",
    "thomascreek://devices": "people",
    "thomascreek://irrigation": "outdoor",
    "thomascreek://christmas-tree": "tree",
    "thomascreek://all": "home",
}
_SAFE_URL_RE = re.compile(r"^thomascreek://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+$")


def _features(hub: "Hub", s: Subject) -> dict[str, dict[str, Any]]:
    feat = getattr(hub, "features", None)
    if feat is None:
        return {}
    try:
        return feat.for_subject(s)
    except Exception:  # noqa: BLE001 - optional metadata; never hide core apps if a feature probe fails
        return {}


def _is_visible(spec: AppSpec, s: Subject, caps: set[str], feats: dict[str, dict[str, Any]]) -> bool:
    if s.role == "pending":
        return False
    if spec.roles and s.role not in spec.roles:
        return False
    if spec.cap and spec.cap not in caps:
        return False
    if spec.caps and not caps & set(spec.caps):
        return False
    if spec.feature and feats.get(spec.feature, {}).get("hidden"):
        return False
    return True


def allowed(hub: "Hub", s: Subject, app_id: str) -> bool:
    """Whether `s` may see and pin `app_id`."""
    spec = BY_ID.get(app_id)
    if spec is None:
        return False
    caps = set(hub.policy.capabilities_for(s))
    return _is_visible(spec, s, caps, _features(hub, s))


def _live_detail(hub: "Hub", s: Subject, spec: AppSpec, snap: dict[str, Any],
                 feats: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """Compute a short live subtitle and tone ('ok'|'on'|'warn'|'off') from the in-memory snapshot only."""
    aid = spec.id
    devices = snap.get("devices") or []
    if aid == "doors":
        # At least as many as Home warns with, so the two can't disagree about a door.
        warned = sum(1 for x in hub.household.open_things() if x["kind"] in ("lock", "garage"))
        open_n = max(warned, sum(
            1 for d in devices if d.get("kind") in ("lock", "garage") and d.get("available", True)
            and ((d.get("state") or {}).get("open") or (d.get("state") or {}).get("locked") is False)))
        if open_n:
            return (f"{open_n} open", "warn")
        silent = sum(1 for d in devices if d.get("kind") in ("lock", "garage") and not d.get("available", True))
        return (f"{silent} not answering", "warn") if silent else ("All closed", "off")
    if aid == "cameras":
        cams = snap.get("cameras") or []
        return (f"{len(cams)} live", "ok") if cams else (spec.detail, "off")
    if aid == "climate":
        temps = [
            float(st["current_temp"])
            for d in devices
            if d.get("kind") == "climate" and d.get("available", True)
            and (st := d.get("state") or {}).get("current_temp") is not None
        ]
        if temps:
            return (f"{round(sum(temps) / len(temps))}° inside", "ok")
        return (spec.detail, "off")
    if aid == "appliances":
        apps_list = snap.get("appliances") or []
        door_open = next((a for a in apps_list if a.get("door_open")), None)
        if door_open:
            return (f"{door_open.get('name') or 'Door'} open", "warn")
        running = sum(1 for a in apps_list if a.get("running"))
        running += sum(1 for d in devices if d.get("kind") == "shower" and (d.get("state") or {}).get("on"))
        if running > 0:
            return (f"{running} running", "on")
        return ("All off", "off") if apps_list else (spec.detail, "off")
    if aid == "outdoor":
        on = sum(1 for d in devices if d.get("kind") == "valve" and (d.get("state") or {}).get("on"))
        return ("Running", "on") if on else (spec.detail, "off")
    if aid in ("workshop", "print-library"):
        printers = snap.get("printers") or []
        if aid == "workshop":
            feat = feats.get("workshop") or {}
            if feat.get("state") == "setup":
                return (str(feat.get("detail") or "Not set up"), "warn")
            printing = next((p for p in printers if p.get("state") == "printing"), None)
            if printing:
                job = printing.get("job") or {}
                pct = job.get("progress")
                label = str(job.get("name") or printing.get("name") or "Printing")
                return (f"{label} · {pct}%" if pct is not None else label, "on")
            if any(p.get("state") == "done" for p in printers):
                return ("Print done", "ok")
            if any(p.get("state") == "paused" for p in printers):
                return ("Paused", "warn")
            if printers and all(p.get("online") is False for p in printers):
                return ("Offline", "warn")
            if printers:
                return ("Ready", "off")
        return (spec.detail, "off")
    if aid == "weather":
        wx = snap.get("weather") or {}
        temp = wx.get("temp")
        if temp is not None:
            cond = str(wx.get("condition") or "").strip()
            line = f"{round(float(temp))}°" + (f" · {cond}" if cond else "")
            return (line, "ok")
        return (spec.detail, "off")
    if aid == "music":
        playing = sum(
            1 for d in devices
            if d.get("kind") == "speaker" and (d.get("state") or {}).get("state") == "playing"
        )
        return (f"{playing} playing", "on") if playing else ("All quiet", "off")
    if aid == "kitchen":
        oven = next((d for d in devices if d.get("kind") == "oven" and (d.get("state") or {}).get("on")), None)
        if oven:
            st = oven.get("state") or {}
            temp = st.get("temp") or st.get("target_temp")
            return (f"{round(float(temp))}° on" if temp is not None else "Running", "on")
        return (spec.detail, "off")
    if aid == "dinners":
        dinner = (snap.get("today") or {}).get("dinner") or {}
        title = dinner.get("title")
        return (str(title), "ok") if title else (spec.detail, "off")
    if aid in ("recipes", "youtube", "tree", "inventory", "house-guide"):
        feat = feats.get(spec.feature or "") or {}
        state = feat.get("state")
        if state == "setup":
            return (str(feat.get("detail") or spec.detail), "warn")
        if feat.get("detail"):
            return (str(feat["detail"]), "off")
        count = feat.get("count")
        if aid == "recipes" and isinstance(count, int) and count > 0:
            return (f"{count} saved", "off")
        if aid == "youtube" and isinstance(count, int) and count > 0:
            return (f"{count} channel{'s' if count != 1 else ''}", "off")
        return (spec.detail, "off")
    if aid in ("systems", "storage", "nas-apps"):
        apps_info = (snap.get("systems") or {}).get("apps") or {}
        crashed = int(apps_info.get("crashed") or 0)
        if crashed > 0:
            return (f"{crashed} crashed", "warn")
        total = apps_info.get("total")
        if aid == "storage" and isinstance(total, int) and total > 0:
            return (f"{total} apps running", "off")
        return (spec.detail, "off")
    if aid == "nas-updates":
        apps_info = (snap.get("systems") or {}).get("apps") or {}
        updates = int(apps_info.get("updates") or 0)
        return (f"{updates} update{'s' if updates != 1 else ''}", "warn") if updates > 0 else ("Up to date", "off")
    return (spec.detail, "off")


def _visible_specs(hub: "Hub", s: Subject) -> tuple[list[AppSpec], dict[str, dict[str, Any]]]:
    caps = set(hub.policy.capabilities_for(s))
    feats = _features(hub, s)
    return [spec for spec in APPS if _is_visible(spec, s, caps, feats)], feats


def directory(hub: "Hub", s: Subject) -> dict[str, Any]:
    """Full directory for `GET /v1/apps`: pinned, frequent (from uselog), and grouped apps with live details."""
    visible, feats = _visible_specs(hub, s)
    snap: dict[str, Any] = {}
    if s.role != "pending":
        try:
            snap = hub.home.snapshot(s)
        except Exception:  # noqa: BLE001 - fall back to static subtitles if the snapshot builder fails
            log.warning("apps: no live status, the home snapshot failed", exc_info=True)
            snap = {}

    pinned_ids = list(hub.settings.favorite_ids(s, "app")) if s.person_id else []
    pinned_set = set(pinned_ids)

    entries: dict[str, dict[str, Any]] = {}
    for spec in visible:
        detail, tone = _live_detail(hub, s, spec, snap, feats)
        entries[spec.id] = {
            "id": spec.id,
            "title": spec.title,
            "detail": detail,
            "about": spec.detail,
            "keywords": spec.keywords,
            "symbol": spec.symbol,
            "url": spec.url,
            "group": spec.group,
            "tone": tone,
            "pinned": spec.id in pinned_set,
        }

    pinned = [entries[aid] for aid in pinned_ids if aid in entries]

    owner = f"person:{s.person_id}"[:80] if s.person_id else None
    use = getattr(hub, "uselog", None)
    frequent: list[dict[str, Any]] = []
    if use is not None and owner is not None:
        for aid in use.top(owner, "app", 10):
            if aid in entries and aid not in pinned_set:
                frequent.append(entries[aid])
            if len(frequent) >= 6:
                break

    groups: list[dict[str, Any]] = []
    for gid, gtitle in GROUPS:
        gids = [spec.id for spec in visible if spec.group == gid]
        if not gids:
            continue
        if use is not None and owner is not None:
            gids = use.order(owner, "app", gids, pins=pinned_ids)
        groups.append({"id": gid, "title": gtitle, "items": [entries[i] for i in gids]})

    # The first few: pinned, then used most, then a starter set, then the rest of the list. Always filled: one star or
    # one opened screen must not leave the dock with a single app. More than are shown, so the phone still has enough
    # when a star is taken off before it reads the list again.
    order = [*(e["id"] for e in pinned + frequent), *STARTERS, *(spec.id for spec in visible)]
    dock = [entries[aid] for aid in dict.fromkeys(order) if aid in entries][:len(pinned) + DOCK]
    return {"pinned": pinned, "frequent": frequent, "groups": groups, "dock": dock}


def for_search(hub: "Hub", s: Subject) -> list[dict[str, Any]]:
    """Visible screens with keywords and symbols for `hub/search.py`."""
    visible, _ = _visible_specs(hub, s)
    return [
        {
            "id": spec.id,
            "title": spec.title,
            "subtitle": spec.detail,
            "url": spec.url,
            "keywords": spec.keywords,
            "symbol": spec.symbol,
        }
        for spec in visible
    ]


def assistant_catalog(hub: "Hub", s: Subject) -> str:
    """Compact screen directory for the assistant's `open_screen` tool, filtered to what `s` may open."""
    visible, _ = _visible_specs(hub, s)
    return "\n".join(f"- {spec.title}: {spec.url}  # {spec.detail}" for spec in visible)


def plain_url(url: str) -> str:
    """A link as Ask may offer it: the screen or thing only. Whatever comes after it (`?code=` signs a browser in to
    the hub page) is for the app's own pushes and QR codes, never for a link a model wrote."""
    return re.split(r"[?#]", url, maxsplit=1)[0]


def url_allowed(hub: "Hub", s: Subject, url: str) -> tuple[bool, str | None, str | None]:
    """Validate a `thomascreek://` link for `s`. Returns `(allowed, title, symbol)`."""
    if not url or not _SAFE_URL_RE.match(url) or s.role == "pending":
        return False, None, None
    parsed = urlsplit(url)
    if parsed.scheme != "thomascreek":
        return False, None, None

    host = (parsed.netloc or "").lower()
    segs = [p for p in parsed.path.split("/") if p]
    parts = ([host] if host else []) + segs
    if not parts:
        return True, "Home", "house.fill"

    base_url = "thomascreek://" + "/".join(parts)
    caps = set(hub.policy.capabilities_for(s))
    feats = _features(hub, s)

    # Exact screen match or alias match (ignoring query string).
    spec = BY_URL.get(base_url) or (BY_ID.get(_ALIAS_URLS[base_url]) if base_url in _ALIAS_URLS else None)
    if spec is not None:
        return ((True, spec.title, spec.symbol) if _is_visible(spec, s, caps, feats) else (False, None, None))

    head = parts[0]
    kid = s.role == "child"
    grown_up = s.role in ("admin", "adult")
    home = hub.home

    if head in ("home", "apps", "all"):
        return True, "Apps" if head != "home" else "Home", "square.grid.3x3.fill" if head != "home" else "house.fill"
    if head == "weather":
        return True, "Weather", "cloud.sun.fill"
    if head in ("room", "rooms", "dollhouse") and len(parts) > 1:
        if s.role == "guest":
            return False, None, None
        rid = parts[1]
        if head == "room":
            vis = home.visible_areas(s)
            if rid in home.areas:
                if vis is not None and rid not in vis:
                    return False, None, None
                return True, str(home.areas[rid].get("name") or rid), "square.split.2x2"
            return False, None, None
        if not grown_up:
            return False, None, None
        if head == "rooms":
            group = next((g for g in home.snapshot(s).get("groups") or [] if g.get("id") == rid), None)
            return (True, str(group.get("name") or rid), "square.split.2x2") if group else (False, None, None)
        if rid not in hub.house_rooms.of():
            return False, None, None
        return True, rid.replace("_", " ").title(), "cube.transparent"
    if head == "device" and len(parts) > 1:
        eid = "/".join(parts[1:])
        d = home.device(eid, s)
        if d is None:
            return False, None, None
        return True, str(d.get("name") or eid), "lightbulb.fill"
    if head in ("camera", "event"):
        if "cameras" not in caps:
            return False, None, None
        if len(parts) > 1 and head == "camera":
            cid = parts[1]
            # Only a camera that exists and that this person may see.
            if cid not in hub.camera_sense.allowed_cameras(s):
                return False, None, None
            name: str | None = None
            try:
                from .routes.cameras import camera_list

                if hub.frigate.enabled:
                    name = next((str(c.get("name")) for c in camera_list(hub) if c.get("id") == cid and c.get("name")),
                                None)
            except Exception:  # noqa: BLE001 - fall back to formatted id if Frigate isn't reachable
                name = None
            return True, name or cid.replace("_", " ").title(), "video.fill"
        return True, "Cameras" if head == "camera" else "Camera clip", "video.fill"
    if head in ("doors", "garage"):
        return (True, "Doors and garage", "door.garage.closed") if "doors" in caps else (False, None, None)
    if head == "climate":
        if "climate.all" in caps or (len(parts) > 1 and "climate.own_room" in caps):
            return True, "Climate", "thermometer.medium"
        return False, None, None
    if head == "person" and len(parts) > 1:
        if not grown_up:
            return False, None, None
        pid = parts[1]
        row = hub.db.one("SELECT name FROM people WHERE id=?", [pid])
        if not row:
            return False, None, None
        return True, str(row.get("name") or "Person"), "person.crop.circle"
    if head in ("trip", "trips"):
        if "trips.view" not in caps:
            return False, None, None
        return True, "Trip" if len(parts) > 1 else "Trips", "suitcase.rolling.fill"
    if head in ("recipe", "recipes"):
        if "family.view" not in caps and not kid:
            return False, None, None
        if head == "recipe" and len(parts) > 1:
            return True, parts[1].replace("-", " ").title(), "book.fill"
        return True, "Recipes", "book.fill"
    if head == "feasts":
        if "family.view" not in caps or not grown_up:
            return False, None, None
        return True, "Holiday feasts", "leaf.fill"
    if head in ("kitchen", "oven"):
        return (True, "Kitchen", "oven.fill") if "appliances" in caps else (False, None, None)
    if head == "remote" and len(parts) > 1:
        if s.role == "guest":
            return False, None, None
        eid = "/".join(parts[1:])
        d = home.device(eid, s)
        if d is not None:
            return True, str(d.get("name") or "Remote"), "appletvremote.gen4"
        known = eid in (hub.tv_app.tvs() or {})
        return (True, "Remote", "appletvremote.gen4") if grown_up and known else (False, None, None)
    if head == "tvs":
        if len(parts) > 1 and parts[1] == "fleet":
            return (True, "Thomas Creek TV fleet", "square.and.arrow.down.on.square") if s.role == "admin" else (
                False, None, None
            )
        return (True, "TVs and remotes", "tv.badge.wifi") if grown_up else (False, None, None)
    if head == "nas":
        if "systems" not in caps:
            return False, None, None
        if len(parts) > 2 and parts[1] == "app":
            return True, parts[2], "server.rack"
        return True, "NAS and apps", "server.rack"
    if head == "house-guide":
        if s.role not in ("admin", "adult", "child") or feats.get("house_guide", {}).get("hidden"):
            return False, None, None
        return True, "House guide", "book.pages.fill"
    if head == "media" and len(parts) > 1 and parts[1] == "requests":
        if "media.request" in caps or s.role in ("admin", "adult", "child"):
            return True, "Requests", "tray.and.arrow.down.fill"
        return False, None, None
    if head == "media" and len(parts) > 1 and parts[1] == "ask":
        return (True, "Ask for something", "plus.circle.fill") if "media.request" in caps else (False, None, None)
    if head == "sport" and len(parts) > 1 and grown_up:
        return True, "My teams", "sportscourt.fill"
    if head == "hubweb":
        return (True, "Hub web page", "globe") if "systems" in caps else (False, None, None)

    return False, None, None
