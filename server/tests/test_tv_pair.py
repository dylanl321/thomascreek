"""A new TV asks to join from the sofa. A parent allows it once."""

from __future__ import annotations

import time

from hub.crypto import normalize_public_key
from hub.routes.home import shape_event

from tests.test_tv_api import Key

INSTALL = "tv_office_0123456789"


def _body(key: Key, room: str = "Living Room") -> dict:
    return {"install_id": INSTALL, "name": "Living room TV", "model": "onn 4K", "app_version": "1.5.0",
            "suggested_room": room, "public_key": key.pub}


def test_a_new_tv_waits_for_one_tap_and_then_gets_its_token(hub, home_client, away_client, people):
    dylan = people["phones"]["Dylan"]
    subject = hub.subject_for(hub.db.device(dylan.device_id), True)
    phones = hub.bus.subscribe(lambda ev: shape_event(hub, subject, ev), subject.person_id)
    key = Key()
    first = home_client.post("/v1/tv/pair", json=_body(key))
    assert first.status_code == 200, first.text
    pending = first.json()
    assert pending["status"] == "pending" and pending["pair_id"].startswith("pair_")
    assert pending["poll_after_s"] == 2
    assert phones.queue.get_nowait()["type"] == "tv_pair"
    again = home_client.post("/v1/tv/pair", json=_body(key))
    assert again.json()["pair_id"] == pending["pair_id"]
    while not phones.queue.empty():
        assert phones.queue.get_nowait()["type"] != "tv_pair"

    listed = dylan.client.get("/v1/tv/pair", headers=dylan.h).json()["pending"]
    assert listed[0]["suggested_room"] == "living_room" and listed[0]["suggested_room_name"] == "Living Room"
    assert people["phones"]["Avery"].client.get("/v1/tv/pair", headers=people["phones"]["Avery"].h).status_code == 403
    assert away_client.post("/v1/tv/pair", json=_body(key)).status_code == 403

    waiting = home_client.get(f"/v1/tv/pair/{pending['pair_id']}").json()
    assert waiting["status"] == "pending"
    approved = dylan.client.post(f"/v1/tv/pair/{pending['pair_id']}/approve", headers=dylan.h, json={})
    assert approved.json() == {"ok": True, "status": "approved"}
    ready = home_client.get(f"/v1/tv/pair/{pending['pair_id']}").json()
    assert ready["status"] == "approved" and ready["token_type"] == "bearer"
    assert ready["room"] == "living_room" and ready["config"]["room"] == "living_room"
    assert ready["config"]["playlists"] == [] or "password" in str(ready["config"]["playlists"])
    assert ready["tv"]["id"] == INSTALL

    # The same TV, proving it still holds its key, is back in at once
    ts = int(time.time())
    proven = home_client.post("/v1/tv/pair", json={**_body(key), "ts": ts,
                                                    "signature": key.sign(f"tvpair:{INSTALL}:{ts}".encode())}).json()
    assert proven["status"] == "approved" and "pair_id" not in proven

    # A wiped TV (new key) waits for one tap and keeps its room and name; until then the stored key stays
    wiped = Key()
    back = home_client.post("/v1/tv/pair", json=_body(wiped)).json()
    assert back["status"] == "pending" and "access_token" not in back
    assert hub.tv_app.tvs()[INSTALL]["public_key"] == normalize_public_key(key.pub)
    assert hub.tv_app.tvs()[INSTALL]["status"] == "approved"
    tapped = dylan.client.post(f"/v1/tv/pair/{back['pair_id']}/approve", headers=dylan.h, json={})
    assert tapped.json()["status"] == "approved"
    again = home_client.get(f"/v1/tv/pair/{back['pair_id']}").json()
    assert again["status"] == "approved" and again["room"] == "living_room"
    assert hub.tv_app.tvs()[INSTALL]["public_key"] == normalize_public_key(wiped.pub)
    assert hub.tv_app.tvs()[INSTALL]["name"] == "Living room TV"


def test_an_approved_tv_id_alone_gets_no_token(hub, home_client, people):
    """Someone on the network who knows an approved TV's install id cannot take its token."""
    dylan = people["phones"]["Dylan"]
    install = "tv_den_0123456789abcd"
    key = Key()
    first = home_client.post("/v1/tv/pair", json={**_body(key), "install_id": install}).json()
    dylan.client.post(f"/v1/tv/pair/{first['pair_id']}/approve", headers=dylan.h, json={"profile": "kids"})
    other = Key()
    for body in (
        {**_body(other), "install_id": install},
        {**_body(key), "install_id": install},
        {**_body(other), "install_id": install, "ts": int(time.time()),
         "signature": other.sign(f"tvpair:{install}:{int(time.time())}".encode())},
        {**_body(key), "install_id": install, "ts": int(time.time()) - 3600,
         "signature": key.sign(f"tvpair:{install}:{int(time.time()) - 3600}".encode())},
    ):
        answer = home_client.post("/v1/tv/pair", json=body).json()
        assert answer["status"] == "pending" and "access_token" not in answer
    assert hub.tv_app.tvs()[install]["status"] == "approved"
    assert hub.tv_app.tvs()[install]["public_key"] == normalize_public_key(key.pub)
    # The parent's tap on the held request keeps the TV's kids profile
    pair_id = home_client.post("/v1/tv/pair", json={**_body(other), "install_id": install}).json()["pair_id"]
    dylan.client.post(f"/v1/tv/pair/{pair_id}/approve", headers=dylan.h, json={})
    assert hub.tv_app.tvs()[install]["profile"] == "kids"


def test_deny_and_expiry_are_quiet(hub, home_client, people):
    dylan = people["phones"]["Dylan"]
    key = Key()
    pair_id = home_client.post("/v1/tv/pair", json={**_body(key), "install_id": "tv_bed_0123456789ab"}).json()["pair_id"]
    denied = dylan.client.post(f"/v1/tv/pair/{pair_id}/deny", headers=dylan.h)
    assert denied.json() == {"ok": True, "status": "denied"}
    assert home_client.get(f"/v1/tv/pair/{pair_id}").json() == {"status": "denied"}
    assert dylan.client.post(f"/v1/tv/pair/{pair_id}/approve", headers=dylan.h, json={}).json()["status"] == "expired"

    other = home_client.post("/v1/tv/pair", json={**_body(Key()), "install_id": "tv_loft_0123456789ab"}).json()
    rows = hub.db.kv_get("tv.pair")
    for row in rows:
        if row["pair_id"] == other["pair_id"]:
            row["expires_at"] = time.time() - 5
    hub.db.kv_set("tv.pair", rows)
    assert home_client.get(f"/v1/tv/pair/{other['pair_id']}").json() == {"status": "expired"}
    assert dylan.client.post(f"/v1/tv/pair/{other['pair_id']}/deny", headers=dylan.h).json() == {"ok": False, "status": "expired"}


def test_pairing_is_rate_limited(home_client):
    key = Key()
    last = None
    for i in range(9):
        last = home_client.post("/v1/tv/pair", json={**_body(key), "install_id": f"tv_rate_{i:02d}_0123456789"})
    assert last is not None and last.status_code == 429
    assert last.json()["message"] == "Wait a moment and try again."


def test_a_tv_on_a_box_set_up_on_the_hub_is_approved_without_a_tap(hub, home_client):
    hub.tv_app.db.kv_set("tvapp.boxes", {"192.168.1.50": {"name": "Shield", "profile": "kids", "setup": True}})
    key = Key()
    r = home_client.post("/v1/tv/pair", json=_body(key))
    body = r.json()
    assert r.status_code == 200 and body["status"] == "approved" and body["access_token"]
    tv = hub.tv_app.tvs()[INSTALL]
    assert tv["status"] == "approved" and tv["profile"] == "kids" and tv["name"] == "Shield"


def test_a_box_added_only_for_updates_still_needs_the_tap(hub, home_client):
    hub.tv_app.db.kv_set("tvapp.boxes", {"192.168.1.50": {"name": "Shield", "profile": "adult"}})
    assert home_client.post("/v1/tv/pair", json=_body(Key())).json()["status"] == "pending"


def test_a_revoked_tv_on_a_set_up_box_is_not_approved_again(hub, home_client):
    key = Key()
    home_client.post("/v1/tv/pair", json=_body(key))
    hub.tv_app.set_tv(INSTALL, status="revoked")
    hub.tv_app.db.kv_set("tvapp.boxes", {"192.168.1.50": {"name": "Shield", "setup": True}})
    assert home_client.post("/v1/tv/pair", json=_body(key)).json()["status"] == "pending"


def test_held_rejoin_says_why_in_the_log():
    """An approved TV that asks again says which check failed, so a TV that asks on every launch is traced from the
    log (Dec 22 2026: the basement Apple TV, an unsigned old build or a wrong clock could not be told apart)."""
    from hub.tvpair import _why_not_proven

    key = Key()
    install = "tv_basement_0123456789"
    tv = {"public_key": normalize_public_key(key.pub)}
    now = 1_800_000_000
    assert _why_not_proven(tv, install, {}, now) == "not signed: an app build that does not sign its rejoin"
    late = now - 900
    assert _why_not_proven(tv, install, {"ts": late, "signature": key.sign(f"tvpair:{install}:{late}".encode())},
                           now) == "TV clock off by -900 s"
    other = Key()
    assert _why_not_proven(tv, install, {"ts": now, "signature": other.sign(f"tvpair:{install}:{now}".encode())},
                           now) == "signed with a different key"
    assert _why_not_proven(tv, install, {"ts": now, "signature": key.sign(f"tvpair:{install}:{now}".encode())},
                           now) is None
