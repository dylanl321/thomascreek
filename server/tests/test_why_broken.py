""""Why is this broken?": stuck downloads are caught behind an "OK" Radarr/Sonarr, the explanation never carries a
secret or an address, only offered fixes run, and plain rules answer when AI can't."""

from __future__ import annotations

import json
import logging
from typing import Any

from hub import aiusage, downloadwatch, whybroken
from tests.test_brain import brain  # noqa: F401  (fixture)
from tests.test_tv_downloads import _sign_in

SECRET = "radarr-key-very-secret-123"


def _quota_rows(n: int) -> list[dict[str, Any]]:
    return [{"title": f"Film.{i}.2026.1080p.WEB-DL", "size": 100, "sizeleft": 100, "status": "warning",
             "trackedDownloadStatus": "warning",
             "statusMessages": [{"title": f"Film.{i}", "messages": ["Quota exceeded (1770 GiB of 1770 GiB)"]}]}
            for i in range(n)] + [{"title": "Fine.Film", "status": "downloading", "trackedDownloadStatus": "ok"}]


def _arrs(hub, monkeypatch, rows: list[dict[str, Any]], health: list[dict[str, Any]] | None = None) -> list:
    posted: list = []
    hub.vault.set("radarr.api_key", SECRET)
    for a in (hub.radarr, hub.sonarr):
        a.cfg.enabled, a.cfg.url = True, "http://arr.invalid"

        async def get_json(path: str, _a=a, **kw: Any) -> Any:
            if path == "/api/v3/queue":
                return {"records": rows if _a.name == "radarr" else []}
            if path == "/api/v3/health":
                return health or []
            return {}

        async def post_json(path: str, body: Any = None, _a=a, **kw: Any) -> Any:
            posted.append((_a.name, path, body))
            return {}

        monkeypatch.setattr(a, "get_json", get_json)
        monkeypatch.setattr(a, "post_json", post_json)
    return posted


def test_stuck_rows_group_by_reason_and_counts_ignore_sizes():
    s = downloadwatch.summarize({"radarr": _quota_rows(3)}, {"radarr": [
        {"type": "error", "source": "DownloadClientCheck", "message": "Unable to talk to http://u:p@seed.example.com:8080"}
    ]}, now=1.0)
    assert s["total"] == 4 and s["stuck"] == 3 and len(s["reasons"]) == 1 and s["reasons"][0]["count"] == 3
    assert s["client_down"] and "seed.example.com" not in json.dumps(s) and "u:p" not in json.dumps(s)
    assert s["reasons"][0]["titles"][0] == "Film.0.2026.1080p.WEB-DL"  # release names keep their dots


async def test_127_downloads_behind_an_ok_radarr_reach_needs_you(hub, people, monkeypatch):
    _arrs(hub, monkeypatch, _quota_rows(127))
    await hub.download_watch.check()
    from hub import needsyou

    found = [i for i in needsyou.items(hub) if i["kind"] == "downloads"]
    assert len(found) == 1 and found[0]["level"] == "bad"
    assert "127 downloads stuck" in found[0]["title"] + found[0]["why"]
    assert "Quota exceeded" in found[0]["why"]


async def test_a_few_stuck_rows_are_ordinary(hub, monkeypatch):
    _arrs(hub, monkeypatch, _quota_rows(2))
    await hub.download_watch.check()
    assert hub.download_watch.attention() is None


async def test_the_model_explains_from_clean_facts_and_offers_only_safe_fixes(hub, brain, people, monkeypatch):  # noqa: F811
    posted = _arrs(hub, monkeypatch, _quota_rows(30))
    await hub.download_watch.check()
    logging.getLogger("hub.radarr").warning("radarr said no to key %s at http://10.0.0.9:7878/api", SECRET)
    key = hub.download_watch.attention()["key"]
    fake = brain.use({"headline": "The seedbox is full", "cause": "Its quota is used up.",
                      "by_hand": ["Free space on the seedbox"], "fix": "downloads_recheck", "unsure": False})
    d = await whybroken.explain(hub, key)
    assert d["by"] == "ai" and d["headline"] == "The seedbox is full" and d["fix"]["id"] == "downloads_recheck"
    sent = json.dumps(fake.requests[0])
    assert SECRET not in sent and "10.0.0.9" not in sent and "Quota exceeded" in sent
    assert hub.db.one("SELECT * FROM ai_runs WHERE job='why_broken'")  # costed on the AI page
    # The same item again, nothing new: no second model call.
    assert (await whybroken.explain(hub, key))["at"] == d["at"] and len(fake.requests) == 1
    ok, msg = await whybroken.apply(hub, key, "downloads_recheck")
    assert ok and {p[2]["name"] for p in posted} == {"RefreshMonitoredDownloads", "CheckHealth"}
    ok, msg = await whybroken.apply(hub, key, "frigate_restart")
    assert not ok and "isn't offered" in msg


async def test_plain_rules_explain_when_ai_is_off_and_a_made_up_fix_is_dropped(hub, brain, people, monkeypatch):  # noqa: F811
    _arrs(hub, monkeypatch, _quota_rows(25))
    await hub.download_watch.check()
    key = hub.download_watch.attention()["key"]
    aiusage.set_on(hub, "why_broken", False)
    fake = brain.use({"headline": "x", "cause": "y", "by_hand": [], "fix": "none", "unsure": False})
    d = await whybroken.explain(hub, key, fresh=True)
    assert d["by"] == "rules" and "out of space" in d["headline"] and d["fix"] is None and fake.requests == []
    assert "switched off" in d["note"]
    aiusage.set_on(hub, "why_broken", True)
    brain.use({"headline": "Restart it", "cause": "y", "by_hand": [], "fix": "frigate_restart", "unsure": True})
    d = await whybroken.explain(hub, key, fresh=True)
    assert d["by"] == "ai" and d["fix"] is None and d["unsure"]


def test_a_service_that_cant_be_reached_gets_a_recheck(hub):
    item = {"kind": "service", "key": "service:mealie", "level": "bad", "title": "Recipes is down",
            "why": "ConnectError: All connection attempts failed", "link": "#services"}
    f = whybroken.facts(hub, item)
    offered = whybroken.fixes_for(hub, item, f)
    assert offered[0].id == "recheck"
    assert whybroken.by_rules(item, f, offered) == {
        "headline": "The hub can't reach it", "fix": "recheck",
        "cause": whybroken.RULES[4][2], "by_hand": whybroken.RULES[4][3]}


def test_api_is_admin_only_and_gone_items_say_so(hub, people):
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    assert avery.client.get("/v1/admin/why?key=downloads:x", headers=avery.h).status_code == 403
    r = dylan.client.get("/v1/admin/why?key=downloads:x", headers=dylan.h)
    assert r.status_code == 404 and "fixed" in r.json()["message"]
    assert avery.client.post("/v1/admin/why/fix", json={"key": "downloads:x", "fix": "recheck"},
                             headers=avery.h).status_code == 403


async def test_web_overview_links_why_and_the_page_runs_the_fix(hub, people, home_client, monkeypatch):
    posted = _arrs(hub, monkeypatch, _quota_rows(40))
    await hub.download_watch.check()
    key = hub.download_watch.attention()["key"]
    csrf = _sign_in(home_client, people)
    assert "/admin/why?key=" in home_client.get("/admin").text
    page = home_client.get(f"/admin/why?key={key}").text
    assert "out of space" in page and "Ask Radarr and Sonarr to look again" in page and SECRET not in page
    r = home_client.post("/admin/why/fix", data={"csrf": csrf, "key": key, "fix": "downloads_recheck"},
                         follow_redirects=False)
    assert r.status_code == 303 and posted
