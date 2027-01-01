"""ASGI app factory and server entry point."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse, Response

from . import __version__, startlog
from . import kidcerts  # noqa: F401 - imported at start so its quiet window counts from the hub's start
from .config import Config, data_dir, load_config, master_key_path
from .db import DB
from .routes import mcp as mcp_routes
from .routes import threadfin as threadfin_routes
from .routes import tvxtream as tvxtream_routes
from .routes import mediapipe as mediapipe_routes
from .routes import admin_web, links_web, wall_web, netdevices_web, agentpair, agentrooms, alerts, ambient, ambient_web, holidays_web, cloud, people_web, playlists_web, playstation_web, appupdate, art, assistant, auth, brain, cameras, catalog, climate, downloads, dvr, family, feasts, fleet_web, home, home_alerts, household, iptvplay, kitchen, layout, lights, me, media, media_requests, nas, network, people, printers, recipes, remotes, search, smart, titles, tree, trips, tvapp, tvfleet, tvguide, tvcameras, tvpair, tvphone, tvs, weather, youtube
from .routes.deps import http_error_handler
from .state import Hub
from .timings import HOST_EVERY_S, HostLoad, MeasuredPool, TimingMiddleware, Timings
from .routes import sends as sends_routes
from .routes import metrics as metrics_routes
from .routes import uselog as uselog_routes
from .routes import houseguide as houseguide_routes
from .routes import houserooms as houserooms_routes
from .routes import taste as taste_routes
from .routes import housemode as housemode_routes
from .routes import places as places_routes
from .routes import apps as apps_routes
from .routes import familyread as familyread_routes
from .routes import phonelogs, phoneproviders, tvpress
from .routes import scans as scans_routes
from .routes import sport as sport_routes
from .routes import mediafix as mediafix_routes
from .routes import netsense as netsense_routes
from .routes import netview_web
from .routes import routines as routines_routes
from .routes import devices as devices_routes
from .routes import ai as ai_routes
from .routes import ai_web
from .routes import upkeep as upkeep_routes
from .routes import mediamap_web
from .routes import agenttvs as agenttvs_routes
from .routes import agentwall as agentwall_routes
from .routes import tvapps as tvapps_routes
from .routes import wall as wall_routes
from .routes import wall_edit as walledit_routes
from .routes import wallfamily as wallfamily_routes
from .routes import wallcameras as wallcamera_routes
from .routes import wallmap as wallmap_routes
from .routes import wallmedia as wallmedia_routes
from .routes import wallmusic as wallmusic_routes
from .vault import Vault, load_master_key

SWITCH_INTERVAL_S = 0.001  # see `run`

log = logging.getLogger("hub")


def build_app(hub: Hub | None = None, *, start_background: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        h: Hub = app.state.hub
        zc = None
        dog = None
        host_task = None
        certs_task = None
        thumbs_task = None
        grade_task = None
        names_task = None
        report_task = None
        feed_task = None
        follow_task = None
        radar_task = None
        guide_task = None
        if start_background:
            # Worker threads that say how long a job waited for one (#474), on /v1/ping/timings as `pool`.
            pool = MeasuredPool()
            asyncio.get_running_loop().set_default_executor(pool)
            app.state.pool = pool
            startlog.step("server")
            # A hub whose loop is stuck restarts itself and leaves a note on where (see watchdog.py).
            from .watchdog import Watchdog

            dog = Watchdog(h.tv_catalog.path.parents[1])
            dog.start()
            app.state.watchdog = dog
            await h.start()
            startlog.step("hub")
            from .warm import after_serving, before_serving

            await before_serving(h)  # the first TV after a restart gets a warm hub (review P9)
            startlog.step("warm")
            app.state.warm_after = asyncio.create_task(after_serving(h))  # basic lineup and sport, behind the port
            from .warm import after_refresh

            rewarms: set[asyncio.Task[None]] = set()

            def rewarm() -> None:
                task = asyncio.get_running_loop().create_task(after_refresh(h))
                rewarms.add(task)  # kept, so it is not collected
                task.add_done_callback(rewarms.discard)

            h.tv_catalog.__dict__["on_refreshed"] = rewarm  # tvcatalog.refresh calls it

            async def host_loop() -> None:
                while True:
                    await asyncio.to_thread(app.state.host_load.sample)
                    await asyncio.sleep(HOST_EVERY_S)

            host_task = asyncio.create_task(host_loop())
            certs_task = asyncio.create_task(kidcerts.warm_later(h))  # a kids' page never waits for the scan
            if getattr(h, "tv_catalog", None) is not None:
                report_task = asyncio.create_task(h.tv_catalog.playlist_report_loop())
            if getattr(h, "tv_app", None) is not None:
                from . import playerthumbs

                thumbs_task = asyncio.create_task(playerthumbs.loop(h, h.tv_app.dir / "thumbs"))
                from . import provgrade

                grade_task = asyncio.create_task(provgrade.loop(h))
                names_task = asyncio.create_task(h.tv_names.loop())
            from . import sportfollow

            follow_task = asyncio.create_task(sportfollow.loop(h))  # a push as a followed team's game starts
            from . import houseguide

            guide_task = asyncio.create_task(houseguide.loop(h.house_guide))  # the hub's copy, for an internet outage
            radar_task = asyncio.create_task(h.wall_radar.run())  # the wall tablets' radar, before they ask
            if h.config.hub.bonjour:
                from .bonjour import advertise

                zc = await advertise(h)
            # The Threadfin feed's token rides in its query string (Threadfin can't send headers): kept out of the
            # access log. Added here, after uvicorn set up its loggers.
            from .threadfin import RedactToken

            logging.getLogger("uvicorn.access").addFilter(RedactToken())
            feed_task = _start_feed_port(app, h)
            startlog.step("announce")
            startlog.done()  # the port opens next
        yield
        warm_after = getattr(app.state, "warm_after", None)
        if warm_after is not None:
            warm_after.cancel()
        if host_task is not None:
            host_task.cancel()
        if certs_task is not None:
            certs_task.cancel()
        if thumbs_task is not None:
            thumbs_task.cancel()
        if grade_task is not None:
            grade_task.cancel()
        if names_task is not None:
            names_task.cancel()
        if report_task is not None:
            report_task.cancel()
        if feed_task is not None:
            feed_task.cancel()
        if follow_task is not None:
            follow_task.cancel()
        if radar_task is not None:
            radar_task.cancel()
        if guide_task is not None:
            guide_task.cancel()
        if zc is not None:
            await zc.async_close()
        await h.stop()
        from . import sidecar

        sidecar.shutdown()
        art = getattr(h, "artwork", None)
        if art is not None:
            art.flush()  # notes and matches kept since the last timed write
        if dog is not None:
            await dog.stop()

    app = FastAPI(
        title="Thomas Creek Hub",
        version=__version__,
        description="Home-side service for the Thomas Creek app. Holds every credential, enforces roles.",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    if hub is None:
        hub = default_hub()
    app.state.hub = hub
    app.state.timings = Timings()
    app.state.host_load = HostLoad()
    hub.timings, hub.host_load = app.state.timings, app.state.host_load  # for the admin page
    app.add_exception_handler(HTTPException, http_error_handler)  # type: ignore[arg-type]

    async def validation_handler(_req, exc: RequestValidationError):
        return JSONResponse({"error": "bad_request", "message": "Invalid request",
                             "fields": [".".join(str(p) for p in e["loc"][1:]) for e in exc.errors()]}, status_code=422)

    app.add_exception_handler(RequestValidationError, validation_handler)  # type: ignore[arg-type]

    @app.get("/v1/ping", tags=["meta"])
    async def ping() -> dict[str, Any]:
        """Unauthenticated: lets the app check it found the right hub."""
        return {"ok": True, "id": hub.config.hub.id, "name": hub.config.hub.name, "api": "v1", "version": __version__}

    @app.get("/v1/ping/stalls", tags=["meta"])
    async def ping_stalls(request: Request) -> dict[str, Any]:
        """Home network only, no sign-in: where the hub's loop was when it stopped answering for a few seconds
        (code locations only), so a hub that hangs can be diagnosed without a log or a key."""
        from .routes.deps import caller_ip, error

        if not hub.is_home(caller_ip(request, hub)):
            raise error(403, "not_home", "Only on the home network")
        dog = getattr(app.state, "watchdog", None)
        rows = list(dog.samples) if dog is not None else []
        return {"running": dog is not None, "stalls": rows[::-1]}

    @app.get("/v1/ping/timings", tags=["meta"])
    async def ping_timings(request: Request, window: int | None = None) -> dict[str, Any]:
        """Home network only, no sign-in: p50, p95 and the slowest answer per route (route templates only, never an
        address or an id), and how busy the NAS and the hub are. `window` = only the last that many seconds. `slow`:
        the last answers over a second, or failed (with `status`), with their own steps (Server-Timing names and
        milliseconds)."""
        from .routes.deps import caller_ip, error

        if not hub.is_home(caller_ip(request, hub)):
            raise error(403, "not_home", "Only on the home network")
        t: Timings = app.state.timings
        host: HostLoad = app.state.host_load
        tally = {k: {"n": int(v["n"]), "refused": int(v["refused"]), "last_at": round(v["last_at"])}
                 for k, v in sorted(app.state.callers.items())}
        return {"since": round(t.since), "version": __version__, "build": os.environ.get("HUB_BUILD"),
                "start": startlog.summary(),
                "proxies": len(hub._proxies), "callers": tally, "now_playing": _now_playing(),
                "sidecar": _sidecar(), "canon": _canon(), "find": _find(),
                "kid_certs": _kid_certs(),
                "firewalla": hub.firewalla.tally(),
                "host": host.last(), "host_hour": host.hour(),
                "pool": _pool(window), "routes": t.summary(window_s=float(window) if window else None),
                "slow": t.slow()}

    def _pool(window: int | None) -> dict[str, Any] | None:
        pool = getattr(app.state, "pool", None)
        return pool.summary(window_s=float(window) if window else None) if pool is not None else None

    def _sidecar() -> dict[str, Any]:
        from . import sidecar

        return sidecar.tally()

    def _find() -> dict[str, Any]:
        from . import tvfind

        return tvfind.tally()

    def _canon() -> dict[str, Any]:
        from . import iptvcanon

        out = iptvcanon.tally(hub.db)
        try:
            out["catalog"] = hub.tv_catalog.read_status()
        except Exception:  # noqa: BLE001 - a reading, never a reason for the page to fail
            pass
        return out

    def _kid_certs() -> dict[str, Any] | None:
        """How many of the kids' titles have an age rating yet, and how many each level leaves out: an unrated title
        is hidden from a child, so a short list after an update shows here. Counts only."""
        from . import kidcerts

        try:
            return {k: v for k, v in kidcerts.store(hub).status().items() if k != "saved"}
        except Exception:  # noqa: BLE001 - a reading, never a reason for the page to fail
            return None

    def _now_playing() -> dict[str, Any] | None:
        from . import nowplaying_live

        try:
            return nowplaying_live.tally(hub)
        except Exception:  # noqa: BLE001 - a reading, never a reason for the page to fail
            return None

    @app.get("/v1/ping/providers", tags=["meta"])
    async def ping_providers(request: Request, fresh: bool = False) -> dict[str, Any]:
        """Home network only, no sign-in: how far the hub gets with each IPTV provider address (name lookup,
        connection, TLS, the provider's answer to the hub's client and to a TV player's) and whether each login
        works. Addresses are numbered, never shown; no username or password. See hub/iptvprobe.py."""
        from . import iptvprobe
        from .routes.deps import caller_ip, error

        if not hub.is_home(caller_ip(request, hub)):
            raise error(403, "not_home", "Only on the home network")
        return await iptvprobe.reading(hub, force=fresh)

    @app.get("/v1/hello", tags=["meta"])
    async def hello() -> dict[str, Any]:
        """Unauthenticated: who this hub is, plus the SHA-256 of its TLS public key
        (the same `pin` as the Bonjour TXT record) so a phone that typed the address
        can check it reached the right hub before trusting the certificate."""
        from .tls import ensure_tls, spki_fingerprint

        if not hasattr(app.state, "pin"):
            cert, _ = ensure_tls(hub.config)
            app.state.pin = spki_fingerprint(cert)
        return {"name": hub.config.hub.name, "id": hub.config.hub.id, "api": "v1",
                "version": __version__, "pin": app.state.pin}

    # Unauthenticated sign-in steps, rate-limited for callers away from home (the hub is
    # published through a reverse proxy). Home callers are never limited.
    limited = ("/v1/enroll", "/v1/auth/challenge", "/v1/auth/token", "/v1/hello", "/v1/ping", "/admin", "/oauth/",
               "/phone", "/v1/cloud/join")
    hits: dict[str, list[float]] = {}

    @app.middleware("http")
    async def away_rate_limit(request, call_next):
        per_min = hub.config.hub.away_auth_per_minute
        path = request.url.path
        if per_min > 0 and path.startswith(limited):
            peer = request.client.host if request.client else None
            ip = hub.client_ip(peer, request.headers.get("x-forwarded-for")) or "unknown"
            if not hub.is_home(ip if ip != "unknown" else None):
                now = time.monotonic()
                recent = [t for t in hits.get(ip, []) if now - t < 60]
                if len(recent) >= per_min:
                    hits[ip] = recent
                    return JSONResponse({"error": "rate_limited", "message": "Too many tries. Wait a minute."},
                                        status_code=429, headers={"Retry-After": "60"})
                recent.append(now)
                hits[ip] = recent
                if len(hits) > 5000:  # forget idle callers
                    for k in [k for k, v in hits.items() if not v or now - v[-1] > 60]:
                        hits.pop(k, None)
        return await call_next(request)

    # How callers reach the hub (direct, through the listed proxy, or forwarded by a machine that isn't listed), and
    # how many of each were refused. Read on /v1/ping/timings `callers`: a phone on mobile data shows up as
    # proxy_away, and its home-only calls as refused. Counts only, never an address.
    callers: dict[str, dict[str, float]] = {}
    app.state.callers = callers
    warned: dict[str, float] = {}

    @app.middleware("http")
    async def caller_tally(request, call_next):
        peer = request.client.host if request.client else None
        kind = hub.caller_kind(peer, request.headers.get("x-forwarded-for"))
        resp = await call_next(request)
        row = callers.setdefault(kind, {"n": 0, "refused": 0, "last_at": 0.0})
        row["n"] += 1
        row["last_at"] = time.time()
        if resp.status_code == 403:
            row["refused"] += 1
        if kind in ("forwarded_untrusted", "proxy_unnamed") and time.time() - warned.get(kind, 0) > 3600:
            warned[kind] = time.time()
            log.warning("a request came %s; it counts as away. Check hub.trusted_proxies against the reverse "
                        "proxy's network", "through an unlisted proxy" if kind == "forwarded_untrusted"
                        else "from the listed proxy without naming its caller")
        return resp

    @app.middleware("http")
    async def admin_session_renew(request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/admin"):
            admin_web.renew_session(request, resp, hub)
        return resp

    @app.middleware("http")
    async def security_headers(request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    # Playback passes (the pass in the address is the whole permission, no cookie or bearer) may be opened by a
    # cast receiver: a Chromecast or a Cast-enabled hotel TV is a web page on another origin, so it needs CORS to
    # read the HLS lists and ranges. Nothing else on the hub answers another origin.
    cast_paths = ("/v1/tv/phone/file/", "/v1/tv/phone/live/", "/v1/tv/phone/cast/", "/v1/tv/plex/file/",
                  "/v1/media/hls/")

    @app.middleware("http")
    async def cast_cors(request, call_next):
        if not request.url.path.startswith(cast_paths):
            return await call_next(request)
        cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
                "Access-Control-Allow-Headers": "Range, Content-Type",
                "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges, Content-Type",
                "Access-Control-Max-Age": "3600"}
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors)
        resp = await call_next(request)
        for k, v in cors.items():
            resp.headers[k] = v
        return resp

    app.include_router(mcp_routes.router)  # MCP for outside AI apps, and its OAuth sign-in
    app.include_router(sends_routes.router)  # films and shows sent to the kids' iPads
    app.include_router(uselog_routes.router)  # what each person taps, so screens learn from use (hub/uselog.py)
    app.include_router(metrics_routes.router)  # app usage, errors, crashes and timings (hub/metrics.py)
    app.include_router(metrics_routes.pages)
    app.include_router(sport_routes.router)  # follow my teams (hub/sportfollow.py)
    app.include_router(mediafix_routes.router)  # pipeline fixes (hub/mediafix.py)
    app.include_router(netsense_routes.router)  # the home network in plain words (hub/netsense.py)
    app.include_router(netsense_routes.pages)
    app.include_router(netview_web.pages)  # the Network overview and Security pages (hub/netview.py)
    app.include_router(houserooms_routes.router)  # the dollhouse's own rooms, private to this hub (hub/houserooms.py)
    app.include_router(houseguide_routes.router)  # the house guide, also with no internet (hub/houseguide.py)
    app.include_router(taste_routes.router)  # each person's taste profile (hub/taste.py)
    app.include_router(places_routes.router)  # one line per room, ranked (hub/places.py, house app Places)
    app.include_router(apps_routes.router)  # full app/system directory with live status and pinning (hub/apps.py)
    app.include_router(housemode_routes.router)  # which mode the house is in, and a grown-up's pick (hub/housemode.py)
    app.include_router(routines_routes.router)  # suggested routines and the daily digest
    app.include_router(devices_routes.router)  # dead devices' fixes and plain names (hub/devsweep.py, devnames.py)
    app.include_router(familyread_routes.router)  # photo to board/list/recipe drafts, dinner ideas (hub/familyread.py)
    app.include_router(ai_routes.router)  # the AI page and "Why is this broken?" (hub/aiusage.py, hub/whybroken.py)
    app.include_router(ai_web.pages)
    app.include_router(mediapipe_routes.router)  # the media pipeline map (hub/mediapipe.py)
    app.include_router(upkeep_routes.router)  # House upkeep and the fix log (hub/selffix.py)
    app.include_router(mediamap_web.pages)  # the media pipeline map (hub/mediamap.py)
    app.include_router(scans_routes.router)  # Room Scanner uploads and their room plans (hub/scans.py)
    app.include_router(wallcamera_routes.router)  # the wall's camera pictures and live video (hub/wallcameras.py)
    app.include_router(wallmap_routes.router)  # the house as a floor plan (hub/wallmap.py)
    app.include_router(wallmap_routes.pages)
    app.include_router(wallmedia_routes.router)  # Watch on the room's TV, from the wall (hub/wallmedia.py)
    app.include_router(wallmusic_routes.router)  # music on the house speakers, from the wall (hub/wallmusic.py)
    app.include_router(walledit_routes.router)  # a screen changed on the tablet itself (hub/walledit.py)
    app.include_router(wallfamily_routes.router)  # notes on the wall (hub/wallnotes.py)
    app.include_router(tvapps_routes.router)  # an agent login puts another app on a TV
    app.include_router(tvapps_routes.pages)  # before fleet_web, whose /admin/devices/{id} would take "apps"
    app.include_router(agenttvs_routes.router)  # an agent login names a TV and says who it is for
    app.include_router(agentwall_routes.router)  # an agent login moves and removes wall tablets
    app.include_router(wall_routes.router)  # wall tablet screens (hub/wallscreens.py)
    for r in (auth.router, alerts.router, home.router, people.router, media_requests.router, media.router, family.router, feasts.router, trips.router, network.router,
              cameras.router, kitchen.router, nas.router, printers.router, remotes.router, tvapp.router, tvapp.tv_router, tvguide.router, tvphone.router, tvpress.router, phonelogs.router, phoneproviders.router, catalog.router, iptvplay.router, tvfleet.router, tvpair.router, tvs.router, tvs.tv_router, home_alerts.router, tvcameras.router, ambient.router, art.router, dvr.router, titles.router, layout.router, recipes.router, search.router, lights.router, tree.router, appupdate.router, lights.pages, admin_web.api, admin_web.pages, people_web.pages, netdevices_web.pages, links_web.pages, wall_web.pages, playlists_web.pages, playstation_web.router, ambient_web.pages, holidays_web.pages, fleet_web.pages, downloads.router, cloud.router, agentpair.router, agentrooms.router, threadfin_routes.router, tvxtream_routes.router,
              assistant.router, brain.router, youtube.router, smart.router, weather.router, climate.router, me.router, household.router, household.pages):
        app.include_router(r)
    # Outermost, so its time covers every other middleware too.
    app.add_middleware(TimingMiddleware, timings=app.state.timings)
    return app


FEED_PATHS = ("/v1/threadfin/",)
# The Android TVs' provider lists and streams through the hub (hub/tvxtream.py), at the paths a stock Xtream client
# asks for. Their stock client doesn't trust the hub's own certificate, so they come here too.
XTREAM_PATHS = ("/player_api.php", "/xmltv.php", "/live/", "/movie/", "/series/", "/timeshift/")


def feed_only(app: Any) -> Any:
    """The ASGI app of the plain-HTTP feed port: the Threadfin feed paths, answered by the hub's own app; every
    other path is a 404, so nothing else on the hub is ever served without TLS."""

    async def serve(scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and str(scope.get("path") or "").startswith(FEED_PATHS + XTREAM_PATHS):
            await app(scope, receive, send)
            return
        if scope.get("type") == "lifespan":  # the hub's own app already started; this port has nothing to start
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope.get("type") != "http":
            return
        await send({"type": "http.response.start", "status": 404,
                    "headers": [(b"content-type", b"text/plain"), (b"cache-control", b"no-store")]})
        await send({
            "type": "http.response.body",
            "body": b"Only the Threadfin and TV feeds are served on this port.\n",
        })

    return serve


def _start_feed_port(app: Any, h: Hub) -> asyncio.Task[None] | None:
    """Serve the Threadfin feed on `hub.feed_port` without TLS (Threadfin and Plex don't trust the hub's own
    certificate), next to the main port. A port already taken only logs; the feed still answers on the main port."""
    port = int(getattr(h.config.hub, "feed_port", 0) or 0)
    if port <= 0:
        return None
    import uvicorn

    class _Quiet(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):  # type: ignore[override]  # the main server handles the signals
            yield

    server = _Quiet(uvicorn.Config(feed_only(app), host=h.config.hub.listen_host, port=port, lifespan="off",
                                   proxy_headers=False, server_header=False, access_log=False, log_level="warning"))

    async def run() -> None:
        try:
            await server.serve()
        except (OSError, SystemExit) as exc:
            log.warning("threadfin feed port %s didn't open (%s); the feed still answers on the main port",
                        port, type(exc).__name__)
        except asyncio.CancelledError:
            server.should_exit = True
            raise

    return asyncio.create_task(run())


class _RedactAccess(logging.Filter):
    """Uvicorn's access line carries the full address. One with a login in it keeps only its first part."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = args[2]
            if path.startswith(XTREAM_PATHS) or "password=" in path or "token=" in path:
                cut = path.split("?", 1)[0]
                if cut.startswith(XTREAM_PATHS[2:]):
                    cut = "/" + cut.strip("/").split("/", 1)[0] + "/…"
                record.args = (*args[:2], cut + ("?…" if "?" in path else ""), *args[3:])
        return True


def default_hub(config: Config | None = None) -> Hub:
    cfg = config or load_config()
    vault = Vault(data_dir() / "vault.json", load_master_key(master_key_path()))
    startlog.step("settings and keys")
    db = DB(data_dir() / "hub.db")
    startlog.step("database")
    hub = Hub(cfg, vault, db)
    startlog.step("parts")
    return hub


def _preload() -> None:
    """Import the big SDKs before the hub listens. Imported lazily on first use, `anthropic` took 40 s on the live
    hub (Nov 19 2026, busy CPU), holding the loop and every request with it. Missing ones are fine (tests, dev)."""
    import importlib

    for name in ("anthropic", "websockets", "aiomqtt", "zeroconf.asyncio", "httpcore"):
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - the feature that needs it says so when used
            pass


def run() -> None:
    import uvicorn

    from .tls import ensure_tls

    logging.basicConfig(level=os.environ.get("HUB_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs every request's full address at INFO, query string included: an IPTV password or an API key
    # passed as ?key= would land in the container log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # A TV's Xtream login sits in the address of its list and stream requests (hub/tvxtream.py): never in the log.
    logging.getLogger("uvicorn.access").addFilter(_RedactAccess())
    # Provider list reads run in a child process, so they never hold up a request (catalogjob.py).
    os.environ.setdefault("HUB_CATALOG_CHILD", "1")
    # The sport channel match runs in a helper process that stays up (sidecar.py).
    os.environ.setdefault("HUB_SIDECAR", "1")
    # The event loop gives up the GIL on every SQLite call and waits for it back while a worker thread parses the
    # catalog; at Python's 5 ms switch interval a loop tick with a few hundred small reads took 10 to 20 s after a
    # start (Nov 19 2026, /v1/ping/stalls). A shorter interval hands it back sooner, at a small cost to the parse.
    sys.setswitchinterval(SWITCH_INTERVAL_S)
    startlog.begin()
    startlog.step("python and the hub's code")
    _preload()
    startlog.step("libraries")
    hub = default_hub()
    cert, key = ensure_tls(hub.config)
    app = build_app(hub)
    startlog.step("routes")
    uvicorn.run(app, host=hub.config.hub.listen_host, port=hub.config.hub.listen_port,
                ssl_certfile=str(cert), ssl_keyfile=str(key), proxy_headers=False, server_header=False,
                log_level=os.environ.get("HUB_LOG_LEVEL", "info").lower())
