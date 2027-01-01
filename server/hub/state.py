"""The Hub object: wires config, vault, database, adapters and services."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import secrets
import ssl
import time
from pathlib import Path
from typing import Any

import aiomqtt

from .actions import ActionRunner
from .artwork import Artwork
from .dvr import Dvr
from .assistant import Assistant
from .alerts import STALE_S, Alerts
from .camerasense import CameraSense
from .adapters.cameras import Frigate, mqtt_to_event, parse_frigate_mqtt
from .settings import PersonSettings
from .smart import Smart
from .adapters.family import FamilyBoard, Homebox, Mealie, ShowPlayer
from .adapters.firewalla import Firewalla
from .wallscreens import WallScreens
from .wallactivity import WallActivity
from .wallcameras import WallCameras
from .wallhouse import WallHouse
from .wallfootage import WallFootage
from .walldevices import WallDevices
from .walledit import WallEdit
from .wallkids import WallKids
from .walllights import WallLights
from .wallradar import WallRadar
from .playstation import PlayStation
from .projector import Projector
from .wallmap import WallMap
from .wallmedia import WallMedia
from .wallmusic import WallMusic
from .wallpages import WallPages
from .wallpicture import WallPicture
from .wallsignals import WallSignals
from .wallsleep import WallSleep
from .wallfamily import FamilyPages
from .wallnotes import WallNotes
from .wallon import WallOn
from .walltiles import WallTiles
from .walltimers import WallTimers
from .adapters.homeassistant import HomeAssistant
from .adapters.media import Arr, Jellyseerr, Plex
from .adapters.trips import Trek
from .adapters.truenas import TrueNAS
from .appupdate import AppUpdates
from .config import Config, data_dir
from .crypto import TokenIssuer
from .db import DB
from .downloads import Downloads
from .sends import Sends
from .youtube import YouTube
from .events import EventBus
from .home import HomeModel
from .household import Household
from .notify import Notifier
from . import testkeys
from .policy import WALL_PLATFORM, Policy, Subject
from .push import APNs
from .onepassword import OnePasswordSync
from .kitchen import Kitchen
from .bambu import Workshop
from .speech import Speech
from .houseguide import HouseGuide
from .houserooms import HouseRooms
from .holidays import Holidays
from .treelights import TreeLights
from .bambu_cloud import BambuCloud
from .timers import Timers
from . import tvnights
from .tvfleet import sweep
from .vault import Vault
from .vpn import Vpn
from .vpn_pia import Pia

log = logging.getLogger("hub")

SIGNING_SECRET = "hub.token_signing_key"


class Hub:
    def __init__(self, config: Config, vault: Vault, db: DB):
        self.config = config
        self.vault = vault
        self.db = db
        if not vault.has(SIGNING_SECRET):
            vault.set(SIGNING_SECRET, secrets.token_urlsafe(48))
        self.tokens = TokenIssuer(str(vault.require(SIGNING_SECRET)), config.hub.id, config.hub.access_token_ttl_s)
        cp = config.child_policy
        self.policy = Policy(timezone=config.hub.timezone, bedtime=cp.bedtime,
                             climate_min=cp.climate_min, climate_max=cp.climate_max)
        self.bus = EventBus()
        self.holidays = Holidays(self)  # everything Christmas, shown by date (hub/holidays.py)
        self.policy.away = self.holidays.away
        self.ha = HomeAssistant(config.home_assistant, vault)
        self.frigate = Frigate(config.frigate, vault)
        self._frigate_seen: dict[str, dict[str, Any]] = {}
        self._frigate_primed = False
        self.frigate_ws_on = False  # Frigate's websocket feed is connected (_frigate_ws)
        from .frigatewatch import FrigateWatch

        self.frigate_watch = FrigateWatch(self)
        from .selffix import SelfFix

        self.self_fix = SelfFix(self)  # fix first, tell after; House upkeep
        from .needsyou import NeedsYou

        self.needs_you = NeedsYou(self)
        from .itoutlook import ITOutlook

        self.it_outlook = ITOutlook(self)
        from .downloadwatch import DownloadWatch

        self.download_watch = DownloadWatch(self)
        from .mediapipe import MediaPipe

        self.mediapipe = MediaPipe(self)  # every title from "asked for" to "ready to watch" (hub/mediapipe.py)
        from .mediafix import MediaFix

        self.media_fix = MediaFix(self)
        self.plex = Plex(config.plex, vault)
        self.jellyseerr = Jellyseerr(config.jellyseerr, vault)
        self.sonarr = Arr("sonarr", config.sonarr, vault)
        self.radarr = Arr("radarr", config.radarr, vault)
        from .adapters.pipeline import Prowlarr, Seedbox, SeedSync

        self.prowlarr = Prowlarr(config.prowlarr, vault)
        self.seedbox = Seedbox(config.seedbox, vault)
        self.seedsync = SeedSync(config.seedsync, vault)
        self.truenas = TrueNAS(config.truenas, vault)
        self.mealie = Mealie(config.mealie, vault)
        self.homebox = Homebox(config.homebox, vault)
        self.family_board = FamilyBoard(config.family_board, vault)
        self.trek = Trek(config.trek, vault)
        self.show_player = ShowPlayer(config.show_player, vault)
        self.tree_lights = TreeLights(config.tree_lights, vault)
        self.show_player.away = self.tree_lights.away = self.holidays.away
        self.house_rooms = HouseRooms(self)
        self.house_guide = HouseGuide(config.house_guide, vault, data_dir() / "house_guide")
        self.wall = WallScreens(self)  # wall tablet screens (hub/wallscreens.py)
        self.wall_kids = WallKids(self)  # a wall tablet in a child's own room (hub/wallkids.py)
        self.wall_footage = WallFootage(self)  # looking back on a wall (hub/wallfootage.py)
        self.wall_edit = WallEdit(self)  # a screen changed on the tablet itself (hub/walledit.py)
        self.wall_cameras = WallCameras(self)  # the wall's camera tile (hub/wallcameras.py)
        self.wall_map = WallMap(self)  # the house as a floor plan (hub/wallmap.py)
        self.projector = Projector(self)  # its real power state, next to HDMI-CEC (hub/projector.py)
        self.wall_media = WallMedia(self)  # Watch: a show from the wall onto the room's TV (hub/wallmedia.py)
        self.wall_music = WallMusic(self)  # the speakers and what to play on them (hub/wallmusic.py)
        self.wall_activity = WallActivity(self)  # a view for what goes on in the room (hub/wallactivity.py)
        self.wall_house = WallHouse(self)  # the house in 3D, lit as it is, on the wall (hub/wallhouse.py)
        self.playstation = PlayStation(self)  # the PlayStation over the network (hub/playstation.py)
        self.wall_on = WallOn(self)  # what the projector shows, and in whose colour (hub/wallon.py)
        self.wall_picture = WallPicture(self)  # the Apple TV or another box on the projector (hub/wallpicture.py)
        self.wall_lights = WallLights(self)  # lights for a film, a show or a game (hub/walllights.py)
        self.wall_signals = WallSignals(self)  # movement, the doorbell and the light on the wall (hub/wallsignals.py)
        self.wall_pages = WallPages(self)  # what a tile opens, one thing in full (hub/wallpages)
        self.wall_tiles = WallTiles(self)  # steam, chores, countdowns on the wall (hub/walltiles.py)
        self.wall_devices = WallDevices(self)  # a device, a room and their history on the wall (hub/walldevices.py)
        self.wall_sleep = WallSleep(self)  # when a tablet's screen is off (hub/wallsleep.py)
        self.wall_timers = WallTimers(self)  # kitchen timers every shared tablet sees (hub/walltimers.py)
        self.wall_notes = WallNotes(self)  # notes left on the wall (hub/wallnotes.py)
        self.wall_family = FamilyPages(self)  # calendar, chores, dinner and the rest as pages (hub/wallfamily.py)
        self.firewalla = Firewalla(config.firewalla, vault, db)
        self.apns = APNs(config.apns, vault)
        self.onepassword = OnePasswordSync(config.onepassword, vault)
        self.vpn = Vpn(config.vpn, vault, db)
        self.pia = Pia(config.vpn.pia, vault)
        self.home = HomeModel(self)
        from .devnames import DeviceNames
        from .devsweep import DeviceSweep

        self.devsweep = DeviceSweep(self)  # devices dead 3+ days hidden, one fix per cause (hub/devsweep.py)
        self.devnames = DeviceNames(self)  # plain names a grown-up approves (hub/devnames.py)
        self.app_update = AppUpdates(config.app_update, vault,
                                     Path(db._path).parent / "app_update.json" if db._path != ":memory:" else None)
        self.app_update.on_change = self._app_update_changed
        self.downloads = Downloads(self, (Path(db._path).parent if db._path != ":memory:" else Path("/tmp")) / "downloads")
        data = Path(db._path).parent if db._path != ":memory:" else Path("/tmp")
        self.youtube = YouTube(self, data / "youtube")
        from .metrics import Metrics

        # The apps' usage, errors, crashes and timings, in a file of its own beside hub.db (hub/metrics.py).
        self.metrics = Metrics(self, (data / "metrics.db") if db._path != ":memory:" else Path(":memory:"))
        from .uselog import UseLog

        # What each person taps and opens, so screens learn from use (hub/uselog.py).
        self.uselog = UseLog(self)
        self.sends = Sends(self)
        self.notify = Notifier(self)
        from .tvapp import TvApp

        async def _tv_notice(title: str, body: str) -> None:
            await self.notify.send(title=title, body=body, cat="systems", level="maintenance", roles=["admin"],
                                   ref="thomascreek://tvs", group_key="tvapp")

        self.tv_app = TvApp(config.tv_app, vault, db, data, notify=_tv_notice)
        self.tv_app.hub_config = config
        from .phoneapp import PhoneApp, WallApp

        self.phone_app = PhoneApp(self.tv_app, data)
        self.wall_app = WallApp(self.tv_app, data)  # the wall tablets' own app, from the wall-* releases
        from .tvs import announce as _tv_config_changed

        self.tv_app.on_config = lambda install_id, version: _tv_config_changed(self, install_id, version)
        from datetime import datetime
        from zoneinfo import ZoneInfo

        self.tv_app.now = lambda: datetime.now(ZoneInfo(self.config.hub.timezone))
        from .tvcatalog import TvCatalog

        self.tv_catalog = TvCatalog(vault, db, data)
        self.tv_app.kid_names = self.tv_catalog._kid_names
        self.tv_catalog.kids_categories = self.tv_app.kids_categories
        from .iptvcanon import settle as _settle_catalog

        self.tv_catalog.settle = lambda: _settle_catalog(self)
        self.artwork = Artwork(vault, data / "art", tmdb_secret=config.artwork.tmdb_key_secret,
                               fanart_secret=config.artwork.fanart_key_secret)
        self.artwork.catalog = self.tv_catalog
        self.artwork.plex = self.plex
        self.tv_catalog.artwork = self.artwork
        from .mediafiles import MediaFiles
        from .tvplex import PlexLibrary
        self.media_files = MediaFiles(config.media_files, data / "media-files" if db._path != ":memory:" else None)
        try:
            self.media_files.prepare()
        except OSError as exc:
            log.warning("media files: settings not written (%s), titles stream through the hub", type(exc).__name__)
        self.plex_library = PlexLibrary(self, data / "tv_plex_library.json" if db._path != ":memory:" else None)
        self.tv_app.artwork = self.artwork
        dvr_dir = Path(config.dvr.dir) if config.dvr.dir else data / "dvr"
        self.dvr = Dvr(self, dvr_dir)
        self.alerts = Alerts(self)
        self.camera_sense = CameraSense(self)
        from .ha_ws import HAConnection

        self.ha_ws = HAConnection(self)
        self.ha.ws = self.ha_ws
        from .home_alerts import HomeAlerts

        self.home_alerts = HomeAlerts(self)
        from .channelhealth import SourceHealth

        self.source_health = SourceHealth(self)
        from .keepyoung import KeepYoung

        self.keep_young = KeepYoung(self)
        from .tvbedtime import TvBedtime

        self.tv_bedtime = TvBedtime(self)
        from .housemode import HouseMode

        self.housemode = HouseMode(self)  # which part of the day the house is in, for every screen
        from .tvpair import TvPair

        self.tv_pair = TvPair(self)
        from .ambient import Ambient

        self.ambient = Ambient(self)
        self.actions = ActionRunner(self)
        from .dedupe import RequestDedupe

        self.dedupe = RequestDedupe()
        self.timers = Timers(self)
        self.kitchen = Kitchen(self)
        self.bambu_cloud = BambuCloud(self)
        self.workshop = Workshop(self, config.printers, data / "printers")
        from .features import Features
        self.features = Features(self)
        self.smart = Smart(self)
        from .editor import Editor

        # One editor for every screen (editor.py): cards, notices and TV rows pass through it.
        self.editor = Editor(self)
        from .remotes import RemoteSetup

        self.remotes = RemoteSetup(self)
        from .tvboxnames import TvNames

        self.tv_names = TvNames(self)  # real names for TVs that join as "Apple TV" (hub/tvboxnames.py)
        from .netdevices import NetDevices

        self.netdevices = NetDevices(self)  # the network's device list, named and owned (hub/netdevices.py)
        from .tvinstall import Installer

        self.tv_installer = Installer(self)
        from .tvapps import TvApps

        self.tv_apps = TvApps(self)  # other apps agents put on the Android TVs
        self.tv_nights = tvnights.Nights(self)  # the newest TV build, installed while the TVs sleep
        from .hookups import Hookups
        from .watch import Watch

        self.watch = Watch(self)
        self.hookups = Hookups(self)
        from .climate import ClimateHistory

        self.climate = ClimateHistory(self)
        from .forecast import AlertWatch, Forecasts

        self.forecasts = Forecasts(self, data / "radar")
        self.wall_radar = WallRadar(self, data / "radar")  # radar pictures for the wall (hub/wallradar.py)
        self.wx_watch = AlertWatch(self.forecasts)
        self.settings = PersonSettings(self)
        self.assistant = Assistant(self)
        self.speech = Speech(self)  # a wall tablet's microphone, in words (hub/speech.py)
        from .mcp import McpServer
        from .mcp_oauth import OAuth

        self.mcp = McpServer(self)
        self.mcp_oauth = OAuth(self)
        self.household = Household(self)
        from .brain import Brain

        self.brain = Brain(self)
        from .digest import Digests
        from .routines import Routines

        self.digests = Digests(self)    # each person's evening digest and the quiet-notice roll-up
        self.routines = Routines(self)  # suggested routines from habits; a grown-up turns each one on
        from .tvpicks import Curator

        self.explore_curator = Curator(self)
        from .keycheck import KeyChecks

        self.keychecks = KeyChecks(self)
        self._home_nets = [ipaddress.ip_network(n, strict=False) for n in config.hub.home_networks]
        self._proxies = [ipaddress.ip_network(n, strict=False) for n in config.hub.trusted_proxies]
        self._web_nets = [ipaddress.ip_network(n, strict=False) for n in config.hub.web_networks]
        self.timings: Any = None  # hub.timings.Timings, set by main.build_app
        self.host_load: Any = None  # hub.timings.HostLoad
        self.started_at = time.time()

    @property
    def adapters(self) -> list[Any]:
        return [self.ha, self.frigate, self.plex, self.jellyseerr, self.sonarr, self.radarr, self.truenas, self.mealie,
                self.homebox, self.family_board, self.trek, self.show_player, self.tree_lights, self.house_guide,
                self.firewalla,
                self.prowlarr, self.seedbox, self.seedsync]

    def health(self) -> list[dict[str, Any]]:
        return [a.health() for a in self.adapters] + self.workshop.health()

    # -- network position -------------------------------------------------
    def client_ip(self, peer: str | None, forwarded_for: str | None) -> str | None:
        """The caller's address. X-Forwarded-For is believed only from a listed proxy."""
        if not peer:
            return None
        try:
            ip = ipaddress.ip_address(peer)
        except ValueError:
            return None
        if self._trusted_proxy(ip):
            # A listed proxy always says who it is passing on. Without that the caller is unknown, never the
            # proxy's own (home) address: a proxy forwarding the internet must not make the internet "home".
            if not forwarded_for:
                return None
            # Walk from the right: each trusted proxy appends the address it saw, so the
            # first untrusted entry from the right is the real caller. Entries further left
            # came from the caller itself and can say anything (a stranger could claim
            # 10.0.0.5 and look like they're at home).
            for part in reversed([p.strip() for p in forwarded_for.split(",")]):
                try:
                    hop = ipaddress.ip_address(part)
                except ValueError:
                    return None
                if not self._trusted_proxy(hop):
                    return str(hop)
            return None
        if forwarded_for and self.can_open_web(str(ip)):
            # Forwarded by a local machine that isn't a listed proxy: a reverse proxy whose address changed (a new
            # Docker network) or was never listed. Its own address would look like home, so the caller is unknown,
            # which is away. Fails closed; `/v1/ping/timings` counts these under `callers`.
            return None
        return str(ip)

    def caller_kind(self, peer: str | None, forwarded_for: str | None) -> str:
        """How a request reached the hub, for the `callers` tally: direct (home or away), through a listed proxy
        (and whether the caller it names is at home), or forwarded by a machine that isn't listed."""
        try:
            ip = ipaddress.ip_address(peer or "")
        except ValueError:
            return "unknown"
        if self._trusted_proxy(ip):
            if not forwarded_for:
                return "proxy_unnamed"
            return "proxy_home" if self.is_home(self.client_ip(peer, forwarded_for)) else "proxy_away"
        if forwarded_for and self.can_open_web(str(ip)):
            return "forwarded_untrusted"
        return "direct_home" if self.is_home(str(ip)) else "direct_away"

    def _app_update_changed(self, info: dict[str, Any]) -> None:
        """A newer app build is out: tell the open apps, and push once per build to everyone in the house."""
        self.bus.publish({"type": "app_update", "data": info})
        build = info.get("latest_build")
        if not build or info.get("source") == "manual":
            return
        if (self.app_update.settings().get("pushed_build") or 0) >= build:
            return
        self.app_update.save_settings(pushed_build=build)
        version = info.get("latest_version")
        label = f"{version} ({build})" if version else f"build {build}"
        try:
            asyncio.get_running_loop().create_task(self.notify.send(
                title="Thomas Creek update ready",
                body=f"Version {label} is in TestFlight. Open TestFlight to update.",
                cat="updates", level="fyi", roles=("admin", "adult", "child"),
                group_key="app-update", extra={"url": info.get("testflight_url")},
            ))
        except RuntimeError:  # no running loop (tests, startup): the in-app banner still shows it
            log.info("app update %s: no loop to push from", build)

    def _trusted_proxy(self, ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        return any(ip in n for n in self._proxies)

    def is_home(self, ip: str | None) -> bool:
        if not ip:
            return False
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback:
            return False
        # A phone on the hub's own WireGuard tunnel is away, not home.
        if self.vpn.is_tunnel_address(addr):
            return False
        return any(addr in n for n in self._home_nets)

    def can_open_web(self, ip: str | None) -> bool:
        """May this caller open the hub web page? Home, the home VPN, or a listed range.

        A VPN phone is still "away" for everything else (camera tier, enrollment); only the
        web page treats it like home. A public address is never let in.
        """
        if self.is_home(ip):
            return True
        if not ip:
            return False
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_global:
            return False
        if self.config.hub.web_over_vpn and self.vpn.is_tunnel_address(addr):
            return True
        return any(addr in n for n in self._web_nets)

    # -- identity --------------------------------------------------------
    def subject_for(self, device: dict[str, Any], at_home: bool) -> Subject:
        person = self.db.person(device.get("person_id")) if device.get("status") == "active" else None
        if person is None:
            return Subject(person_id=None, role="pending", at_home=at_home, device_id=device["id"], name=device.get("name"))
        if person.get("expires_at") and person["expires_at"] < time.time():
            return Subject(person_id=None, role="pending", at_home=at_home, device_id=device["id"])
        kid = self.wall_kids.subject(person, device, at_home)
        if kid is not None:
            return kid
        return Subject(
            person_id=person["id"], role=person["role"], areas=person.get("areas") or [],
            shared_areas=person.get("shared_areas") or [], grants=person.get("grants") or [],
            denies=person.get("denies") or [], tv_device=person.get("tv_device"), at_home=at_home,
            device_id=device["id"], name=f"{person['name']}'s {device.get('model') or 'device'}",
            wall=person["role"] == "tablet" and at_home and device.get("platform") == WALL_PLATFORM,
        )

    def subject_for_person(self, person: dict[str, Any], at_home: bool = True, device_id: str | None = None) -> Subject:
        """What a person may do, without a device: "View as", and a parent editing a child's favorites."""
        return Subject(
            person_id=person["id"], role=person["role"], areas=person.get("areas") or [],
            shared_areas=person.get("shared_areas") or [], grants=person.get("grants") or [],
            denies=person.get("denies") or [], tv_device=person.get("tv_device"), at_home=at_home,
            device_id=device_id, name=person["name"],
        )

    def revoke_device(self, device: dict[str, Any], reason: str = "revoked") -> None:
        self.vpn.revoke(device)
        self.db.update("devices", "id", device["id"], {"status": "revoked", "apns_token": None})
        self.db.execute("DELETE FROM nonces WHERE device_id=?", [device["id"]])
        self.db.log("device.revoke", "ok", device_id=device["id"], detail=reason, source="hub")

    # -- lifecycle -------------------------------------------------------
    def bootstrap_admin(self) -> str | None:
        """See HubSettings.bootstrap_admin. Returns the device id it promoted."""
        b = self.config.hub.bootstrap_admin
        if not b or not b.get("name") or self.db.people_with_role("admin"):
            return None
        after = float(b.get("enrolled_after", 0))
        pending = [d for d in self.db.devices() if d["status"] == "pending" and d["created_at"] >= after]
        if len(pending) != 1:
            log.warning("bootstrap_admin: %d pending phones since the cut-off; need exactly one", len(pending))
            return None
        d = pending[0]
        p = self.db.add_person(str(b["name"]), "admin")
        self.db.update("devices", "id", d["id"], {"person_id": p["id"], "status": "active"})
        self.db.log("people.bootstrap_admin", "ok", target=p["id"], params={"device": d["id"]}, source="config")
        log.info("bootstrap_admin: %s is admin on %s", b["name"], d["name"])
        return d["id"]

    SEED_FIELDS = ("ui_style", "areas", "shared_areas", "grants", "denies", "tv_device", "presence_entity")

    def seed_people(self) -> list[str]:
        """See HubSettings.seed_people. Returns the ids of the people it created."""
        from .policy import ROLES

        have = {(p.get("name") or "").strip().lower() for p in self.db.people()}
        made = []
        for entry in self.config.hub.seed_people or []:
            name = str(entry.get("name") or "").strip()
            role = entry.get("role")
            if not name or role not in ROLES or role in ("admin", "pending"):
                log.warning("seed_people: skipping %r (needs a name and a role other than admin/pending)", entry)
                continue
            if name.lower() in have:
                continue
            extra = {k: entry[k] for k in self.SEED_FIELDS if entry.get(k) is not None}
            if extra.get("ui_style") not in (None, "standard", "kid", "little"):
                extra.pop("ui_style")
            p = self.db.add_person(name, role, **extra)
            self.db.log("people.create", "ok", target=p["id"], params={"role": role}, source="config")
            log.info("seed_people: added %s (%s)", name, role)
            have.add(name.lower())
            made.append(p["id"])
        return made

    async def start(self) -> None:
        self.bootstrap_admin()
        self.seed_people()
        from . import agentlogins

        agentlogins.seed_from_env(self.db)
        if self.onepassword.enabled:
            await self.onepassword.sync_safely()
            self.onepassword.start()
        try:
            self.vpn.bring_up()
        except Exception as exc:  # noqa: BLE001
            log.error("VPN did not come up: %s", exc)
        self.ha_ws.start()
        self.home.start()
        self.devsweep.start()
        self.timers.start()
        self.youtube.start()
        self.ambient.scenes.start()
        self.ambient.schedules.start()
        self.sends.start()
        self.kitchen.start()
        self.workshop.start()
        self.smart.start()
        self.housemode.start()
        self.alerts.start()
        self.household.start()
        self.netdevices.start()
        self.brain.start()
        self.digests.start()
        self.routines.start()
        from . import netsense

        netsense.sense(self).start()  # the kids' network picture kept warm (hub/netsense.py)
        from . import netview

        netview.start(self)  # the Network overview's snapshot kept warm (hub/netview.py)
        from .recentlog import install

        install()
        logging.getLogger().addHandler(self.metrics.log_handler())
        self.metrics.start()
        self.uselog.start()
        from . import uselog

        uselog.register(self)
        self.keychecks.start()
        from .iptvaddr import AddressWatch

        self.iptv_addresses = AddressWatch(self)
        self.iptv_addresses.start()
        from .dropbox import watch

        self._dropbox = asyncio.create_task(watch(self.vault))
        self._frigate = asyncio.create_task(self._watch_frigate()) if self.frigate.enabled else None
        self.frigate_watch.start()
        from .selffix import wire as _wire_selffix

        _wire_selffix(self)  # the screen editor's "fix" step, once hub/editor.py is there
        self.needs_you.start()
        self.it_outlook.start()
        self.download_watch.start()
        self.mediapipe.start()
        self.media_fix.start()
        self._prober = asyncio.create_task(self._probe_services())
        self.app_update.start()
        self.tv_app.start()
        self.tv_apps.start()
        self.tv_nights.start()
        self.source_health.start()
        self.keep_young.start()
        self.tv_bedtime.start()
        self.wall_timers.start()
        self._explore = asyncio.create_task(self._explore_loop())
        self._fleet = asyncio.create_task(self._fleet_loop())
        self._warm = asyncio.create_task(self.warm_plays())
        if self.config.artwork.enabled:
            self.artwork.start()
        if self.config.dvr.enabled:
            self.dvr.start()

    async def warm_plays(self) -> None:
        """Read the folded catalog once at start, off the loop, so the first play after a restart doesn't parse it
        (Nov 21 2026: a channel's /play took 13.9 s right after a deploy, all of it in the lease's fold step)."""
        try:
            from .iptvcanon import index

            await asyncio.to_thread(index, self.db)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the first play builds it instead
            log.info("warming the catalog for plays: %s", exc)

    async def _explore_loop(self) -> None:
        """Rebuild the Explore feed every six hours. A failure keeps the last copy."""
        await asyncio.sleep(45)
        while True:
            try:
                from .tvexplore import refresh

                await refresh(self)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("explore: %s", exc)
            await asyncio.sleep(6 * 3600)

    async def _fleet_loop(self) -> None:
        """Notice a TV that has stopped checking in. A failure waits for the next pass."""
        await asyncio.sleep(60)
        while True:
            try:
                sweep(self)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("fleet: %s", exc)
            await asyncio.sleep(60)

    async def probe_once(self) -> None:
        """Touch each enabled service so the status page shows a real answer, not "never checked"."""
        async def one(a: Any) -> None:
            t0 = time.monotonic()
            try:
                await asyncio.wait_for(a.ping(), timeout=20)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                a.last_error = f"{a.title} did not answer"
            except Exception:  # noqa: BLE001
                pass  # the adapter recorded why
            # For the admin page: how long it took, when it was asked, and since when it has been failing.
            now = time.time()
            a.last_ms = int((time.monotonic() - t0) * 1000)
            a.last_checked = now
            if a.last_error:
                if not getattr(a, "down_since", None):
                    a.down_since = now
            else:
                a.down_since = None

        await asyncio.gather(*(one(a) for a in self.adapters if a.enabled and hasattr(a, "ping")))

    async def _probe_services(self, interval: float = 120.0) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                await self.probe_once()
                self.downloads.cleanup()
                testkeys.tidy(self)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.debug("service probe: %s", exc)
            await asyncio.sleep(interval)

    def frigate_poll_delay(self) -> float:
        """Seconds between HTTP polls. MQTT already pushed; the poll is a backstop.

        With no broker, or the broker down, the poll itself has to be about a second.
        """
        if self.frigate.mqtt_connected or self.frigate_ws_on:
            return 30.0
        return max(0.5, float(self.config.frigate.poll_s or 1))

    async def _watch_frigate(self) -> None:
        """Camera events as they happen, then each new one to the app (SSE camera_event).

        Frigate's MQTT topic is instant. When that broker isn't set, or it drops,
        the HTTP poll runs about once a second. The first poll only marks what
        already happened, so a restart doesn't re-alert the recent events.
        """
        mqtt = asyncio.create_task(self._frigate_mqtt())
        ws = asyncio.create_task(self._frigate_ws())
        try:
            while True:
                try:
                    await self._poll_frigate_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.debug("Frigate watch: %s", exc)
                await asyncio.sleep(self.frigate_poll_delay())
        finally:
            mqtt.cancel()
            ws.cancel()

    def _frigate_ws_url(self) -> str | None:
        """Frigate's own websocket (`/ws` on the address the hub already uses). It relays the same `events`
        messages as its MQTT topic, with no broker login. Measured Dec 22 2026: alerts landed 4.8 s (p50) and
        9 s (p90) after the detection on the 1 s HTTP poll, because Frigate lists a new event a few seconds late."""
        base = (self.frigate.cfg.url or "").strip().rstrip("/")
        if not base.startswith(("http://", "https://")) or not getattr(self.config.frigate, "websocket", True):
            return None
        return "ws" + base[4:] + "/ws"

    async def _frigate_ws(self) -> None:
        url = self._frigate_ws_url()
        if not url or (self.config.frigate.mqtt_host or "").strip():
            return  # the broker already pushes; one live feed is enough
        import websockets

        backoff = 1.0
        while True:
            try:
                headers = self.frigate.auth_headers() if url.startswith("wss") else {}
                kw: dict[str, Any] = {"open_timeout": 10, "ping_interval": 30, "max_size": 2**22}
                if headers:
                    kw["additional_headers"] = headers
                if url.startswith("wss"):
                    kw["ssl"] = ssl._create_unverified_context()  # Frigate's own self-signed port, LAN only
                async with websockets.connect(url, **kw) as sock:
                    self.frigate_ws_on = True
                    backoff = 1.0
                    log.info("Frigate events connected (websocket)")
                    async for raw in sock:
                        await self._on_frigate_ws(raw)
            except asyncio.CancelledError:
                self.frigate_ws_on = False
                raise
            except Exception as exc:  # noqa: BLE001
                self.frigate_ws_on = False
                log.info("Frigate websocket: %s", type(exc).__name__)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _on_frigate_ws(self, raw: bytes | str) -> None:
        """One websocket message. Only `events` matters; the rest (audio levels, motion) is skipped cheaply."""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if '"events"' not in raw[:40]:
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict) or msg.get("topic") != "events":
            return
        await self._on_frigate_mqtt(msg.get("payload") or "")

    async def _poll_frigate_once(self) -> None:
        await self.frigate.camera_info()
        rows = await self.frigate.events(limit=50)
        if not self._frigate_primed:
            for e in rows:
                await self.note_frigate_event(e, backlog=True)
            self._frigate_primed = True
            return
        for e in sorted(rows, key=lambda r: r.get("start_time") or 0):
            await self.note_frigate_event(e)

    async def _frigate_mqtt(self) -> None:
        cfg = self.config.frigate
        host = (cfg.mqtt_host or "").strip()
        if not host:
            return
        backoff = 1.0
        topic = cfg.mqtt_topic or "frigate/events"
        while True:
            try:
                kw: dict[str, Any] = {
                    "hostname": host,
                    "port": int(cfg.mqtt_port or 1883),
                    "identifier": f"thomascreek-frigate-{secrets.token_hex(3)}",
                }
                if cfg.mqtt_username:
                    kw["username"] = cfg.mqtt_username
                password = self.vault.get(cfg.mqtt_password_secret) if cfg.mqtt_password_secret else None
                if password:
                    kw["password"] = str(password)
                if cfg.mqtt_tls:
                    kw["tls_context"] = ssl.create_default_context()
                async with aiomqtt.Client(**kw) as client:
                    await client.subscribe(topic)
                    self.frigate.mqtt_connected = True
                    backoff = 1.0
                    log.info("Frigate events connected (%s %s)", host, topic)
                    async for msg in client.messages:
                        await self._on_frigate_mqtt(msg.payload)
            except asyncio.CancelledError:
                self.frigate.mqtt_connected = False
                raise
            except Exception as exc:  # noqa: BLE001
                self.frigate.mqtt_connected = False
                log.info("Frigate events: %s", exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _on_frigate_mqtt(self, payload: bytes | str) -> None:
        parsed = parse_frigate_mqtt(payload)
        if not parsed:
            return
        kind, after = parsed
        info = self.frigate._info.get(after.get("camera") or "") or {}
        size = None
        if info.get("width") and info.get("height"):
            size = (float(info["width"]), float(info["height"]))
        event = mqtt_to_event(after, size)
        if kind == "end" and not event.get("end_time"):
            event["end_time"] = time.time()
        try:
            await self.note_frigate_event(event)
        except Exception as exc:  # noqa: BLE001
            log.warning("Frigate event %s: %s", after.get("id"), exc)

    async def note_frigate_event(self, e: dict[str, Any], *, backlog: bool = False) -> str:
        """One Frigate event from MQTT or the poll. Returns what was done with it.

        `backlog` marks an event that was already on the camera when the hub
        looked, so a restart doesn't push it again.
        """
        eid = str(e.get("id") or "")
        if not eid:
            return "skip"
        self._touch_frigate_event(e)
        snap = bool(e.get("has_snapshot"))
        seen = self._frigate_seen.get(eid)
        if backlog:
            if seen is None:
                self._frigate_seen[eid] = {"has_snapshot": snap, "alerted": False,
                                           "false_positive": bool(e.get("false_positive"))}
                self._trim_frigate_seen()
            return "backlog"
        # The first message Frigate sends is sometimes still a false positive.
        # A later one that clears that flag is the real detection.
        graduated = bool(seen and seen.get("false_positive") and not e.get("false_positive")
                         and not seen.get("alerted"))
        if seen is None or graduated:
            self._frigate_seen[eid] = {"has_snapshot": snap, "alerted": False,
                                       "false_positive": bool(e.get("false_positive"))}
            self._trim_frigate_seen()
            self._publish_frigate_event(e)
            if e.get("false_positive"):
                return "false"
            try:
                # The TVs first: publishing is instant, the phone pushes below wait on Apple. A repeat id
                # never gets here, so the phone and the TVs can't both double-alert.
                start = e.get("start_time")
                if not (isinstance(start, (int, float)) and time.time() - float(start) > STALE_S):
                    self.home_alerts.note_frigate(e)
            except Exception as exc:  # noqa: BLE001
                log.warning("door alert failed: %s", exc)
            try:
                n = await self.alerts.on_frigate(e)
            except Exception as exc:  # noqa: BLE001
                log.warning("camera alert failed: %s", exc)
                n = 0
            if n:
                self._frigate_seen[eid]["alerted"] = True
            if e.get("end_time"):
                self._frigate_seen[eid]["ended"] = True
                if n:
                    try:
                        await self.alerts.frigate_ended(e)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("camera alert end failed: %s", exc)
            return "new"
        if e.get("end_time") and not seen.get("ended"):
            seen["ended"] = True
            if seen.get("alerted"):
                try:
                    await self.alerts.frigate_ended(e)
                except Exception as exc:  # noqa: BLE001
                    log.warning("camera alert end failed: %s", exc)
        if snap and not seen.get("has_snapshot"):
            seen["has_snapshot"] = True
            self._publish_frigate_event(e)
            if seen.get("alerted"):
                try:
                    await self.alerts.refresh_frigate(e)
                except Exception as exc:  # noqa: BLE001
                    log.warning("camera snapshot update failed: %s", exc)
                return "snapshot"
        return "dup"

    def _touch_frigate_event(self, e: dict[str, Any]) -> None:
        # routes.cameras imports Hub from this module.
        from .routes.cameras import event_item

        cam = e.get("camera")
        if not cam or not e.get("id"):
            return
        item = event_item(self, e)
        prev = self.frigate.last_event.get(cam)
        if prev is None or (prev.get("start") or "") <= (item.get("start") or ""):
            self.frigate.last_event[cam] = item

    def _publish_frigate_event(self, e: dict[str, Any]) -> None:
        from .routes.cameras import event_item

        if not e.get("id"):
            return
        self.bus.publish({"type": "camera_event", "data": event_item(self, e)})
        self.wall_cameras.note(e)
        self.wall_signals.note(e)

    def _trim_frigate_seen(self) -> None:
        extra = len(self._frigate_seen) - 2000
        if extra > 0:
            for key in list(self._frigate_seen)[:extra]:
                self._frigate_seen.pop(key, None)

    async def stop(self) -> None:
        await self.keep_young.stop()
        await self.tv_apps.stop()
        await self.tv_nights.stop()
        await self.ha_ws.stop()
        await self.home.stop()
        await self.devsweep.stop()
        await self.wall_timers.stop()
        await self.timers.stop()
        await self.wall_music.close()
        await self.youtube.stop()
        await self.ambient.scenes.stop()
        await self.ambient.schedules.stop()
        await self.sends.stop()
        await self.kitchen.stop()
        await self.workshop.stop()
        await self.smart.stop()
        stop = getattr(self.housemode, "stop", None)  # tests swap in a fake house mode without one
        if stop is not None:
            await stop()
        await self.forecasts.close()
        await self.alerts.stop()
        await self.household.stop()
        await self.netdevices.stop()
        await self.brain.stop()
        await self.digests.stop()
        await self.routines.stop()
        from . import netsense

        await netsense.sense(self).stop()
        await self.keychecks.stop()
        if getattr(self, "iptv_addresses", None):
            await self.iptv_addresses.stop()
        await self.onepassword.stop()
        if getattr(self, "_dropbox", None):
            self._dropbox.cancel()
        if getattr(self, "_prober", None):
            self._prober.cancel()
        if getattr(self, "_frigate", None):
            self._frigate.cancel()
        await self.frigate_watch.stop()
        await self.needs_you.stop()
        await self.it_outlook.stop()
        await self.download_watch.stop()
        await self.mediapipe.stop()
        await self.media_fix.stop()
        await self.metrics.stop()
        await self.uselog.stop()
        for a in self.adapters:
            await a.close()
        await self.apns.close()
        await self.app_update.stop()
        await self.tv_app.stop()
        await self.source_health.stop()
        await self.tv_bedtime.stop()
        if getattr(self, "_explore", None):
            self._explore.cancel()
        if getattr(self, "_fleet", None):
            self._fleet.cancel()
        if getattr(self, "_warm", None):
            self._warm.cancel()
