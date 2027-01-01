"""The Connections page: every outside service and key in one place, each card saying in plain words what it is for,
what to enter, where to find it, and whether it works right now.

Rendering only. Saving still goes through admin_web's /admin/secrets routes; the field labels, kinds and "where to find
it" notes stay in admin_web.SECTIONS. This module adds what the page was missing (Dylan, Dec 23 2026: stuck not knowing
which login or key is wanted): a purpose per service, the shape of each value, whether a key is needed, optional or
only needed in one case, and the format check that catches a wrong kind of key before it is saved.

A saved password, key, token or access code is never shown. The few values marked `plain` (addresses, user names, ids)
are, so they can be read and corrected (Dylan, Dec 26 2026).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..state import Hub
from . import admin_health

e = html.escape

# need: "yes" = the service does nothing without it; "if" = only in the case the note names; "no" = never needed today.


@dataclass(frozen=True)
class KeyGuide:
    secret: str
    enter: str                      # what the value looks like, in plain words
    need: str = "yes"
    pattern: str | None = None      # a loose shape check; a mismatch says what was expected
    strict: bool = False            # True: a mismatch is not saved (only for shapes we are sure of)
    wrong: str = ""                 # the extra sentence when the shape is wrong (the usual mix-up)
    get_it: str | None = None       # this key's own page, when a card's keys are made in different places
    plain: bool = False             # True: not a secret, so it is typed in the open and the saved value is shown


@dataclass(frozen=True)
class Card:
    id: str
    title: str
    purpose: str                    # what turns on in the house when this works
    keys: tuple[KeyGuide, ...]
    services: tuple[str, ...] = ()  # admin_health.service_rows ids that report this card's live state
    on: tuple[str, ...] = ()        # config sections; the card shows when any of them is enabled (empty: always)
    optional: bool = False          # the whole card is a nice-to-have
    any_one: bool = False           # any one of the keys is enough; with none saved the card is wanted
    get_it: str | None = None       # public page where the key is made (shown as a link)
    open_cfg: str | None = None     # config section whose `url` is the service's own page on the home network
    extra: str | None = None        # "bambu", "playstation": its own sign-in sits in this card
    without: str = ""               # what is missing while it doesn't work
    notes: tuple[str, ...] = field(default_factory=tuple)


JWT = r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
HEX32 = r"[0-9a-fA-F]{32}"
KEY_ID = r"[A-Z0-9]{10}"

CARDS: tuple[Card, ...] = (
    Card("home_assistant", "Home Assistant",
         "Lights, locks, thermostats, the garage, sensors and the doorbell: most of the house app.",
         (KeyGuide("home_assistant.token", "One long line of letters and digits (about 180 characters) with two dots "
                   "in it.", pattern=JWT, strict=True,
                   wrong="A long-lived token is one long line with two dots in it; a password or a short code "
                         "won't work."),),
         services=("home_assistant", "ha_live"), on=("home_assistant",), open_cfg="home_assistant",
         without="the house app can't show or change anything in the house."),
    Card("push", "Push notifications",
         "Every phone notification: the doorbell, camera alerts, Dinner's ready, Needs you and the digest.",
         (KeyGuide("apns.auth_key_p8", "A file named AuthKey_ followed by 10 letters and digits, ending in .p8."),
          KeyGuide("apns.key_id", "10 capital letters and digits.", need="if", pattern=KEY_ID,
                   wrong="The Key ID is exactly 10 capital letters and digits, the part after AuthKey_ in "
                         "the file name.", plain=True)),
         services=("apns",), get_it="https://developer.apple.com/account/resources/authkeys/list",
         without="phones get no notifications at all."),
    Card("ai", "Claude (AI)",
         "Ask Thomas Creek, the house brain, AI rows and their reasons, camera one-liners and the digest. "
         "Everything still works without it, just plainer.",
         (KeyGuide("anthropic.api_key", "Starts with sk-ant- and is about 100 characters long.",
                   pattern=r"sk-ant-\S{20,}",
                   strict=True, wrong="A Claude API key always starts with sk-ant-."),),
         get_it="https://console.anthropic.com/settings/keys",
         without="the assistant and every AI step are off; the plain fallbacks run instead."),
    Card("plex", "Plex",
         "Plex films and shows on the TVs and phones, Continue watching from Plex, and sending playback to a TV.",
         (KeyGuide("plex.token", "About 20 letters, digits, dashes or underscores.", pattern=r"[A-Za-z0-9_-]{16,40}",
                   wrong="The token is the short value after X-Plex-Token= in the address, not your Plex password."),),
         services=("plex",), on=("plex",), open_cfg="plex", without="nothing from Plex shows on any screen."),
    Card("requests", "Requests and downloads",
         "Asking for a film or show from the app and following it until it's ready to watch.",
         (KeyGuide("jellyseerr.api_key", "A long run of letters and digits (often ending in =)."),
          KeyGuide("sonarr.api_key", "32 letters and digits (0-9 and a-f).", pattern=HEX32,
                   wrong="Sonarr's key is 32 characters from 0-9 and a-f."),
          KeyGuide("radarr.api_key", "32 letters and digits (0-9 and a-f).", pattern=HEX32,
                   wrong="Radarr's key is 32 characters from 0-9 and a-f."),
          KeyGuide("prowlarr.api_key", "32 letters and digits (0-9 and a-f).", need="if", pattern=HEX32,
                   wrong="Prowlarr's key is 32 characters from 0-9 and a-f.")),
         services=("jellyseerr", "sonarr", "radarr", "prowlarr"), on=("jellyseerr", "sonarr", "radarr", "prowlarr"),
         open_cfg="jellyseerr",
         without="requests can't be made from the app and the media pipeline can't follow them.",
         notes=("Prowlarr is only needed to see which indexers are failing on the media pipeline page.",)),
    Card("seedbox", "Seedbox and SeedSync",
         "Following downloads on the seedbox and their copy to the NAS, on the media pipeline page.",
         (KeyGuide("seedbox.url", "A web address starting with https://.", pattern=r"https?://\S+",
                   wrong="Paste the whole address of the qBittorrent page, starting with https://.", plain=True),
          KeyGuide("seedbox.username", "The user name you type on that page.", plain=True),
          KeyGuide("seedbox.password", "The password you type on that page."),
          KeyGuide("seedsync.api_key", "Only if SeedSync has an API key set (Settings, Web, API key).", need="if")),
         services=("seedbox", "seedsync"), on=("seedbox", "seedsync"),
         without="the pipeline can't see the seedbox step, so a stuck download there goes unnoticed.",
         notes=("SeedSync's two rows are only for when its page asks for a login.",)),
    Card("cameras", "Cameras (Frigate)",
         "Camera pictures, clips and alerts, on the phones and the TVs.",
         (KeyGuide("frigate.password", "Frigate's login password.", need="no"),),
         services=("frigate", "frigate_feeds"), on=("frigate",), open_cfg="frigate",
         without="no camera pictures or alerts.",
         notes=("No key needed: the hub uses Frigate's open port.",)),
    Card("truenas", "NAS (TrueNAS)",
         "Storage, apps and alerts from the NAS on the Systems page, backups and the weekly IT outlook.",
         (KeyGuide("truenas.api_key", "A number, a dash, then about 64 letters and digits (like 1-AbC…).",
                   pattern=r"\d+-[A-Za-z0-9]{16,}",
                   wrong="A TrueNAS API key starts with a number and a dash, like 1-AbC…"),),
         services=("truenas",), on=("truenas",), open_cfg="truenas", without="the NAS shows as unknown."),
    Card("firewalla", "Firewalla",
         "Kids' internet time, who's home by Wi-Fi, the network device list and network activity.",
         (KeyGuide("firewalla.msp_token", "A long run of letters and digits from the MSP page."),),
         services=("firewalla",), on=("firewalla",), get_it="https://my.firewalla.com",
         without="kids' internet controls, who's home and the network pages stop."),
    Card("mealie", "Meals (Mealie)",
         "Recipes, the dinner plan and the shopping list.",
         (KeyGuide("mealie.token", "One long line with two dots in it.", pattern=JWT,
                   wrong="A Mealie API token is one long line with two dots in it."),),
         services=("mealie",), on=("mealie",), open_cfg="mealie", without="no recipes, dinner plan or shopping list."),
    Card("trek", "Trips (TREK)",
         "Trips in the app; the machine client also lets the app and the assistant change them.",
         (KeyGuide("trek.api_key", "Starts with trek_.", pattern=r"trek_\S+", strict=True,
                   wrong="TREK API keys start with trek_. An MCP token won't work here."),
          KeyGuide("trek.mcp_client_id", "The client ID TREK shows after Register.", need="if", plain=True),
          KeyGuide("trek.mcp_client_secret", "The client secret TREK shows once after Register.", need="if")),
         services=("trek",), on=("trek",), open_cfg="trek", without="no trips in the app.",
         notes=("The two machine client rows are only for changing trips, not for seeing them.",)),
    Card("printer", "3D printer (Bambu H2S)",
         "The Workshop page: print progress, the printer's camera and its controls.",
         (KeyGuide("printer.h2s.access_code", "8 letters and digits, from the printer's screen.", need="if",
                   pattern=r"\S{8}", wrong="The access code is exactly 8 characters."),
          KeyGuide("printer.h2s.serial", "About 15 letters and digits, starting with 0.", need="if",
                   pattern=r"[0-9A-Z]{10,20}",
                   wrong="The serial is letters and digits only, usually starting with 09.", plain=True),
          KeyGuide("printer.h2s.host", "The printer's address on the home network, four numbers with dots.", need="if",
                   pattern=r"\d{1,3}(\.\d{1,3}){3}", wrong="Type the printer's IP address, like 10.0.1.50.",
                   plain=True)),
         services=("printer_h2s",), on=("printers",), extra="bambu",
         without="the Workshop page is empty.",
         notes=("Either sign in to the Bambu account below, or fill in the three printer rows. One is enough.",)),
    Card("projector", "Projector",
         "The wall tablet knows whether the projector is really on, and turns it on or off when the Apple TV didn't.",
         (KeyGuide("projector.host", "The projector's address on the home network, four numbers with dots.",
                   pattern=r"\d{1,3}(\.\d{1,3}){3}", wrong="Type the projector's IP address, like 10.0.1.50.",
                   plain=True),
          KeyGuide("projector.password", "The password set on the projector for PJLink.", need="if")),
         optional=True, without="the projector follows the Apple TV by itself, and the hub can't tell if it did.",
         notes=("To be turned on over the network, the projector's Standby Mode must keep communication on.",)),
    Card("playstation", "PlayStation",
         "The basement tablet turns the PlayStation on and off, switches the picture to it and presses its buttons.",
         (), optional=True, on=("playstation",), extra="playstation",
         notes=("In its settings, System, Power Saving, Features Available in Rest Mode: turn on Stay Connected to the "
                "Internet and Enable Turning On PS5 from Network, or it can only be turned off from the tablet.",
                "HDMI Device Link isn't needed for any of this.")),
    Card("show_player", "Christmas show",
         "Starting and stopping the Christmas light show from the app.",
         (KeyGuide("show_player.app_token", "The app token of the christmas-player service."),),
         services=("show_player",), on=("show_player",), without="the show can't be started from the app."),
    Card("family_board", "Family board",
         "Chores and events from the Family Command Center.",
         (KeyGuide("family_board.admin_token", "The board's admin token.", need="no"),),
         services=("family_board",), on=("family_board",), optional=True, open_cfg="family_board",
         notes=("Not needed on the home network: only if the hub ever reaches the board through its public address.",)),
    Card("metadata", "Artwork and ratings",
         "Posters, descriptions, logos and ratings on the TVs and phones.",
         (KeyGuide("tmdb.api_key", "32 letters and digits (0-9 and a-f).", pattern=HEX32, strict=True,
                   wrong="That looks like TMDB's long Read Access Token. Paste the short \"API Key\" from the "
                         "same page "
                         "(32 characters)."),
          KeyGuide("fanart.api_key", "32 letters and digits.", need="if", pattern=r"[0-9a-zA-Z]{32}",
                   wrong="A Fanart.tv personal key is 32 letters and digits."),
          KeyGuide("omdb.api_key", "8 letters and digits (0-9 and a-f), from the email OMDb sent.", need="if",
                   pattern=r"[0-9a-fA-F]{8}", wrong="An OMDb key is 8 characters, from the email OMDb sent.")),
         get_it="https://www.themoviedb.org/settings/api",
         without="titles show the provider's own pictures and no ratings.",
         notes=("TMDB is the one that matters. Fanart.tv and OMDb each add one extra: logos, and IMDb and Rotten "
                "Tomatoes ratings.",)),
    Card("subtitles", "Subtitles",
         "Finds subtitles for a film or episode that has none of its own, on the TVs and phones.",
         (KeyGuide("opensubtitles.api_key", "About 32 letters and digits.", need="if",
                   get_it="https://www.opensubtitles.com/en/consumers"),
          KeyGuide("subdl.api_key", "A run of letters and digits.", need="if", get_it="https://subdl.com/panel/api")),
         any_one=True, without="a title without its own subtitles has none.",
         notes=("One of the two is enough. With both, the hub searches both and has a spare when one is down or its "
                "downloads for the day are used up.",)),
    Card("iptv", "IPTV (extra lists)",
         "Live channels, films and series. Providers with a username and password are set up on the Watching page.",
         (KeyGuide("iptv.m3u_url", "A web address starting with http:// or https://.", need="if",
                   pattern=r"https?://\S+",
                   wrong="Paste the whole M3U address, starting with http."),
          KeyGuide("iptv.epg_url", "A web address starting with http:// or https://.", need="if",
                   pattern=r"https?://\S+",
                   wrong="Paste the whole guide address, starting with http.")),
         optional=True,
         notes=("Only for a provider that gave you an M3U link instead of a login. Logins live on Watching, "
                "IPTV providers.",)),
    Card("tv_app", "TV app builds (GitHub)",
         "Downloading new Thomas Creek TV builds so the hub can send them to the TVs.",
         (KeyGuide("github.tv_app_token", "Starts with github_pat_ (or ghp_ for an older kind).",
                   pattern=r"(github_pat_|ghp_)\S+", strict=True,
                   wrong="A GitHub token starts with github_pat_ or ghp_."),),
         optional=True, get_it="https://github.com/settings/personal-access-tokens/new",
         without="new TV builds have to be copied to the hub by hand."),
    Card("appstore", "App updates (TestFlight)",
         "Lets the hub see each new TestFlight build by itself and tell the phones to update.",
         (KeyGuide("appstore.auth_key_p8", "A file named AuthKey_ followed by 10 letters and digits, ending in .p8."),
          KeyGuide("appstore.issuer_id", "Five groups of letters and digits joined by dashes (a UUID).",
                   pattern=r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                   wrong="The Issuer ID looks like 12345678-abcd-1234-abcd-123456789abc.", plain=True),
          KeyGuide("appstore.key_id", "10 capital letters and digits.", need="if", pattern=KEY_ID,
                   wrong="The Key ID is exactly 10 capital letters and digits.", plain=True)),
         services=("app_update",), optional=True,
         get_it="https://appstoreconnect.apple.com/access/integrations/api",
         without="the hub only learns about a new build when a phone that has it checks in."),
    Card("youtube", "YouTube",
         "How many videos a channel has, in the add-from-YouTube wizard. Search works without it.",
         (KeyGuide("youtube.api_key", "Starts with AIza and is 39 characters long.", pattern=r"AIza\S{30,}",
                   strict=True,
                   wrong="A Google API key starts with AIza."),),
         optional=True, get_it="https://console.cloud.google.com/apis/library/youtube.googleapis.com"),
    Card("homebox", "Home inventory (Homebox)",
         "Searching the home inventory from the app and the assistant.",
         (KeyGuide("homebox.password", "The password of the Homebox account the hub signs in as."),),
         services=("homebox",), optional=True, open_cfg="homebox"),
    Card("pia", "Private VPN (PIA)",
         "The app's Private VPN button for grown-ups away from home.",
         (KeyGuide("vpn.pia.admin_username", "The letter p followed by digits, like p1234567.", pattern=r"p\d{5,}",
                   wrong="A PIA username is the letter p and digits, like p1234567, not your email.", plain=True),
          KeyGuide("vpn.pia.admin_password", "The password for that PIA account.")),
         services=("pia",), optional=True, get_it="https://www.privateinternetaccess.com/account/client-control-panel"),
    Card("onepassword", "1Password",
         "Lets the hub copy keys from the Thomas Creek Hub vault by itself, so they never need pasting here.",
         (KeyGuide("onepassword.service_account_token", "Starts with ops_ and is very long.", pattern=r"ops_\S+",
                   strict=True, wrong="A 1Password service account token starts with ops_."),),
         services=("onepassword",), optional=True),
)

GUIDE: dict[str, KeyGuide] = {k.secret: k for c in CARDS for k in c.keys}


def shown_value(h: Hub, name: str) -> str:
    """The saved value of a field that isn't a secret, or "". An address with a login or a query in it stays hidden."""
    g = GUIDE.get(name)
    value = str(h.vault.get(name) or "") if g is not None and g.plain else ""
    return "" if "://" in value and re.search(r"[@?#]", value) else value


# -- format check (used when saving) -----------------------------------------------------------------------------------
def check_value(name: str, value: str) -> tuple[bool, str]:
    """(save it?, a sentence for the person or ""). A clear mix-up of a key we know the shape of is refused; a looser
    shape only warns, because the key test after saving has the final word."""
    g = GUIDE.get(name)
    if g is None or not g.pattern or re.fullmatch(g.pattern, value.strip()):
        return True, ""
    from .admin_web import TEXT_FIELDS

    label = TEXT_FIELDS.get(name, name)
    if g.strict:
        return False, f"Not saved: that doesn't look like a {label}. {g.wrong or 'Expected: ' + g.enter}"
    return True, f"Saved {label}, but it doesn't look like one: {g.wrong or 'expected ' + g.enter} The test will tell."


# -- state ----------------------------------------------------------------------------------------------------
def _field_meta() -> dict[str, tuple[str, str, str]]:
    from .admin_web import SECTIONS

    return {f[0]: (f[1], f[2], f[3]) for sec in SECTIONS for f in sec["fields"]}


def _shown(h: Hub, c: Card) -> bool:
    if not c.on:
        return True
    return any(getattr(getattr(h.config, n, None), "enabled", False) for n in c.on)


def card_state(h: Hub, c: Card, services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """One state for the card: bad (not working), wanted (a needed key is missing), warn, ok, saved, optional."""
    if c.extra == "playstation":
        from .playstation_web import card_state as console_state

        return console_state(h)
    if c.id == "show_player" and h.holidays.away():  # nobody needs its key in January; Holidays says so in season
        return {"state": "optional", "pill": "Put away",
                "why": "Christmas is put away until its season (House, Holidays)."
                       + ("" if h.vault.has("show_player.app_token") else " It still needs its app token by then.")}
    keys = []
    for k in c.keys:
        have = h.vault.has(k.secret)
        keys.append((k, have, admin_health.key_state(h, k.secret) if have else None))
    svc = [services[s] for s in c.services if s in services]
    if c.extra == "bambu" and getattr(h, "bambu_cloud", None) is not None and h.bambu_cloud.signed_in:
        signed_in = True
    else:
        signed_in = False
    bad = [(k, st) for k, have, st in keys if st and st["state"] == "bad"]
    down = [s for s in svc if s.get("error")]
    missing = [k for k, have, _ in keys if not have and k.need == "yes"]
    warn = [(k, st) for k, have, st in keys if st and st["state"] in ("warn", "down")]
    saved = [k for k, have, _ in keys if have]
    meta = _field_meta()

    def label(k: KeyGuide) -> str:
        return meta.get(k.secret, (k.secret, "", ""))[0]

    if bad:
        k, st = bad[0]
        return {"state": "bad", "pill": "Not working", "why": f"{label(k)}: {st.get('detail') or 'refused'}"}
    if missing and not c.optional and not signed_in and not (c.extra == "bambu" and saved):
        ls = [label(k) for k in missing]
        names = ls[0] if len(ls) == 1 else ", ".join(ls[:-1]) + " and " + ls[-1]
        return {"state": "wanted", "pill": "Wanted",
                "why": f"Add the {names}" + (f": until then {c.without}" if c.without else ".")}
    if c.any_one and not saved:
        return {"state": "wanted", "pill": "Wanted",
                "why": f"Add the {' or the '.join(label(k) for k in c.keys)}: until then {c.without}"}
    if down:
        s = down[0]
        err = str(s["error"])
        why = err if err.startswith(str(s["title"])) else f"{s['title']}: {err}"  # no "Prowlarr: Prowlarr refused"
        return {"state": "bad", "pill": "Not answering", "why": why}
    if warn:
        k, st = warn[0]
        return {"state": "warn", "pill": "Check soon", "why": f"{label(k)}: {st.get('detail') or st['state']}"}
    ok_svc = [s for s in svc if s.get("ok")]
    ok_keys = [k for k, have, st in keys if st and st["state"] == "ok"]
    if ok_keys or ok_svc or signed_in:
        ms = next((s.get("ms") for s in ok_svc if s.get("ms")), None)
        return {"state": "ok", "pill": "Works", "why": f"Answering in {ms} ms." if ms else "Working."}
    if saved:
        return {"state": "saved", "pill": "Saved", "why": "Saved, not tested yet."}
    if missing and c.optional:
        return {"state": "optional", "pill": "Optional",
                "why": "Not set up. " + (f"Without it {c.without}" if c.without else "")}
    if svc and all(s.get("ok") for s in svc):
        return {"state": "ok", "pill": "Works", "why": c.notes[0] if c.notes else "Working."}
    if all(k.need == "no" for k in c.keys):
        return {"state": "ok", "pill": "Nothing needed", "why": c.notes[0] if c.notes else "Nothing to enter."}
    return {"state": "optional", "pill": "Not set up", "why": c.notes[0] if c.notes else "Not set up."}


def cards(h: Hub) -> list[tuple[Card, dict[str, Any]]]:
    services = {s.get("id") or s["title"]: s for s in admin_health.service_rows(h)}
    out = [(c, card_state(h, c, services)) for c in CARDS if _shown(h, c)]
    order = {"bad": 0, "wanted": 1, "warn": 2, "saved": 3, "ok": 4, "optional": 5}
    return sorted(out, key=lambda cs: order.get(cs[1]["state"], 9))


def summary(h: Hub) -> dict[str, int]:
    """Counts for the menu badge and other pages: needs_you = not working + wanted + check soon."""
    rows = cards(h)
    return {"needs_you": sum(1 for _, s in rows if s["state"] in ("bad", "wanted", "warn")),
            "ok": sum(1 for _, s in rows if s["state"] == "ok"), "total": len(rows)}


# -- html ----------------------------------------------------------------------------------------------------
STYLE = "<style>" + (Path(__file__).parent / "connections.css").read_text() + "</style>"

PILL_CLASS = {"bad": "pill-miss", "wanted": "pill-warn", "warn": "pill-warn", "ok": "pill-ok", "saved": "pill-ok",
              "optional": "pill-dim"}
FILTER = {"bad": "need", "wanted": "need", "warn": "need", "ok": "ok", "saved": "ok", "optional": "opt"}


def _key_pill(k: KeyGuide, have: bool, st: dict[str, Any] | None, card_optional: bool) -> str:
    if have:
        return admin_health.key_pill(st)
    if k.need == "no":
        return "<span class=pill-dim>Not needed</span>"
    if k.need == "if" or card_optional:
        return "<span class=pill-dim>Optional</span>"
    return "<span class=pill-warn>Wanted</span>"


def _key_html(h: Hub, csrf: str, c: Card, k: KeyGuide, meta: dict[str, tuple[str, str, str]]) -> str:
    label, kind, where = meta.get(k.secret, (k.secret, "text", ""))
    have = h.vault.has(k.secret)
    st = admin_health.key_state(h, k.secret) if have else None
    tested = h.keychecks.for_secret(k.secret) if have else []
    pill = _key_pill(k, have, st, c.optional)
    need = {"yes": "Needed" + (" for this to work" if not c.optional else " when you use this"),
            "if": "Only in the case below", "no": "Not needed today"}[k.need]
    if c.any_one:
        need = "Any one key on this card is enough"
    made = (f" <a href='{e(k.get_it)}' target=_blank rel=noopener>Where the key is made &#8599;</a>"
            if k.get_it else "")
    status = admin_health.key_line(st) if tested else (
        "<div class=dim style='margin-top:6px'>Saved. This kind of key isn't tested by itself.</div>" if have else "")
    remove = (f"<form method=post action=/admin/secrets/delete class=inline><input type=hidden name=csrf value={csrf}>"
              f"<input type=hidden name=name value='{e(k.secret)}'><button class=ghost "
              f"onclick=\"return confirm('Remove the saved {e(label)}?')\">Remove</button></form>" if have else "")
    test = admin_health.test_button(csrf, k.secret) if tested else ""
    if kind == "file":
        form = (f"<form method=post action=/admin/secrets enctype=multipart/form-data class=fform>"
                f"<input type=hidden name=csrf value={csrf}><input type=hidden name=name value='{e(k.secret)}'>"
                f"<input type=file name=file required><button>{'Replace' if have else 'Save'}</button></form>")
        chg = ""
    else:
        shown = shown_value(h, k.secret)
        form = (f"<div class=fform><input type={'text' if k.plain else 'password'} form=saveall "
                f"name='v:{e(k.secret)}' data-key='{e(label)}' class=kin value='{e(shown)}' "
                f"placeholder='{'Paste a new value to replace it' if have else 'Paste it here'}' "
                f"autocomplete=off autocapitalize=off spellcheck=false></div>")
        chg = "<span class=chg hidden>Changed</span> "
    return (f"<details class='key cx-k' id='k-{e(k.secret)}'><summary><span>{e(label)}</span><span>{chg}{pill}</span>"
            f"</summary><div class=kbody><dl><dt>What to enter</dt><dd>{e(k.enter)}</dd>"
            f"<dt>Where to find it</dt><dd>{e(where)}{made}</dd><dt>Needed?</dt><dd>{e(need)}</dd></dl>{status}"
            f"<div class=factions>{form}{test}{remove}</div></div></details>")


def _card_html(h: Hub, csrf: str, c: Card, s: dict[str, Any], meta: dict[str, tuple[str, str, str]]) -> str:
    links = []
    if c.open_cfg:
        url = getattr(getattr(h.config, c.open_cfg, None), "url", None)
        if url:
            links.append(f"<a href='{e(url)}' target=_blank rel=noopener>Open {e(c.title.split(' (')[0])} &#8599;</a>")
    if c.get_it:
        links.append(f"<a href='{e(c.get_it)}' target=_blank rel=noopener>Where the key is made &#8599;</a>")
    keys = "".join(_key_html(h, csrf, c, k, meta) for k in c.keys)
    if c.extra == "bambu":
        from .admin_web import _bambu_html

        keys += _bambu_html(h, csrf)
    if c.extra == "playstation":
        from .playstation_web import link_html

        keys += link_html(h, csrf)
    notes = "".join(f"<div class=cx-note>{e(n)}</div>" for n in c.notes)
    open_ = " open" if s["state"] in ("bad", "wanted") else ""
    saved = (f"{'Keys' if len(c.keys) > 1 else 'Key'}: "
             f"{len([k for k in c.keys if h.vault.has(k.secret)])} of {len(c.keys)} saved") if c.keys else "Set it up"
    return (f"<section class='cx-card {e(s['state'])}' id='c-{e(c.id)}' data-f={FILTER.get(s['state'], 'ok')}>"
            f"<div class=cx-head><div><h3>{e(c.title)}</h3><p class=cx-for>{e(c.purpose)}</p></div>"
            f"<span class={PILL_CLASS.get(s['state'], 'pill-dim')}>{e(s['pill'])}</span></div>"
            f"<p class=cx-why>{e(s['why'])}</p>"
            f"{'<div class=cx-links>' + ' · '.join(links) + '</div>' if links else ''}"
            f"<details class=cx-more{open_}><summary>{saved}</summary>"
            f"<div class=cx-keys>{keys}</div>{notes}</details></section>")


FILTER_JS = """(()=>{const bs=document.querySelectorAll('.cx-sum button');bs.forEach(b=>b.addEventListener('click',()=>{
bs.forEach(x=>x.classList.toggle('on',x===b));const f=b.dataset.f;document.querySelectorAll('.cx-card').forEach(c=>{
c.hidden=!!f&&c.dataset.f!==f})}))})();"""


def page_html(h: Hub, csrf: str) -> str:
    """The cards, a "needs you" list at the top, and filters."""
    meta = _field_meta()
    rows = cards(h)
    need = [(c, s) for c, s in rows if s["state"] in ("bad", "wanted", "warn")]
    n_ok = sum(1 for _, s in rows if s["state"] in ("ok", "saved"))
    n_opt = sum(1 for _, s in rows if s["state"] == "optional")
    if need:
        items = "".join(f"<div class='row {'bad' if s['state'] == 'bad' else 'warn'}'><div><span class=dot></span>"
                        f"<b>{e(c.title)}</b> · {e(s['why'])}</div><a href='#c-{e(c.id)}'>Fix</a></div>"
                        for c, s in need)
        todo = f"<h2 id=keys>What the hub wants from you</h2><div class='card cx-todo'>{items}</div>"
    else:
        todo = ("<h2 id=keys>What the hub wants from you</h2><div class=card><div class='row ok'><div><span class=dot>"
                "</span>Nothing. Every connection that's set up works.</div></div></div>")
    chips = (f"<div class=cx-sum><button class=on data-f=''>All {len(rows)}</button>"
             f"<button data-f=need>Needs you {len(need)}</button><button data-f=ok>Working {n_ok}</button>"
             f"<button data-f=opt>Optional, not set up {n_opt}</button></div>")
    body = "".join(_card_html(h, csrf, c, s, meta) for c, s in rows)
    return f"{STYLE}{todo}<h2>Every connection</h2>{chips}{body}<script>{FILTER_JS}</script>"


def keys_link_html(h: Hub, card_ids: tuple[str, ...], heading: str = "Keys for this page") -> str:
    """For another area page: the state of the keys it relies on, with a link to edit them on Connections."""
    meta = _field_meta()
    services = {s.get("id") or s["title"]: s for s in admin_health.service_rows(h)}
    rows = []
    for c in CARDS:
        if c.id not in card_ids or not _shown(h, c):
            continue
        s = card_state(h, c, services)
        labels = ", ".join(meta.get(k.secret, (k.secret, "", ""))[0] for k in c.keys)
        rows.append(f"<div class=row><div>{e(c.title)}<div class=dim>{e(labels)}</div></div>"
                    f"<div><span class={PILL_CLASS.get(s['state'], 'pill-dim')}>{e(s['pill'])}</span> "
                    f"<a href='/admin/connections#c-{e(c.id)}'>Edit on Connections</a></div></div>")
    if not rows:
        return ""
    return f"<h3>{e(heading)}</h3><div class=card>{''.join(rows)}</div>"
