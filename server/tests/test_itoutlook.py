"""House IT outlook: storage forecast, wearing disks, missed backups, the one line, and the upkeep hand-off."""

from __future__ import annotations

from types import SimpleNamespace
from zoneinfo import ZoneInfo

from hub import itoutlook as it

DAY = 86400.0
TZ = ZoneInfo("America/New_York")
NOW = 1_798_000_000.0  # Dec 23 2026
SIZE = 112e12


def grow(start_used: float, per_day: float, days: int) -> list[list[float]]:
    return [[NOW - (days - i) * DAY, start_used + per_day * i, SIZE] for i in range(days + 1)]


def test_forecast_waits_for_a_week_of_samples():
    f = it.forecast(grow(80e12, 50e9, 3), NOW)
    assert f["ready"] is False and f["nearly_days"] is None
    assert f["used_pct"] == round(100 * (80e12 + 150e9) / SIZE, 1)


def test_forecast_days_to_90_and_full():
    rows = grow(80e12, 100e9, 20)
    used = rows[-1][1]
    f = it.forecast(rows, NOW)
    assert f["ready"] and f["per_day"] == 100e9
    assert f["nearly_days"] == round((0.9 * SIZE - used) / 100e9)
    assert f["full_days"] == round((SIZE - used) / 100e9)


def test_forecast_not_growing():
    f = it.forecast(grow(80e12, -10e9, 10), NOW)
    assert f["ready"] and f["nearly_days"] is None and f["full_days"] is None


def test_add_sample_one_per_twelve_hours():
    samples: dict = {}
    pools = [{"name": "HDDs", "size": SIZE, "allocated": 80e12}, {"name": "boot", "size": 0}]
    assert it.add_sample(samples, pools, NOW)
    assert not it.add_sample(samples, pools, NOW + 3600)
    assert it.add_sample(samples, pools, NOW + 13 * 3600)
    assert list(samples) == ["HDDs"] and len(samples["HDDs"]) == 2


def test_storage_item_when_nearly_full_soon():
    items, words = it.storage_items({"HDDs": grow(90e12, 150e9, 14)}, NOW, TZ)
    assert items and items[0]["key"] == "itoutlook:pool:HDDs" and items[0]["level"] == "warn"
    assert "90% by" in words[0]
    calm, w2 = it.storage_items({"HDDs": grow(50e12, 1e9, 14)}, NOW, TZ)
    assert calm == [] and w2[0].startswith("HDDs 45% full, 90% by")


def test_storage_before_forecast_says_when_it_starts():
    items, words = it.storage_items({"HDDs": grow(81.6e12, 0, 0)}, NOW, TZ)
    assert items == [] and words == ["HDDs 73% full (forecast starts in 7 days)"]


POOLS = [{"name": "HDDs", "topology": {"data": [{"type": "RAIDZ1", "children": [
    {"disk": "sda", "status": "ONLINE", "stats": {"read_errors": 0, "write_errors": 0, "checksum_errors": 0}},
    {"disk": "sdb", "status": "ONLINE", "stats": {"read_errors": 1, "write_errors": 0, "checksum_errors": 3}},
    {"disk": "sdc", "status": "FAULTED", "stats": {}}]}]}}]


def test_disks_wearing_from_errors_heat_and_alerts():
    found = it.disk_errors(POOLS)
    assert found["sdb"]["errors"] == 4
    temps = {"sda": {"max": 42}, "sdb": {"max": 40}, "sdc": {"max": 51}}
    alerts = [{"formatted": "Device: /dev/sdb, 8 Currently unreadable (pending) sectors", "level": "CRITICAL"}]
    items, words = it.disk_items(found, {}, temps, alerts, {"sdb": 1})
    by = {i["key"]: i for i in items}
    assert set(by) == {"itoutlook:disk:sdb", "itoutlook:disk:sdc"}
    assert by["itoutlook:disk:sdb"]["level"] == "bad" and "3 new this week" in by["itoutlook:disk:sdb"]["why"]
    assert "51°C" in by["itoutlook:disk:sdc"]["why"]
    assert words == "2 of 3 disks wearing"


def test_disks_all_fine_line():
    found = {"sda": {"pool": "HDDs", "status": "ONLINE", "errors": 0}}
    items, words = it.disk_items(found, {"sda": "HDD"}, {"sda": {"max": 42.4}}, [], {})
    assert items == [] and words == "all 1 disks fine (warmest 42°C)"


def test_offsite_log_newest_saved_copy():
    lines = [
        {"t": "2026-12-22T08:44:00Z", "text": "snapshot 1a2b3c4d saved"},
        {"t": "2026-12-22T08:44:01Z", "text": "ID        Time                 Host             Tags     Size"},
        {"t": "2026-12-22T08:44:01Z", "text": "1a2b3c4d  2026-12-22 08:43:55  thomascreek-hub  nightly  5 GiB"},
    ]
    got = it.offsite_from_log(lines)
    assert got["last_ok"] == 1_797_929_040.0 and got["failed_at"] is None


def test_offsite_failure_after_last_copy_is_kept():
    lines = [{"t": "2026-12-20T08:00:00Z", "text": "snapshot 1a2b3c4d saved"},
             {"t": "2026-12-21T08:00:00Z", "text": "backup failed, next try in 1 hour"}]
    got = it.offsite_from_log(lines)
    assert got["failed_at"] and got["failed_at"] > got["last_ok"]


def test_backup_missed_and_on_time():
    late = {"app": "hub-offsite-backup", "state": "RUNNING", "last_ok": NOW - 3 * DAY, "failed_at": None}
    items, words = it.backup_items(late, [], NOW)
    assert items[0]["title"] == "Off-site backup missed" and items[0]["level"] == "bad"
    ok = {"app": "hub-offsite-backup", "state": "RUNNING", "last_ok": NOW - 5 * 3600}
    repl = it.replication_rows([{"name": "hub to HDDs", "enabled": True,
                                 "state": {"state": "FINISHED", "datetime": {"$date": (NOW - 6 * 3600) * 1000}}}])
    items, words = it.backup_items(ok, repl, NOW)
    assert items == [] and words == ["off-site copy 5 h ago", "local copies on time"]


def test_backup_stopped_app_and_failed_replication():
    stopped = {"app": "hub-offsite-backup", "state": "STOPPED", "last_ok": NOW - DAY}
    repl = it.replication_rows([{"name": "hub to HDDs", "enabled": True,
                                 "state": {"state": "ERROR", "datetime": {"$date": NOW * 1000}}}])
    items, words = it.backup_items(stopped, repl, NOW)
    keys = [i["key"] for i in items]
    assert keys == ["itoutlook:offsite", "itoutlook:local:hub to HDDs"]
    assert "off-site backup stopped" in words and "1 local backup missed" in words


def test_no_offsite_app_says_nothing():
    items, words = it.backup_items({"state": "missing"}, [], NOW)
    assert items == [] and words == []


def test_line_reads_as_one_sentence():
    text = it.line(["HDDs 73% full, 90% by Mar 4"], "all 8 disks fine (warmest 42°C)",
                   ["off-site copy 5 h ago", "local copies on time"])
    assert text == ("HDDs 73% full, 90% by Mar 4. All 8 disks fine (warmest 42°C). Off-site copy 5 h ago. "
                    "Local copies on time.")


class FakeDB:
    def __init__(self):
        self.kv: dict = {}

    def kv_get(self, k):
        return self.kv.get(k)

    def kv_set(self, k, v):
        self.kv[k] = v


def fake_hub():
    return SimpleNamespace(db=FakeDB(), policy=SimpleNamespace(tz=TZ),
                           config=SimpleNamespace(truenas=SimpleNamespace(extra={})),
                           truenas=SimpleNamespace(enabled=True))


def test_build_and_upkeep_items():
    h = fake_hub()
    o = it.ITOutlook(h)
    assert o.upkeep_items(h, NOW) == []
    raw = {
        "pools": [{"name": "HDDs", "size": SIZE, "allocated": 81.6e12, "topology": POOLS[0]["topology"]},
                  {"name": "boot-pool", "size": 2e11, "allocated": 1e10}],
        "disks": [{"name": "sda", "type": "HDD", "pool": "HDDs"}],
        "alerts": [{"klass": "AppUpdate", "formatted": "sdb update", "level": "INFO"}],
        "replication": [], "temps": {"sda": {"max": 41}},
        "offsite": {"app": "hub-offsite-backup", "state": "RUNNING", "last_ok": NOW - 4 * DAY},
    }
    out = o.build(raw, NOW)
    assert "boot-pool" not in out["pools"]
    assert out["items"][0]["key"] == "itoutlook:offsite"  # bad first
    o.latest = out
    jobs = o.upkeep_items(h, NOW)
    assert jobs[-1]["key"] == "itoutlook:line" and jobs[-1]["title"] == out["line"]
    assert all(j["ref"] == "thomascreek://nas" for j in jobs)
    assert "Off-site backup missed" in out["line"]


def test_offsite_log_as_the_live_nas_sends_it():
    """Lines and timestamps as TrueNAS 25.10.1 sent them for hub-offsite-backup on Dec 23 2026."""
    lines = [
        {"t": "2026-12-22 18:28:03.125979+00:00", "text": "snapshot b3f299f3 saved"},
        {"t": "2026-12-22 18:28:04.260598+00:00", "text": "ID        Time                 Host    Tags     Size"},
        {"t": "2026-12-22 18:28:04.260715+00:00", "text": "-" * 60},
        {"t": "2026-12-22 18:28:04.260797+00:00",
         "text": "b3f299f3  2026-12-22 18:27:16  thomascreek-hub  nightly  33.028 GiB"},
        {"t": "2026-12-22 18:28:04.260839+00:00", "text": "1 snapshots"},
    ]
    got = it.offsite_from_log(lines)
    assert abs(got["last_ok"] - 1_797_964_083.1) < 1 and got["failed_at"] is None
    assert it.replication_rows([{"name": "thomascreek-hub to HDDs", "enabled": True,
                                 "state": {"state": "FINISHED", "datetime": {"$date": 1798014674000}}}])[0][
        "last_at"] == 1798014674.0
