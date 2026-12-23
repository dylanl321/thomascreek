"""The media pipeline model (hub/mediapipe.py), with the real failures as cases.

Dec 23 2026 08:48 ET the house app said "79 downloads stuck". The live queue then held 83 rows: 43 Radarr rows for
films already on disk (completed, importPending, "No files found are eligible for import"), 1 film home but never
filed (New York Minute), 35 warning rows on the seedbox that were 17 downloads (Sonarr lists a season pack once per
episode) and 4 healthy downloads. Earlier cases: the seedbox quota (Dec 22, 127 torrents "Quota exceeded"),
TorrentLeech's active torrent limit (Dec 20), SeedSync copying one file at a time (Dec 21) and a service down.
"""

from __future__ import annotations

import asyncio
from typing import Any

from hub import mediapipe
from hub.mediapipe import Reads, build, issues_for

NOW = 1_798_033_557.0
HOUR = 3600.0


def movie(mid: int, title: str, has_file: bool, year: int = 2026, tmdb: int | None = None) -> dict[str, Any]:
    return {"id": mid, "title": title, "year": year, "tmdbId": tmdb or 100000 + mid, "hasFile": has_file}


def stale_row(i: int) -> dict[str, Any]:
    """A finished download whose film Radarr already has: the Dec 23 leftovers."""
    return {"id": 1000 + i, "movieId": 3000 + i, "movie": movie(3000 + i, f"Film {i}", True),
            "title": f"Film.{i}.2026.1080p.AMZN.WEB-DL.DDP5.1.H.264-FLUX", "size": 6e9, "sizeleft": 0,
            "status": "completed", "trackedDownloadStatus": "warning", "trackedDownloadState": "importPending",
            "downloadId": f"{i:040X}", "statusMessages": [{"title": "x", "messages": [
                f"No files found are eligible for import in /downloads/seedbox/radarr/Film.{i}"]}]}


def new_york_minute() -> dict[str, Any]:
    row = stale_row(99)
    row.update(movieId=1695, movie=movie(1695, "New York Minute", False, 2004),
               title="New.York.Minute.2004.DVDRip-CHAKRA", downloadId="1F6A1EFD1CCD08EF0A2A1A30705EE609E6EFBB11")
    return row


def crawling(mid: int, title: str, left: float, eta: str, size: float = 10e9) -> dict[str, Any]:
    return {"id": 2000 + mid, "movieId": mid, "movie": movie(mid, title, False), "title": f"{title}.1080p.BluRay",
            "size": size, "sizeleft": left, "status": "warning", "trackedDownloadStatus": "warning",
            "trackedDownloadState": "downloading", "timeleft": eta, "downloadId": f"{mid:040X}",
            "statusMessages": []}


def season_pack(sid: int, title: str, episodes: int, left: float) -> list[dict[str, Any]]:
    """Sonarr lists one row per episode of a pack, all with the same download id."""
    return [{"id": 5000 + sid * 100 + e, "seriesId": sid, "series": {"id": sid, "title": title, "year": 2022,
                                                                    "tvdbId": 900 + sid},
             "episode": {"seasonNumber": 1, "episodeNumber": e, "hasFile": False}, "episodeId": sid * 100 + e,
             "title": f"{title}.S01.1080p.NF.WEB-DL", "size": 21e9, "sizeleft": left, "status": "warning",
             "trackedDownloadStatus": "warning", "trackedDownloadState": "downloading", "timeleft": "38.11:20:02",
             "downloadId": f"{sid:040X}"} for e in range(1, episodes + 1)]


def healthy(mid: int, title: str) -> dict[str, Any]:
    return {"id": 3000 + mid, "movieId": mid, "movie": movie(mid, title, False), "title": f"{title}.720p",
            "size": 2e9, "sizeleft": 1e9, "status": "downloading", "trackedDownloadStatus": "ok",
            "trackedDownloadState": "downloading", "timeleft": "00:12:00", "downloadId": f"{mid + 7:040X}"}


def dec23_reads() -> Reads:
    radarr = [stale_row(i) for i in range(43)] + [new_york_minute()]
    radarr += [crawling(3455, "The Invitation", 0.76e9, "2.06:22:31"),
               crawling(3061, "Cliff Booth", 8.5e9, "29.08:04:19", 8.5e9)]
    radarr += [healthy(919, "Evil Dead"), healthy(1076, "First Blood")]
    sonarr = season_pack(308, "Olympo", 8, 10e9) + season_pack(354, "All Creatures Great and Small", 7, 12e9)
    return Reads(radarr_queue=radarr, sonarr_queue=sonarr, enabled={"radarr": True, "sonarr": True, "plex": True},
                 plex_recent=[])


def test_dec23_79_rows_are_a_few_titles_and_the_leftovers_are_not_stuck():
    titles, _ = build(dec23_reads(), {}, NOW)
    issues = issues_for(dec23_reads(), titles, NOW)
    # 43 leftovers are one issue, counted in rows, and never "stuck".
    assert issues["queue-stale"]["count"] == 43 and issues["queue-stale"]["status"] == "slow"
    assert all(titles[f"radarr:{3000 + i}"]["step"] == "library" for i in range(43))
    # Season packs fold into one title each, naming the episodes.
    olympo = titles["sonarr:308"]
    assert olympo["downloads"] == 1 and olympo["detail"].startswith("S01E01, S01E02, S01E03 and 5 more")
    assert olympo["step"] == "fetch" and olympo["status"] == "slow"
    # The crawler with a month to go is "barely moving"; a fine download is moving.
    assert titles["radarr:3061"]["issue"] == "seedbox-stalled"
    assert titles["radarr:919"]["status"] == "moving"
    assert issues["seedbox-stalled"]["count"] == 4  # Invitation, Cliff Booth, Olympo, All Creatures
    # New York Minute finished without a file: filing it, and after two hours it is stuck.
    nym = titles["radarr:1695"]
    assert nym["step"] == "file" and nym["status"] == "moving"
    later, _ = build(dec23_reads(), titles, NOW + 3 * HOUR)
    assert later["radarr:1695"]["status"] == "stuck" and later["radarr:1695"]["issue"] == "import-blocked"
    assert "No files found" in later["radarr:1695"]["note"]
    assert later["radarr:1695"]["since"] == NOW  # still the time it reached "file"


def test_the_map_headline_counts_titles_and_needs_you_says_the_honest_number(hub):
    mp = hub.mediapipe
    body = mp.apply(dec23_reads(), NOW)
    assert [s["id"] for s in body["steps"]] == ["ask", "find", "fetch", "bring", "file", "library", "watch"]
    fetch = next(s for s in body["steps"] if s["id"] == "fetch")
    assert fetch["status"] == "slow" and fetch["counts"]["slow"] == 4 and fetch["counts"]["moving"] == 2
    assert body["counts"]["leftover_rows"] == 43
    item = mp.attention()
    # Slow downloads wait in House upkeep (warn); only stuck ones reach Home and the push (bad).
    assert item is not None and item["text"] == "4 downloads running slow" and item["level"] == "warn"
    assert "79" not in item["text"]
    # Every issue has fixes (the contract's ids until hub/mediafix.py answers).
    stale = next(i for i in body["issues"] if i["id"] == "queue-stale")
    # hub/mediafix.py answers now and hides fixes whose service isn't connected (none is in this test).
    assert stale["fixes"][-1]["id"] == "recheck" and "facts" not in stale
    assert body["version"] == mp.apply(dec23_reads(), NOW + 1)["version"]  # nothing visible changed
    # The fix pass gets the facts the apps don't: every leftover row to clear.
    facts = next(i for i in mp.issues() if i["id"] == "queue-stale")["facts"]
    assert len(facts["rows"]) == 43 and facts["rows"][0]["app"] == "radarr"
    # Hours later New York Minute is still home but not filed: that one is stuck.
    mp.apply(dec23_reads(), NOW + 3 * HOUR)
    item = mp.attention()
    assert item is not None and item["level"] == "bad"
    assert item["text"].startswith("1 download stuck: "), item["text"]


def test_seedbox_full_is_one_bad_issue_with_a_meter():
    rows = [crawling(10 + i, f"Film {i}", 5e9, "00:00:00") for i in range(5)]
    for r in rows:
        r["statusMessages"] = [{"title": "x", "messages": ["Quota exceeded (1770 GiB of 1770 GiB)"]}]
    reads = Reads(radarr_queue=rows, enabled={"radarr": True, "seedbox": True},
                  seedbox_space={"used_bytes": 1770 * 2**30, "total_bytes": 1770 * 2**30})
    titles, _ = build(reads, {}, NOW)
    issues = issues_for(reads, titles, NOW)
    q = issues["seedbox-quota"]
    assert q["severity"] == "bad" and q["count"] == 5 and q["evidence"][0] == "1770 of 1770 GB used"
    body = mediapipe.compose(reads, titles, issues, NOW, {}, [])
    fetch = next(s for s in body["steps"] if s["id"] == "fetch")
    assert fetch["status"] == "stuck" and fetch["meter"] == {"used": 1770, "total": 1770, "unit": "GB"}
    assert body["headline"].startswith("The seedbox is full")


def test_tracker_limit_and_a_failed_download_are_named():
    tl = crawling(20, "Wicker", 5e9, "00:00:00")
    tl["statusMessages"] = [{"title": "x", "messages": ["Tracker: torrent limit reached"]}]
    reads = Reads(radarr_queue=[tl], enabled={"radarr": True})
    titles, _ = build(reads, {}, NOW)
    assert titles["radarr:20"]["issue"] == "tracker-limit" and titles["radarr:20"]["status"] == "stuck"


def test_seedsync_one_at_a_time_holds_finished_films_in_line():
    rows = []
    files = []
    for i in range(5):
        h = f"{i + 50:040X}"
        rows.append({"id": i, "movieId": 50 + i, "movie": movie(50 + i, f"Film {i}", False), "title": f"Film.{i}",
                     "size": 5e9, "sizeleft": 0, "status": "completed", "trackedDownloadState": "importPending",
                     "downloadId": h})
        files.append({"name": f"Film.{i}--{h.lower()}", "state": "downloading" if i == 0 else "default",
                      "local_size": 2e9 if i == 0 else 0, "remote_size": 5e9, "downloading_speed": 25e6})
    reads = Reads(radarr_queue=rows, seedsync_files=files,
                  seedsync_status={"server": {"up": True}, "controller": {"latest_remote_scan_failed": False}},
                  seedsync_config={"lftp": {"num_max_parallel_downloads": 1},
                                   "autoqueue": {"auto_delete_remote": True}},
                  enabled={"radarr": True, "seedsync": True})
    titles, _ = build(reads, {}, NOW)
    assert titles["radarr:50"]["step"] == "bring" and titles["radarr:50"]["status"] == "moving"
    assert titles["radarr:50"]["progress"] == 0.4
    assert {titles[f"radarr:{50 + i}"]["status"] for i in range(1, 5)} == {"waiting"}
    issues = issues_for(reads, titles, NOW)
    assert issues["bring-serial"]["count"] == 4 and issues["bring-serial"]["facts"]["parallel"] == 1
    body = mediapipe.compose(reads, titles, issues, NOW, {}, [])
    bring = next(s for s in body["steps"] if s["id"] == "bring")
    assert bring["status"] == "slow" and bring["rate"] == {"bytes_per_s": 25000000}


def test_a_service_down_makes_its_step_stuck_and_the_others_still_draw():
    reads = Reads(radarr_queue=[healthy(1, "A")], enabled={"radarr": True, "seedsync": True},
                  errors={"seedsync": "ConnectError: http://10.0.0.10:8800 refused"})
    titles, _ = build(reads, {}, NOW)
    issues = issues_for(reads, titles, NOW)
    assert "10.0.0.10" not in str(issues)  # addresses never leave the hub
    body = mediapipe.compose(reads, titles, issues, NOW, {}, [])
    by = {s["id"]: s for s in body["steps"]}
    assert by["bring"]["status"] == "stuck" and by["fetch"]["counts"]["moving"] == 1
    assert by["find"]["service"]["status"] == "unknown"  # no Prowlarr key yet: say how to add it


def test_a_title_walks_the_steps_and_its_journey_and_events_are_kept(hub):
    mp = hub.mediapipe
    row = healthy(7, "Wicker")
    mp.apply(Reads(radarr_queue=[row], enabled={"radarr": True, "plex": True}, plex_recent=[]), NOW)
    row = dict(row, sizeleft=0, status="completed", trackedDownloadState="importPending", timeleft=None)
    mp.apply(Reads(radarr_queue=[row], enabled={"radarr": True, "plex": True}, plex_recent=[]), NOW + 600)
    # Filed: the row is gone and Plex has it.
    body = mp.apply(Reads(radarr_queue=[], enabled={"radarr": True, "plex": True},
                          plex_recent=[{"kind": "movie", "title": "Wicker", "year": 2026}]), NOW + 1200)
    t = mp.title("radarr:7")
    assert t["step"] == "watch" and t["status"] == "done"
    assert [j["step"] for j in t["journey"]] == ["fetch", "file", "watch"]
    assert [e["step"] for e in t["events"]] == ["watch", "file"]
    watch = next(s for s in body["steps"] if s["id"] == "watch")
    assert watch["counts"]["done_24h"] == 1 and "arrived" in watch["headline"]
    # Survives a restart: a fresh model reads the journey back.
    again = mediapipe.MediaPipe(hub)
    again._db()
    assert again.titles["radarr:7"]["journey"][-1]["step"] == "watch"


def test_a_wanted_film_no_one_found_for_days_says_so_and_old_backlog_stays_off_the_map():
    wanted = [{"id": 1, "title": "Josephine", "year": 2026, "tmdbId": 11, "monitored": True, "hasFile": False,
               "isAvailable": True, "added": "2026-12-18T10:00:00Z"},
              {"id": 2, "title": "Wonder Woman", "year": 2017, "tmdbId": 12, "monitored": True, "hasFile": False,
               "isAvailable": True, "added": "2025-01-01T10:00:00Z"},
              {"id": 3, "title": "Avengers: Secret Wars", "year": 2027, "tmdbId": 13, "monitored": True,
               "hasFile": False, "isAvailable": False, "added": "2026-12-20T10:00:00Z"}]
    reads = Reads(radarr_queue=[], radarr_wanted=wanted, enabled={"radarr": True})
    titles, _ = build(reads, {}, NOW)
    assert set(titles) == {"radarr:1"}
    assert titles["radarr:1"]["issue"] == "no-release" and titles["radarr:1"]["status"] == "slow"


def test_routes_are_admin_only_and_answer_at_both_addresses(hub, people, monkeypatch):
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    hub.mediapipe.apply(dec23_reads(), NOW)
    monkeypatch.setattr(mediapipe.time, "time", lambda: NOW + 5)
    for path in ("/v1/admin/pipeline", "/v1/pipeline/map"):
        assert avery.client.get(path, headers=avery.h).status_code == 403
        r = dylan.client.get(path, headers=dylan.h)
        assert r.status_code == 200 and r.json()["counts"]["leftover_rows"] == 43
    r = dylan.client.get("/v1/pipeline/title/radarr:1695", headers=dylan.h)
    assert r.status_code == 200 and r.json()["journey"][-1]["step"] == "file"
    assert dylan.client.get("/v1/pipeline/title/radarr:424242", headers=dylan.h).status_code == 404
    r = dylan.client.get("/v1/pipeline/titles?status=slow", headers=dylan.h)
    assert {t["key"] for t in r.json()["titles"]} == {"radarr:3455", "radarr:3061", "sonarr:308", "sonarr:354"}
    assert "snapshots" in dylan.client.get("/v1/pipeline/history?hours=24", headers=dylan.h).json()


def test_a_refused_key_is_a_login_issue_not_a_service_down():
    """Live Dec 23: SeedSync answered 401 (no login saved on the hub yet). That is not "isn't answering", and a
    restart can't fix it: the step can't be seen until the key is saved on Connections."""
    reads = Reads(radarr_queue=[healthy(1, "A")], enabled={"radarr": True, "seedsync": True},
                  errors={"seedsync": "SeedSync answered 401"}, refused={"seedsync": 401})
    titles, _ = build(reads, {}, NOW)
    issues = issues_for(reads, titles, NOW)
    assert "seedsync-down" not in issues
    login = issues["seedsync-login"]
    assert login["status"] == "unknown" and login["facts"] == {"service": "seedsync", "http": 401}
    assert "Connections" in login["why"]
    body = mediapipe.compose(reads, titles, issues, NOW, {}, [])
    by = {s["id"]: s for s in body["steps"]}
    assert by["bring"]["status"] == "unknown" and by["bring"]["service"]["status"] == "unknown"
    assert body["status"] != "stuck"
    assert next(s for s in body["sources"] if s["id"] == "seedsync")["status"] == "unknown"
    assert all(f["id"] != "service_restart" for f in next(i for i in body["issues"]
                                                          if i["id"] == "seedsync-login")["fixes"])


class _Arr:
    """Radarr that answers /api/v3/movie/<id> from a set of filed ids."""
    enabled = True

    def __init__(self, filed: set[int]):
        self.filed, self.calls = filed, 0

    async def get_json(self, path: str, params: Any = None) -> Any:
        self.calls += 1
        mid = int(path.rsplit("/", 1)[1])
        return {"id": mid, "hasFile": mid in self.filed}


def test_leftover_rows_are_found_even_when_the_queue_copy_of_the_film_says_no_file(hub, monkeypatch):
    """Live Dec 23: Radarr's queue carries the movie as it was at grab time, so hasFile stayed false for 43 films
    already filed. The map read them as "filing it"; the library's own answer makes them leftovers."""
    mp = hub.mediapipe
    rows = [stale_row(i) for i in range(5)] + [new_york_minute()]
    for row in rows:
        row["movie"] = dict(row["movie"], hasFile=False)
    arr = _Arr({3000 + i for i in range(5)})
    monkeypatch.setattr(mp, "_svc", lambda name: arr if name == "radarr" else None)
    reads = Reads(radarr_queue=rows, enabled={"radarr": True})
    asyncio.run(mp._fresh_files(reads, NOW))
    titles, _ = build(reads, {}, NOW)
    issues = issues_for(reads, titles, NOW)
    assert issues["queue-stale"]["count"] == 5
    assert titles["radarr:1695"]["step"] == "file" and titles["radarr:1695"]["status"] != "done"
    calls = arr.calls
    asyncio.run(mp._fresh_files(Reads(radarr_queue=[dict(r, movie=dict(r["movie"], hasFile=False)) for r in rows]),
                                NOW + 60))
    assert arr.calls == calls  # cached for SLOW_S


def test_title_issues_carry_evidence_lines():
    reads = Reads(radarr_queue=[crawling(3061, "Cliff Booth", 8.5e9, "29.08:04:19", 8.5e9)],
                  enabled={"radarr": True})
    titles, _ = build(reads, {}, NOW)
    issues = issues_for(reads, titles, NOW)
    assert issues["seedbox-stalled"]["evidence"] and issues["seedbox-stalled"]["evidence"][0].startswith("Cliff Booth")


def test_nothing_finished_for_hours_is_said_plainly():
    """Dec 23: nothing finished on the seedbox after 6:50 PM Eastern the day before, while 25 downloads crawled."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/New_York")
    last = NOW - 20 * HOUR
    reads = Reads(radarr_queue=[crawling(3061, "Cliff Booth", 8.5e9, "29.08:04:19", 8.5e9), healthy(919, "Evil Dead")],
                  enabled={"radarr": True, "seedbox": True}, tz=tz,
                  seedbox_torrents=[{"name": "Old.Film.2026.1080p", "completion_on": last},
                                    {"name": "Older.Film", "completion_on": last - HOUR},
                                    {"name": "Crawling", "completion_on": 0}])
    reads.last_done = mediapipe.last_done(reads.seedbox_torrents)
    titles, _ = build(reads, {}, NOW)
    issues = issues_for(reads, titles, NOW)
    it = issues["nothing-finishing"]
    assert it["severity"] == "bad" and it["step"] == "fetch" and it["count"] == 1  # the fresh one waits
    assert it["title"].startswith("Nothing has finished downloading since ") and "yesterday" in it["title"]
    assert it["evidence"][0] == "Last finished: Old.Film.2026.1080p"
    body = mediapipe.compose(reads, titles, issues, NOW, {}, [])
    assert body["headline"] == it["title"]
    fetch = next(s for s in body["steps"] if s["id"] == "fetch")
    assert fetch["last_done"]["at"] == last and fetch["issues"][0] == "nothing-finishing"
    # Something finished an hour ago: no issue.
    reads.last_done = {"at": NOW - HOUR, "name": "x", "source": "seedbox"}
    assert "nothing-finishing" not in issues_for(reads, build(reads, {}, NOW)[0], NOW)


def test_without_the_seedbox_login_the_hub_still_notices_nothing_leaving_the_seedbox(hub):
    mp = hub.mediapipe
    reads = Reads(radarr_queue=[crawling(3061, "Cliff Booth", 8.5e9, "29.08:04:19", 8.5e9)], enabled={"radarr": True})
    mp.apply(reads, NOW)
    assert mp._last_fetch_exit(NOW + HOUR) is None  # too soon to say anything
    ld = mp._last_fetch_exit(NOW + 7 * HOUR)
    assert ld is not None and ld["watching"] and ld["at"] == NOW
    later = Reads(radarr_queue=reads.radarr_queue, enabled={"radarr": True}, last_done=ld)
    it = issues_for(later, build(later, {}, NOW + 7 * HOUR)[0], NOW + 7 * HOUR)["nothing-finishing"]
    assert it["severity"] == "warn" and "seedbox login" in it["evidence"][0]
    # A download that left the seedbox is the newer answer.
    done = dict(reads.radarr_queue[0], sizeleft=0, status="completed", trackedDownloadState="importPending",
                timeleft=None)
    mp.apply(Reads(radarr_queue=[done], enabled={"radarr": True}), NOW + 2 * HOUR)
    ld = mp._last_fetch_exit(NOW + 7 * HOUR)
    assert ld is not None and ld["at"] == NOW + 2 * HOUR and ld["name"] == "Cliff Booth"


def test_a_quiet_day_or_a_fresh_download_never_raises_nothing_finishing():
    old = {"at": NOW - 20 * HOUR, "name": "Old.Film", "source": "seedbox"}
    quiet = Reads(radarr_queue=[], enabled={"radarr": True, "seedbox": True}, last_done=old)
    assert "nothing-finishing" not in issues_for(quiet, build(quiet, {}, NOW)[0], NOW)
    fresh = Reads(radarr_queue=[healthy(919, "Evil Dead")], enabled={"radarr": True, "seedbox": True}, last_done=old)
    issues = issues_for(fresh, build(fresh, {}, NOW)[0], NOW)
    assert "nothing-finishing" not in issues


def test_an_issue_is_never_older_than_the_hub_has_seen_it():
    """Live: a no-release issue read 'for 406 days' from a film's old add date."""
    it = {"count": 0, "title_keys": [], "titles": []}
    mediapipe._add_title(it, {"key": "radarr:1", "name": "Old", "since": NOW - 406 * 86400, "first_seen": NOW - HOUR})
    assert it["since"] == NOW - HOUR
