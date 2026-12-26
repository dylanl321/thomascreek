"""Hub configuration.

Non-secret settings (addresses, feature switches, room layout) live in
`<data_dir>/config.yaml` on the NAS dataset, never in this repository, because
the repository is public. Secret values never appear here: each service names
the vault entry that holds its credential (for example `token_secret:
home_assistant.token`).
"""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator


class ServiceConfig(BaseModel):
    enabled: bool = True
    url: str | None = None
    verify_tls: bool = True
    timeout_s: float = 8.0
    # Names of vault entries; never values.
    token_secret: str | None = None
    username: str | None = None
    password_secret: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class HomeAssistantConfig(ServiceConfig):
    # One persistent websocket for state changes, registries and service calls. Off: REST only (15 s poll).
    websocket: bool = True


class FrigateConfig(ServiceConfig):
    go2rtc_url: str | None = None
    # Public URL the app uses for WebRTC signalling through the hub.
    cameras: list[str] = Field(default_factory=list)
    # Broker from Frigate's own mqtt: config. Empty: poll the HTTP API about once a second.
    mqtt_host: str | None = None
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password_secret: str = "frigate.mqtt_password"
    mqtt_topic: str = "frigate/events"
    # Frigate's own websocket (/ws on `url`) relays the same events with no broker login. On by default when no
    # broker is set; false falls back to the HTTP poll.
    websocket: bool = True
    mqtt_tls: bool = False
    poll_s: float = 1.0
    # Watch that Frigate is really pulling pictures (hub/frigatewatch.py), and restart it when it freezes.
    watchdog: bool = True
    auto_restart: bool = True


class FirewallaConfig(BaseModel):
    enabled: bool = False
    msp_domain: str | None = None
    token_secret: str = "firewalla.msp_token"
    timeout_s: float = 8.0
    # The MSP account can hold several boxes; the hub only reads and changes the
    # Thomas Creek one. `box` is that box's gid or its name in the Firewalla app
    # (case and spaces ignored). With one box in the account it is used as is.
    box: str | None = "140Thomas"
    # person_id -> list of Firewalla rule ids that block that person's devices.
    # Dylan creates one "block internet" rule per child device group in the
    # Firewalla app; the hub only pauses (= internet allowed) and resumes them.
    person_rules: dict[str, list[str]] = Field(default_factory=dict)
    # Device names the hub tidies (hub/netdevices.py) are written back to the Firewalla app too, so its lists and
    # flow logs read the same. The old name is kept on the hub for undo.
    write_names: bool = True


# Files the show player's /house page loads by absolute path.
PAGE_ASSETS = ["layout.json", "frame", "house.obj", "house.mtl", "js"]


class ShowPlayerConfig(ServiceConfig):
    # show_player.py expects "Authorization: Bearer <APP_TOKEN>".
    token_header: str = "Authorization"
    token_prefix: str = "Bearer "
    # Paths a role may reach. Keys are role names; values are path prefixes.
    allowed_paths: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "admin": [""],
            "adult": [
                "status", "start", "stop", "next", "play", "queue", "unqueue",
                "look", "brightness", "schedule", "api/live", "api/notifications",
                "house", "static", *PAGE_ASSETS,
            ],
            "child": ["status", "look", "play", "api/live", "house", "static", *PAGE_ASSETS],
            "guest": ["status"],
            "tablet": ["status", "look", "brightness", "next", "play", "api/live", "house", "static", *PAGE_ASSETS],
        }
    )


class TreeOutput(BaseModel):
    """One output of the tree's WLED controller, in the controller's own order (its LED buses)."""
    id: str
    name: str


class TreeLightsConfig(ServiceConfig):
    """The Christmas tree's WLED controller. `url` is its LAN address (set on the NAS, never in the repository).
    Every output's strand starts at the bottom of the tree and spirals up, so LED order is bottom to top."""
    name: str = "Christmas tree"
    outputs: list[TreeOutput] = Field(default_factory=lambda: [
        TreeOutput(id="pebbles", name="Pebbles"), TreeOutput(id="c9", name="Big C9 bulbs")])
    timeout_s: float = 4.0


class TrekConfig(ServiceConfig):
    """TREK trip planner. `url` is how the hub reaches it on the LAN; `web_url` is
    the address a phone opens for "Plan in TREK" (the proxied site, if there is one)."""
    web_url: str | None = None
    token_secret: str | None = "trek.api_key"
    # Changing trips goes through TREK's MCP server with a machine client (OAuth client_credentials).
    mcp_client_id_secret: str = "trek.mcp_client_id"
    mcp_client_secret_secret: str = "trek.mcp_client_secret"
    # Trip ids children and the kitchen tablet never see (surprises, adults-only trips).
    hidden_from_children: list[int] = Field(default_factory=list)


class OnePasswordConfig(BaseModel):
    """Copy credentials from 1Password into the vault (see hub/onepassword.py)."""
    enabled: bool = False
    token_secret: str = "onepassword.service_account_token"
    vault: str | None = "Thomas Creek Hub"
    refs: dict[str, str] = Field(default_factory=dict)   # hub secret name -> op://vault/item/field
    refresh_s: int = 3600


class ApnsConfig(BaseModel):
    enabled: bool = False
    team_id: str | None = None
    key_id: str | None = None
    key_secret: str = "apns.auth_key_p8"
    topic: str = "me.dlewis.thomascreek"


class PiaConfig(BaseModel):
    """The app's "Private" VPN button: Private Internet Access over WireGuard (hub/vpn_pia.py)."""
    enabled: bool = True          # still needs the two 1Password items below before it shows in the app
    # Typed in on the hub admin page; used first when both are saved.
    admin_username_secret: str = "vpn.pia.admin_username"
    admin_password_secret: str = "vpn.pia.admin_password"
    # Copied from the 1Password item "PIA" (onepassword.refs); the fallback.
    username_secret: str = "vpn.pia.username"
    password_secret: str = "vpn.pia.password"
    roles: list[str] = Field(default_factory=lambda: ["admin", "adult"])
    serverlist_url: str = "https://serverlist.piaservers.net/vpninfo/servers/v6"
    regions_cache_s: int = 6 * 3600
    default_region: str = "us_chicago"  # used only when the app sends no region
    # The few places the app offers to pick from, in this order (PIA region ids); "Nearest" is always first.
    featured_regions: list[str] = Field(default_factory=lambda: [
        "us_new_york_city", "us_chicago", "us_california", "ca_toronto", "uk", "de-frankfurt", "france", "japan"])


class VpnConfig(BaseModel):
    provider: str = "none"  # "none" | "wg-cli" | "pool"
    # provider "pool": WireGuard client configs made on another server (Firewalla),
    # stored as vault secrets named <pool_prefix><n>, one handed to each phone.
    pool_prefix: str = "vpn.pool."
    interface: str = "wg0"
    endpoint: str | None = None  # host:port the phones dial from outside
    subnet: str = "10.77.0.0/24"
    dns: list[str] = Field(default_factory=list)
    allowed_ips: list[str] = Field(default_factory=list)  # home LAN ranges
    # provider "pool": these roles get the whole phone's traffic through home (0.0.0.0/0 and ::/0), so
    # they show the house's address abroad. Anyone else keeps the split tunnel above (allowed_ips).
    # Dylan (Nov 28 2026): everyone, kids included.
    full_tunnel_roles: list[str] = Field(default_factory=lambda: ["admin", "adult", "child", "guest", "tablet"])
    home_ssids: list[str] = Field(default_factory=list)
    persistent_keepalive: int = 25
    server_key_secret: str = "wireguard.server_private_key"
    pia: PiaConfig = Field(default_factory=PiaConfig)


class YouTubeStarter(BaseModel):
    """A channel suggested on the "Add from YouTube" start page until someone follows it."""
    channel_id: str
    name: str
    note: str | None = None


def _starter() -> list[YouTubeStarter]:
    return [YouTubeStarter(channel_id=c, name=n, note=t) for c, n, t in (
        ("UCPlwvN0w4qFSP1FllALB92w", "Numberblocks", "Counting and maths"),
        ("UC_qs3c0ehDvZkbiEbOj6Drg", "Alphablocks", "Letters and reading"),
        ("UCRFIPG2u1DxKLNuE3y2SjHA", "SciShow Kids", "Science"),
        ("UC5XMF3Inoi8R9nSI8ChOsdQ", "Art for Kids Hub", "Drawing along"),
        ("UCONtPx56PSebXJOxbFv-2jQ", "Crash Course Kids", "Science"),
        ("UCY1kMZp36IQSyNx_9h4mpCg", "Mark Rober", "Engineering"),
    )]


class YouTubeConfig(BaseModel):
    """Kids' YouTube (hub/youtube.py). Files go to `dir` (default <data>/youtube); app only, not a Plex library."""
    enabled: bool = True
    dir: str | None = None
    cap_gb: float = 100
    channel_latest: int = 10      # a channel brings its newest N uploads, then each new one
    channel_max: int = 300        # "the whole channel" brings at most this many
    playlist_max: int = 50
    max_height: int = 1080
    max_duration_s: int = 3 * 3600
    check_every_s: int = 3 * 3600
    auto_update: bool = True      # pip install -U yt-dlp once a day
    starter: list[YouTubeStarter] = Field(default_factory=_starter)  # suggestions on the wizard's start page
    seed_starter: bool = True     # once, on a hub with no sources: follow the starter list (youtube.seed_starter)
    seed_latest: int = 5          # newest videos per starter channel when seeding


class IptvLoginConfig(BaseModel):
    """One username on a provider. The password is only the name of a vault secret."""

    id: str
    username: str
    password_secret: str


class IptvProviderConfig(BaseModel):
    id: str
    name: str = ""
    server: str
    logins: list[IptvLoginConfig] = Field(default_factory=list)


class IptvConfig(BaseModel):
    """Extra IPTV providers. The original iptv.xtream_* vault keys remain the thomas-creek login."""

    providers: list[IptvProviderConfig] = Field(default_factory=list)


class IptvMatchConfig(BaseModel):
    """Folding several IPTV providers into one catalog. The model is asked only when the rules are not sure."""

    model: str = "claude-haiku-5-5"
    daily_tokens: int = 100000


class MediaFixConfig(BaseModel):
    """Pipeline fixes (hub/mediafix.py). Safe fixes run by themselves when `auto` is on (the admin page can switch
    each one); fixes that remove torrents or files never do."""
    enabled: bool = True
    auto: bool = True
    # The NAS app behind each part of the chain, for "Restart the app that stopped". A part not listed is never
    # restarted. The hub itself is never restarted from here.
    nas_apps: dict[str, str] = Field(default_factory=lambda: {
        "radarr": "radarr", "sonarr": "sonarr", "prowlarr": "prowlarr", "seedsync": "seedsync", "plex": "plex",
        "jellyseerr": "jellyseerr"})
    # Folder (as Radarr and Sonarr see it) SeedSync copies into, for "Scan the download folder". Empty: hidden.
    import_paths: dict[str, str] = Field(default_factory=dict)
    seedsync_parallel: int = Field(default=4, ge=1, le=16)
    dead_after_h: float = Field(default=48.0, ge=6)
    restart_wait_s: float = Field(default=150.0, ge=10, le=600)
    search_wait_s: float = Field(default=40.0, ge=0, le=300)


class AssistantConfig(BaseModel):
    """Ask Thomas Creek (hub/assistant.py)."""

    enabled: bool = True
    key_secret: str = "anthropic.api_key"
    model: str = "claude-sonnet-5-5"
    effort: str = "low"
    max_steps: int = 8
    fallbacks: bool = True  # server-side fallback model if a request is declined
    house_name: str = "Thomas Creek"


class SpeechConfig(BaseModel):
    """Speech to text for the wall tablets' microphone (hub/speech.py): a Wyoming service beside the hub."""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 10300
    language: str = "en"
    timeout_s: float = 20.0


class PlayStationConfig(BaseModel):
    """Wake, rest and buttons for the PlayStation (hub/playstation.py): the helper beside the hub, on its loopback."""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 10311
    # The receiver's name for its input, where no input is called after it. The Connections page can pick another.
    receiver_input: str = "Fire TV"


class McpConfig(BaseModel):
    """The hub's MCP server for outside AI apps (hub/mcp.py). Keys are made on /admin (AI connections)."""

    enabled: bool = True
    # True: callers away from home are let in too, through the hub's published address (Dylan chose
    # this, 2026-11-17). False: only the home network and the home WireGuard VPN.
    away: bool = True
    calls_per_minute: int = 120
    approval_minutes: int = 10  # how long a Face ID approval on the iPhone stays open


class BrainJobConfig(BaseModel):
    """One house-brain job (see hub/brain/jobs.py). Unset fields keep the job's own default."""

    enabled: bool = True
    autonomy: str | None = None        # observe | suggest | act (act still only suggests unless listed in auto_actions)
    daily_budget_usd: float | None = None  # None/0 = unlimited
    cooldown_min: float | None = None


class BrainConfig(BaseModel):
    """The house brain: cheap background AI that notices things and suggests (hub/brain/)."""

    enabled: bool = True               # kill switch; it also needs the Claude key (assistant.key_secret)
    key_secret: str = "anthropic.api_key"
    cheap_model: str = "claude-haiku-5-5"   # routine wording and ranking
    smart_model: str = "claude-sonnet-5-5"  # only when the cheap model says it's unsure
    effort: str = "low"
    monthly_cap_usd: float | None = None  # None/0 = no cap. When set, past it the brain only observes (admins told once)
    auto_actions: list[str] = Field(default_factory=list)  # actions a job may take by itself; empty = suggest only
    briefing_time: str = "07:00"
    briefing_on_first_open: bool = True  # an earlier first open (after 05:00) brings the briefing forward
    briefing_push: bool = False
    mute_after_ignored: int = 6        # a job whose last N cards were all ignored or "Not now" mutes itself
    layout_enabled: bool = True        # arrange each person's Home (brain/layout.py); off = everyone's own order
    layout_cooldown_min: float = 3     # at most one layout model call per person in this long
    layout_tier: str = "cheap"         # cheap (Haiku) or smart (Sonnet). Dylan: Haiku first, Sonnet if it's not good enough
    explore_enabled: bool = True       # word and pick each person's TV Explore rows (tvpicks.py); off = plain rows
    explore_tier: str = "cheap"        # cheap (Haiku) or smart (Sonnet)
    explore_cooldown_min: float = 60   # at most one Explore model call per person or TV in this long
    taste_enabled: bool = True         # word each grown-up's taste profile sentence (taste.py), once a day at most
    find_enabled: bool = True          # "Find something to watch" asks the model (tvfind.py); off = plain matching
    find_tier: str = "cheap"           # the per-answer pick: cheap (Haiku) or smart (Sonnet)
    find_news_hours: float = 12        # how old the web's "what people are watching this week" may get
    find_news_tier: str = "cheap"      # the web search that writes it
    digest_enabled: bool = True        # each person's evening digest (hub/digest.py)
    digest_time: str = "19:30"
    rollup_enabled: bool = True        # quiet notices' pushes wait and go out together
    rollup_times: list[str] = Field(default_factory=lambda: ["12:00", "17:30"])  # plus with the digest
    routines_enabled: bool = True      # suggested routines learned from habits (hub/routines.py); never auto-on
    jobs: dict[str, BrainJobConfig] = Field(default_factory=dict)


class AppUpdateConfig(BaseModel):
    """Telling phones a newer TestFlight build is out (see hub/appupdate.py)."""

    bundle_id: str = "me.dlewis.thomascreek"
    apple_id: str | None = None  # the app's numeric Apple ID; looked up from App Store Connect when unset
    min_build: int = 0  # a floor in config; the web page can raise it
    latest_build: int | None = None  # a latest build typed in config (the web page and App Store Connect also set it)
    check_minutes: int = 15


class DvrConfig(BaseModel):
    """Live recordings for channels the provider will not let us start over."""

    enabled: bool = True
    dir: str | None = None
    max_connections: int = 2
    quota_bytes: int = 100 * 1024 * 1024 * 1024
    pad_before_s: int = 60
    pad_after_s: int = 180


class ArtworkConfig(BaseModel):
    """Posters and logos for the TV app. The image databases are public; the two keys are optional."""

    enabled: bool = True
    tmdb_key_secret: str = "tmdb.api_key"
    fanart_key_secret: str = "fanart.api_key"


class TvAppConfig(BaseModel):
    """Thomas Creek TV, the household IPTV app, kept installed on the Android TV boxes (see hub/tvapp.py)."""

    enabled: bool = True
    repo: str = "dylanl321/thomascreek-tv"
    package: str = "me.dlewis.thomascreek.tv"
    adb_port: int = 5555
    check_minutes: int = 360
    # Component set as the home screen when someone asks: the app's HOME alias (enabled first; it ships disabled).
    # The stock launcher stays enabled.
    home_activity: str = "me.dlewis.thomascreek.tv/com.ipvio.stream.Home"
    # The number from https://go.aftvnews.com/ for the hub's /tv address. Empty until Dylan registers it.
    # Digits only. The hub never invents one. The address always serves the latest build, so this stays put.
    downloader_code: str | None = None


class TvFleetConfig(BaseModel):
    """How the hub watches its own TVs. Shell stays off until someone turns it on."""

    shell: bool = False
    retain_days: int = 30
    offline_after_min: int = 30
    hot_c: float = 80
    low_battery_pct: int = 15


class PrinterEntry(BaseModel):
    """One Bambu printer. Host, serial and access code can live in the vault as
    printer.<id>.host / .serial / .access_code so they're added on the admin page."""
    id: str = "h2s"
    name: str = "H2S"
    model: str = "H2S"
    host: str | None = None
    serial: str | None = None
    # Where project_file finds a file uploaded over FTPS.
    file_url_prefix: str = "file:///sdcard/"


class PrintersConfig(BaseModel):
    enabled: bool = True
    printers: list[PrinterEntry] = Field(default_factory=lambda: [PrinterEntry()])
    # Push "done" / "stopped" / "needs you" to whoever started the print (admins otherwise).
    notify: bool = True


class ChildPolicy(BaseModel):
    climate_min: float = 66
    climate_max: float = 74
    bedtime: str = "20:30"  # shared-space controls go quiet after this
    # Plex content ratings a child may browse and play.
    ratings: list[str] = Field(default_factory=lambda: ["G", "PG", "TV-Y", "TV-Y7", "TV-Y7-FV", "TV-G", "TV-PG"])


class SmartConfig(BaseModel):
    """The "Right now" cards on Home. Times are local, "HH:MM"."""

    enabled: bool = True
    dinner_time: str = "18:15"
    dinner_lead_min: int = 90          # the dinner card shows this long before dinner
    lockup_time: str = "21:30"         # "Lock up for the night" from here until 3 am
    trash_night: str | None = "thursday"  # evening before pickup; None hides the card
    # Bedtime per person (first name or person id) -> "HH:MM". Children without one use
    # 19:30 on the picture-first layout and child_policy.bedtime otherwise.
    bedtimes: dict[str, str] = Field(default_factory=lambda: {"Adeline": "19:30", "Theo": "20:30"})
    wake_time: str = "07:00"           # a bedtime pause lasts until this time
    latitude: float | None = None      # default: Home Assistant's location
    longitude: float | None = None
    weather_alerts: bool = True        # watch NWS/DWD alerts for home (and a trip under way) and push them
    goodnight_mode: str | None = None  # a mode id to run for "Goodnight" instead of the card's own steps
    off_rules: list[str] = Field(default_factory=list)  # rule ids switched off for everyone


class HouseModeConfig(BaseModel):
    """Which mode the house is in (hub/housemode.py). It changes what screens show, never a device.
    Times are local "HH:MM"; the dinner, bedtime and wake times come from `smart`."""

    enabled: bool = True
    out_the_door: str = "08:15"        # a school-day morning rush ends here
    school_out: str = "15:30"          # school day until here; then home time
    dinner_before_min: int = 15        # dinner mode starts this long before smart.dinner_time
    dinner_after_min: int = 45         # and ends this long after
    wind_down_lead_min: int = 60       # wind-down starts this long before the first child's bedtime
    bedtime: str | None = None         # the house goes to bed here; default smart.lockup_time
    # Days off school besides weekends: "YYYY-MM-DD" or "YYYY-MM-DD..YYYY-MM-DD". The family board's all-day
    # events ("No school", "Winter break") count too.
    no_school: list[str] = Field(default_factory=list)
    override_hours: float = 3.0        # a mode a person picks holds this long
    ai_tiebreak: bool = True           # ask the model whether today is a school day when the board is unclear


class GuestLockCode(BaseModel):
    """Guest passes can put their door code on a lock: Z-Wave JS user codes or Keymaster slots."""

    entity: str | None = None          # e.g. lock.front_door
    door_name: str = "Front door"
    service: str = "zwave_js"          # zwave_js | keymaster
    slots: list[int] = Field(default_factory=lambda: [20, 21, 22, 23])


class GuestInfo(BaseModel):
    wifi_ssid: str | None = None
    address: str | None = None         # shown on a guest pass
    host_phone: str | None = None      # "Text Dylan" on a guest pass
    lock_code: GuestLockCode | None = None
    wifi_password_secret: str = "guest_wifi.password"
    host_name: str | None = None
    guidance: list[dict[str, str]] = Field(default_factory=list)  # {icon,title,detail}


class AreaOverride(BaseModel):
    name: str | None = None
    floor: str | None = None
    symbol: str | None = None
    entities: list[str] = Field(default_factory=list)
    shared: bool = False


class ModeConfig(BaseModel):
    id: str
    name: str
    symbol: str = "sparkles"
    # Ordered steps. Each step is {action, target, params}; steps run through
    # the same policy and dry-run checks as a tap.
    steps: list[dict[str, Any]] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=lambda: ["admin", "adult"])


class HubSettings(BaseModel):
    id: str = "thomascreek-hub"
    name: str = "Thomas Creek"
    listen_host: str = "0.0.0.0"
    listen_port: int = 8443
    tls_cert: str | None = None  # default: <data>/tls/cert.pem (self-signed)
    tls_key: str | None = None
    bonjour: bool = True
    # Writes are simulated unless the action is listed in live_actions.
    dry_run: bool = True
    live_actions: list[str] = Field(default_factory=list)
    # Requests from these networks count as "at home" (enrollment, camera tier).
    home_networks: list[str] = Field(default_factory=lambda: ["192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"])
    # The hub web page (/admin) opens for callers at home, and also for these:
    # web_over_vpn lets phones and laptops on the home WireGuard VPN in (vpn.subnet and the
    # addresses in the vpn.pool configs), web_networks adds other ranges. Callers are matched
    # by the address the hub sees (through trusted_proxies only), so the public hostname
    # stays closed to the internet.
    web_over_vpn: bool = True
    web_networks: list[str] = Field(default_factory=list)
    # Reverse proxies whose X-Forwarded-For is believed. Empty: trust nobody.
    trusted_proxies: list[str] = Field(default_factory=list)
    # Sign-in steps that need no token (enroll, challenge, token, hello, the web page),
    # per caller address per minute, for callers away from home. 0 turns it off.
    away_auth_per_minute: int = 30
    access_token_ttl_s: int = 900
    poll_interval_s: float = 15.0
    # A light, switch or fan call that takes longer than this is answered "accepted" (202) and finishes in the
    # background; the phone learns the outcome from the device's own event or an action_result event.
    accept_after_s: float = 1.5
    timezone: str = "America/New_York"
    # The hub as published through the reverse proxy, if Dylan enables that.
    remote_url: str | None = None
    # The Threadfin feed (hub/threadfin.py) is also served on this plain-HTTP port, feed paths only: Threadfin and
    # Plex don't trust the hub's own certificate. Home network and Tailscale only; 0 turns the port off.
    feed_port: int = 8780
    # Tailscale addresses (100.64/10 only) that read the Threadfin feed without its token: the cloud server's
    # Threadfin (Dylan, Nov 25 2026, decision card). Set in the NAS app's config, never in the repository.
    feed_trusted: list[str] = []
    # First admin without a shell on the NAS: on start, if nobody is admin yet and
    # exactly one phone has enrolled (still pending) since `enrolled_after` (Unix
    # time), that phone becomes this person's, as admin. Remove it afterwards.
    bootstrap_admin: dict[str, Any] | None = None
    # Household members to create on start if nobody by that name exists yet,
    # e.g. [{name: Theo, role: child, ui_style: kid}]. Never edits or removes
    # anyone, so later changes in the app stick. Safe to leave in place.
    seed_people: list[dict[str, Any]] = Field(default_factory=list)
    # Secure actions a grown-up may run from a widget, Control Center, CarPlay or the Watch without
    # the Face ID step (the phone must be unlocked, or the Watch on the wrist). Never door unlocks.
    quick_actions: list[str] = Field(default_factory=lambda: ["garage.set"])  # Dylan chose this, 2026-11-12

    @field_validator("quick_actions")
    @classmethod
    def _no_unlock(cls, v: list[str]) -> list[str]:
        return [a for a in v if a in ("garage.set",)]

    @field_validator("home_networks", "trusted_proxies", "web_networks")
    @classmethod
    def _valid_networks(cls, v: list[str]) -> list[str]:
        for net in v:
            ipaddress.ip_network(net, strict=False)
        return v


class AmbientStream(BaseModel):
    """One ambience Dylan assigned a channel or a direct stream to. The id is one of the curated set."""

    id: str
    channel_key: str | None = None
    stream_url: str | None = None
    poster_url: str | None = None


class AmbientConfig(BaseModel):
    """Seasonal scenes for an idle TV. The curated list works with no entries here."""

    pin: str | None = None
    streams: list[AmbientStream] = Field(default_factory=list)
    # YouTube ambiance scenes (hub/ambient_scenes.py). The hub saves the first clip_min minutes of a scene to
    # loop on the TVs; save: false opens every scene in the YouTube app instead.
    save: bool = True
    clip_min: int = Field(default=30, ge=5, le=180)
    clip_height: int = Field(default=1080, ge=360, le=2160)
    cap_gb: float = Field(default=30, ge=1)
    suggest_every_h: int = Field(default=72, ge=6)
    idle_after_min: int = Field(default=10, ge=1, le=240)


class MediaFilesConfig(BaseModel):
    """The NAS's own file server for the TVs' Plex titles (hub/mediafiles.py). No url: they stream through the hub."""
    # Where the TVs reach it on the home network, such as http://<nas>:8781. Set in the NAS app's config.
    url: str | None = None
    port: int = Field(default=8781, ge=1024, le=65535)
    # The first folder of a file's path as Plex names it (/movies/..., /shows/...); others are never handed out.
    folders: list[str] = Field(default_factory=lambda: ["movies", "shows", "media", "videos"])
    # Where the file server's container has those folders.
    root: str = Field(default="/srv", pattern=r"^/[A-Za-z0-9/_-]+$")


class Config(BaseModel):
    hub: HubSettings = Field(default_factory=HubSettings)
    home_assistant: HomeAssistantConfig = Field(
        default_factory=lambda: HomeAssistantConfig(token_secret="home_assistant.token"))
    frigate: FrigateConfig = Field(default_factory=lambda: FrigateConfig(enabled=False))
    plex: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="plex.token"))
    jellyseerr: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="jellyseerr.api_key"))
    sonarr: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="sonarr.api_key"))
    radarr: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="radarr.api_key"))
    truenas: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="truenas.api_key"))
    # The rest of the download chain (hub/adapters/pipeline.py). seedbox.extra.quota_gib: the seedbox's quota.
    prowlarr: ServiceConfig = Field(
        default_factory=lambda: ServiceConfig(enabled=False, token_secret="prowlarr.api_key"))
    seedbox: ServiceConfig = Field(
        default_factory=lambda: ServiceConfig(enabled=True, password_secret="seedbox.password"))
    seedsync: ServiceConfig = Field(
        default_factory=lambda: ServiceConfig(enabled=False, password_secret="seedsync.password"))
    media_files: MediaFilesConfig = Field(default_factory=MediaFilesConfig)
    media_fix: MediaFixConfig = Field(default_factory=MediaFixConfig)
    mealie: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="mealie.token"))
    homebox: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, password_secret="homebox.password"))
    family_board: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, token_secret="family_board.admin_token"))
    trek: TrekConfig = Field(default_factory=lambda: TrekConfig(enabled=False, token_secret="trek.api_key"))
    show_player: ShowPlayerConfig = Field(default_factory=lambda: ShowPlayerConfig(enabled=False, token_secret="show_player.app_token"))
    firewalla: FirewallaConfig = Field(default_factory=FirewallaConfig)
    # The house guide, a web site of its own (hub/houseguide.py). `url` is set on the NAS, never in the repository.
    house_guide: ServiceConfig = Field(default_factory=lambda: ServiceConfig(enabled=False, timeout_s=10.0))
    tree_lights: TreeLightsConfig = Field(default_factory=lambda: TreeLightsConfig(enabled=False))
    apns: ApnsConfig = Field(default_factory=ApnsConfig)
    onepassword: OnePasswordConfig = Field(default_factory=OnePasswordConfig)
    vpn: VpnConfig = Field(default_factory=VpnConfig)
    youtube: YouTubeConfig = Field(default_factory=YouTubeConfig)
    app_update: AppUpdateConfig = Field(default_factory=AppUpdateConfig)
    tv_app: TvAppConfig = Field(default_factory=TvAppConfig)
    tv_fleet: TvFleetConfig = Field(default_factory=TvFleetConfig)
    artwork: ArtworkConfig = Field(default_factory=ArtworkConfig)
    dvr: DvrConfig = Field(default_factory=DvrConfig)
    assistant: AssistantConfig = Field(default_factory=AssistantConfig)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)
    playstation: PlayStationConfig = Field(default_factory=PlayStationConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    iptv_match: IptvMatchConfig = Field(default_factory=IptvMatchConfig)
    iptv: IptvConfig = Field(default_factory=IptvConfig)
    brain: BrainConfig = Field(default_factory=BrainConfig)
    printers: PrintersConfig = Field(default_factory=PrintersConfig)
    child_policy: ChildPolicy = Field(default_factory=ChildPolicy)
    smart: SmartConfig = Field(default_factory=SmartConfig)
    guest: GuestInfo = Field(default_factory=GuestInfo)
    house_mode: HouseModeConfig = Field(default_factory=HouseModeConfig)
    ambient: AmbientConfig = Field(default_factory=AmbientConfig)
    areas: dict[str, AreaOverride] = Field(default_factory=dict)
    floors: list[dict[str, Any]] = Field(default_factory=list)
    modes: list[ModeConfig] = Field(default_factory=list)
    favorites: list[str] = Field(default_factory=list)
    assets: dict[str, str] = Field(default_factory=dict)  # name -> path under data dir


def data_dir() -> Path:
    return Path(os.environ.get("HUB_DATA_DIR", "/data"))


def master_key_path() -> Path:
    return Path(os.environ.get("HUB_MASTER_KEY_FILE", "/run/secrets/hub_master_key"))


def load_config(path: Path | None = None) -> Config:
    if path is None:
        override = os.environ.get("HUB_CONFIG_FILE")
        path = Path(override) if override else data_dir() / "config.yaml"
    raw = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    patch = os.environ.get("HUB_CONFIG_PATCH")
    if patch:
        # A JSON object laid over the file, for a setting added from the NAS app's environment (the file lives on
        # the NAS dataset and isn't always at hand). Bad JSON is ignored rather than stopping the hub.
        try:
            extra = json.loads(patch)
        except ValueError:
            extra = None
        if isinstance(extra, dict):
            raw = _merge(raw, extra)
    return Config.model_validate(raw)


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out
