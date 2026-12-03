"""House-app features with nothing behind them are hidden or explained by the hub (hub/features.py)."""

from __future__ import annotations

import asyncio

from hub.youtube import SEEDED_KEY, YouTube


def _features(phone):
    r = phone.client.get("/v1/home", headers=phone.h)
    assert r.status_code == 200, r.text
    return r.json()["features"]


def test_unset_features_are_hidden_from_family_and_explained_to_admin(people, hub):
    dylan, avery, theo = (people["phones"][n] for n in ("Dylan", "Avery", "Theo"))
    f = _features(dylan)
    # Homebox has no password and isn't on; the printer has no access code; Mealie isn't set up.
    assert f["inventory"]["state"] == "setup" and f["inventory"]["hidden"] is False
    assert "password" in f["inventory"]["detail"] and f["inventory"]["keys"] == ["homebox.password"]
    assert f["workshop"]["state"] == "setup" and "printer.h2s.access_code" in f["workshop"]["keys"]
    assert f["recipes"]["state"] == "setup"
    for p in (avery, theo):
        g = _features(p)
        for fid in ("inventory", "workshop", "recipes"):
            assert g[fid]["hidden"] is True and "detail" not in g[fid] and g[fid]["state"] == "setup"


def test_youtube_empty_then_ready(people, hub):
    dylan = people["phones"]["Dylan"]
    f = _features(dylan)["youtube"]
    assert f == {"state": "empty", "title": "Kids' YouTube", "count": 0, "detail": "Add a channel to start",
                 "hidden": False}
    hub.db.insert("yt_sources", {"id": "yts_1", "kind": "channel", "url": "u", "title": "T", "created_at": 1.0})
    assert _features(dylan)["youtube"]["state"] == "ready"
    hub.config.youtube.enabled = False
    assert _features(dylan)["youtube"] == {"state": "off", "title": "Kids' YouTube", "hidden": True}


def test_inventory_ready_with_password(people, hub):
    hub.homebox.cfg.enabled = True
    hub.homebox.cfg.url = "http://homebox.test"
    hub.vault.set("homebox.password", "pw")
    f = _features(people["phones"]["Avery"])["inventory"]
    assert f["state"] == "ready" and f["hidden"] is False and f["detail"] == "Where is it?"


def test_recipe_count_comes_from_mealie(people, hub, monkeypatch):
    hub.mealie.cfg.enabled = True
    hub.mealie.cfg.url = "http://mealie.test"

    async def recipes(**kw):
        return {"items": [], "total": 22}

    monkeypatch.setattr(hub.mealie, "recipes", recipes)
    asyncio.run(hub.features._count_recipes())
    f = _features(people["phones"]["Theo"])["recipes"]
    assert f["state"] == "ready" and f["count"] == 22 and f["hidden"] is False


def test_admin_setup_list_names_keys(hub):
    ids = {f["id"]: f for f in hub.features.setup_list()}
    assert set(ids) >= {"inventory", "workshop"}
    assert "homebox.password" in ids["inventory"]["keys"]


def test_starter_channels_seed_once(hub, tmp_path, monkeypatch):
    hub.youtube = YouTube(hub, tmp_path / "youtube")
    added = []

    async def add(url, follow, person_id, latest=None, quality=None):
        added.append((url, follow, latest, quality))
        if "UCRFIPG2u1DxKLNuE3y2SjHA" in url:
            raise RuntimeError("lookup failed")
        hub.db.insert("yt_sources", {"id": f"yts_{len(added)}", "kind": "channel", "url": url, "title": url[-6:],
                                     "created_at": 1.0})
        return {"title": url[-6:]}

    monkeypatch.setattr(hub.youtube, "add", add)
    out = asyncio.run(hub.youtube.seed_starter())
    n = len(hub.config.youtube.starter)
    assert len(added) == n and len(out) == n - 1
    assert all(a[1] is True and a[2] == 5 and a[3] == 720 for a in added)
    assert hub.db.kv_get(SEEDED_KEY)["added"] == out
    # Never again, even after every source is removed.
    hub.db.execute("DELETE FROM yt_sources")
    assert asyncio.run(hub.youtube.seed_starter()) == [] and len(added) == n


def test_starter_seed_skips_a_hub_that_already_has_youtube(hub, tmp_path, monkeypatch):
    hub.youtube = YouTube(hub, tmp_path / "youtube")
    hub.db.insert("yt_sources", {"id": "yts_x", "kind": "channel", "url": "u", "title": "T", "created_at": 1.0})

    async def add(*a, **kw):
        raise AssertionError("must not add")

    monkeypatch.setattr(hub.youtube, "add", add)
    assert asyncio.run(hub.youtube.seed_starter()) == []
