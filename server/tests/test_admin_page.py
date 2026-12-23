"""The hub web page's status parts (key checks, services, attention, warnings) and the People page."""

from __future__ import annotations

import asyncio
import logging
import re
import time

import httpx
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from hub import keycheck
from hub.recentlog import RECENT, install

from .conftest import Phone


def _sign_in(people, client) -> str:
    url = people["phones"]["Dylan"].secure_post("/v1/admin/web-link", {}).json()["url"]
    assert client.get(url, follow_redirects=False).status_code == 303
    page = client.get("/admin").text
    return re.search(r"name=csrf value=([0-9a-f]+)", page).group(1)


def _plex_on(hub):
    hub.config.plex.enabled, hub.config.plex.url = True, "http://plex.test"


def test_key_test_button_shows_works_or_refused_without_the_value(hub, people, home_client):
    _plex_on(hub)
    csrf = _sign_in(people, home_client)
    # Set it directly: saving through the form starts a background check that can still be running
    # (and unmocked) when the button is pressed, which makes the button return the cached result.
    hub.vault.set("plex.token", "plex-secret-123")
    with respx.mock() as mock:
        mock.get("http://plex.test/library/sections").mock(return_value=httpx.Response(401))
        r = home_client.post("/admin/keys/test", data={"csrf": csrf, "name": "plex.token"})
    assert "Plex refused it" in r.text
    page = home_client.get("/admin/watching").text
    assert "Not working" in page and "plex-secret-123" not in page
    assert "Needs you" in home_client.get("/admin").text
    assert hub.keychecks.results["plex"]["state"] == "bad"
    with respx.mock() as mock:
        mock.get("http://plex.test/library/sections").mock(return_value=httpx.Response(200, json={}))
        home_client.post("/admin/keys/test", data={"csrf": csrf, "name": "plex.token"})
    assert hub.keychecks.results["plex"]["state"] == "ok"
    assert ">Works<" in home_client.get("/admin/watching").text
    # The status JSON lists states, never values.
    detail = home_client.get("/admin/status.json?detail=1").json()
    assert {"id": "plex", "state": "ok"}.items() <= next(k for k in detail["keys"] if k["id"] == "plex").items()
    assert "plex-secret-123" not in str(detail)
    # Without the form token nothing runs.
    assert home_client.post("/admin/keys/test", data={"name": "plex.token"}).status_code == 403


def test_unreachable_service_is_not_called_a_bad_key(hub):
    _plex_on(hub)
    hub.vault.set("plex.token", "x" * 20)
    with respx.mock() as mock:
        mock.get("http://plex.test/library/sections").mock(side_effect=httpx.ConnectError("nope"))
        asyncio.run(hub.keychecks.run(secret="plex.token"))
    assert hub.keychecks.results["plex"]["state"] == "down"


def test_key_that_stops_working_tells_admins_once(hub, people):
    hub.vault.set("anthropic.api_key", "sk-ant-test-0000000000")
    with respx.mock() as mock:
        route = mock.get("https://api.anthropic.com/v1/models").mock(return_value=httpx.Response(200, json={"data": []}))
        asyncio.run(hub.keychecks.run(ids=["anthropic"]))
        assert route.calls[0].request.headers["x-api-key"] == "sk-ant-test-0000000000"
        route.mock(return_value=httpx.Response(401, json={"error": {"type": "authentication_error"}}))
        asyncio.run(hub.keychecks.run(ids=["anthropic"]))
        asyncio.run(hub.keychecks.run(ids=["anthropic"]))
    rows = hub.db.all("SELECT * FROM inbox WHERE group_key='keycheck:anthropic'")
    assert len(rows) == 1 and "stopped working" in rows[0]["title"] and "sk-ant" not in str(rows)


def test_github_token_expiry_and_xtream_account(hub):
    soon = time.gmtime(time.time() + 5 * 86400)
    hub.vault.set("github.tv_app_token", "github_pat_x")
    hub.vault.set("iptv.xtream_server", "http://iptv.test")
    hub.vault.set("iptv.xtream_username", "me")
    hub.vault.set("iptv.xtream_password", "pw-123456789")
    exp = str(int(time.time() + 200 * 86400))
    with respx.mock() as mock:
        mock.get("https://api.github.com/repos/dylanl321/thomascreek-tv").mock(return_value=httpx.Response(
            200, json={}, headers={"github-authentication-token-expiration": time.strftime("%Y-%m-%d %H:%M:%S UTC", soon)}))
        mock.get("http://iptv.test/player_api.php").mock(return_value=httpx.Response(200, json={
            "user_info": {"auth": 1, "status": "Active", "exp_date": exp, "max_connections": "2", "active_cons": "1"}}))
        asyncio.run(hub.keychecks.run())
    gh = hub.keychecks.results["github"]
    assert gh["state"] == "warn" and gh["detail"].startswith("expires")
    tv = hub.keychecks.results["iptv:thomas-creek:main"]
    assert tv["state"] == "ok" and "1 of 2 streams" in tv["detail"]
    with respx.mock() as mock:
        mock.get("http://iptv.test/player_api.php").mock(return_value=httpx.Response(200, json={"user_info": {"auth": 0}}))
        asyncio.run(hub.keychecks.run(secret="iptv.xtream_password"))
    assert hub.keychecks.results["iptv:thomas-creek:main"]["state"] == "bad"


def test_an_iptv_login_is_asked_twice_before_it_is_called_down(hub, monkeypatch):
    """One stray 404 from a provider that works left the login marked down for hours (Dec 1 2026)."""
    from hub import keycheck

    monkeypatch.setattr(keycheck, "XTREAM_RETRY_S", 0)
    hub.vault.set("iptv.xtream_server", "http://iptv.test")
    hub.vault.set("iptv.xtream_username", "me")
    hub.vault.set("iptv.xtream_password", "pw-123456789")
    good = httpx.Response(200, json={"user_info": {"auth": 1, "status": "Active", "max_connections": "1",
                                                   "active_cons": "0"}})
    with respx.mock() as mock:
        route = mock.get("http://iptv.test/player_api.php").mock(side_effect=[httpx.Response(404), good])
        asyncio.run(hub.keychecks.run(secret="iptv.xtream_password"))
    assert route.call_count == 2 and hub.keychecks.results["iptv:thomas-creek:main"]["state"] == "ok"
    with respx.mock() as mock:
        route = mock.get("http://iptv.test/player_api.php").mock(return_value=httpx.Response(404))
        asyncio.run(hub.keychecks.run(secret="iptv.xtream_password"))
    down = hub.keychecks.results["iptv:thomas-creek:main"]
    assert route.call_count == 2 and down["state"] == "down" and "404" in down["detail"]
    with respx.mock() as mock:
        route = mock.get("http://iptv.test/player_api.php").mock(return_value=httpx.Response(403))
        asyncio.run(hub.keychecks.run(secret="iptv.xtream_password"))
    assert route.call_count == 1 and hub.keychecks.results["iptv:thomas-creek:main"]["state"] == "bad"
    # A login the hub heard a good answer from since the last round is not called down for a 404: the provider
    # answers 404 while the same login is busy with another call (seen live Dec 3 2026). An old answer doesn't count.
    import time

    from hub.iptvplay import note_usage

    seen = {"max_connections": "1", "active_cons": "1", "status": "Active", "exp_date": ""}
    note_usage(hub, "thomas-creek", "main", seen)
    with respx.mock() as mock:
        mock.get("http://iptv.test/player_api.php").mock(return_value=httpx.Response(404))
        asyncio.run(hub.keychecks.run(secret="iptv.xtream_password"))
    heard = hub.keychecks.results["iptv:thomas-creek:main"]
    assert heard["state"] == "ok" and heard["detail"] == "1 of 1 streams in use"
    note_usage(hub, "thomas-creek", "main", seen, now=time.time() - keycheck.INTERVAL_S - 60)
    with respx.mock() as mock:
        mock.get("http://iptv.test/player_api.php").mock(return_value=httpx.Response(404))
        asyncio.run(hub.keychecks.run(secret="iptv.xtream_password"))
    assert hub.keychecks.results["iptv:thomas-creek:main"]["state"] == "down"


def test_apns_key_checked_against_apple(hub):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    hub.config.apns.team_id = "TEAM123456"
    hub.vault.set("apns.auth_key_p8", pem)
    hub.vault.set("apns.key_id", "ABCDE12345")
    with respx.mock() as mock:
        mock.post(url__regex=r"https://api\.push\.apple\.com/3/device/0+").mock(
            return_value=httpx.Response(400, json={"reason": "BadDeviceToken"}))
        asyncio.run(hub.keychecks.run(ids=["apns"]))
    assert hub.keychecks.results["apns"]["state"] == "ok"
    with respx.mock() as mock:
        mock.post(url__regex=r"https://api\.push\.apple\.com/3/device/0+").mock(
            return_value=httpx.Response(403, json={"reason": "InvalidProviderToken"}))
        asyncio.run(hub.keychecks.run(ids=["apns"]))
    assert hub.keychecks.results["apns"]["state"] == "bad" and "Key ID" in hub.keychecks.results["apns"]["detail"]


def test_saving_a_key_drops_the_old_cached_client(hub):
    hub.config.firewalla.enabled, hub.config.firewalla.msp_domain = True, "fw.test"
    hub.vault.set("firewalla.msp_token", "old")
    client = hub.firewalla._c()
    assert client.headers["Authorization"] == "Token old"
    hub.vault.set("firewalla.msp_token", "new")
    keycheck.forget_cached(hub, "firewalla.msp_token")
    assert hub.firewalla._c().headers["Authorization"] == "Token new"


def test_services_and_warnings_on_the_page(hub, people, home_client):
    _plex_on(hub)
    hub.vault.set("plex.token", "tok-abcdefgh-1234")
    csrf = _sign_in(people, home_client)
    with respx.mock() as mock:
        mock.get("http://plex.test/library/sections").mock(side_effect=httpx.ConnectError("x"))
        r = home_client.post("/admin/services/check", data={"csrf": csrf})
    assert "Down: Plex" in r.text
    assert hub.plex.down_since and hub.plex.last_checked and hub.plex.last_ms is not None
    install()
    logging.getLogger("hub.test").warning("leaked tok-abcdefgh-1234 in a message")
    page = home_client.get("/admin/security").text
    assert "Recent warnings" in page and "tok-abcdefgh-1234" not in page and "leaked ••• in a message" in page
    logging.getLogger().removeHandler(RECENT)


def test_people_page_approve_move_remove(hub, people, home_client):
    csrf = _sign_in(people, home_client)
    new = Phone(home_client, "Juni's iPad")
    new.enroll()
    page = home_client.get("/admin/people").text
    assert "Waiting for you" in page and "Juni&#x27;s iPad" in page
    assert "1 device waiting" in home_client.get("/admin").text
    theo = people["theo"]
    r = home_client.post("/admin/people/assign", data={"csrf": csrf, "device": new.device_id, "person": theo["id"]})
    assert "Approved" in r.text
    d = hub.db.device(new.device_id)
    assert d["status"] == "active" and d["person_id"] == theo["id"]
    # Move it to Avery.
    home_client.post("/admin/people/assign", data={"csrf": csrf, "device": new.device_id, "person": people["avery"]["id"]})
    assert hub.db.device(new.device_id)["person_id"] == people["avery"]["id"]
    # Remove it.
    r = home_client.post("/admin/people/remove-device", data={"csrf": csrf, "device": new.device_id})
    assert "Removed" in r.text and hub.db.device(new.device_id)["status"] == "revoked"
    assert "Removed devices (1)" in r.text
    # The device this page signed in with stays.
    mine = people["phones"]["Dylan"].device_id
    r = home_client.post("/admin/people/remove-device", data={"csrf": csrf, "device": mine})
    assert "stays" in r.text and hub.db.device(mine)["status"] == "active"
    # No form token, no change.
    assert home_client.post("/admin/people/remove-device", data={"device": mine}).status_code == 403


def test_people_page_roles_and_adding(hub, people, home_client):
    csrf = _sign_in(people, home_client)
    r = home_client.post("/admin/people/add", data={"csrf": csrf, "name": "  Lauren  ", "role": "adult"})
    assert "Added Lauren" in r.text
    assert any(p["name"] == "Lauren" and p["role"] == "adult" for p in hub.db.people())
    assert "already someone" in home_client.post("/admin/people/add", data={"csrf": csrf, "name": "lauren", "role": "adult"}).text
    assert "needed" in home_client.post("/admin/people/add", data={"csrf": csrf, "name": "X", "role": "pending"}).text
    r = home_client.post("/admin/people/role", data={"csrf": csrf, "person": people["avery"]["id"], "role": "guest"})
    assert hub.db.person(people["avery"]["id"])["role"] == "guest"
    r = home_client.post("/admin/people/role", data={"csrf": csrf, "person": people["dylan"]["id"], "role": "adult"})
    assert "own role" in r.text and hub.db.person(people["dylan"]["id"])["role"] == "admin"


def test_people_page_needs_sign_in_and_home(people, home_client, away_client):
    assert away_client.get("/admin/people").status_code == 403
    assert "Sign in with the app" in home_client.get("/admin/people").text


def test_web_page_opens_over_the_home_vpn_but_never_from_the_internet(hub, people, app):
    """Dylan on the Firewalla WireGuard VPN can open /admin; the public hostname stays closed."""
    import ipaddress

    from starlette.testclient import TestClient

    vpn_ip = "10.77.0.5"  # inside vpn.subnet (the test default)
    assert not hub.is_home(vpn_ip) and hub.can_open_web(vpn_ip)
    with TestClient(app, client=(vpn_ip, 50000), base_url="https://hub.test") as vpn:
        assert vpn.get("/admin").status_code == 200
        url = people["phones"]["Dylan"].secure_post("/v1/admin/web-link", {}).json()["url"]
        assert vpn.get(url, follow_redirects=False).status_code == 303
        assert "name=csrf" in vpn.get("/admin").text
        # Still "away" for everything else: enrolling a new phone needs home Wi-Fi.
        r = vpn.post("/v1/enroll", json={"public_key": "x", "device_name": "x", "model": "x"})
        assert r.status_code == 403 and r.json()["error"] == "not_home"

    # Through the reverse proxy only the address the proxy saw counts.
    hub._proxies = [ipaddress.ip_network("172.20.0.0/16")]
    with TestClient(app, client=("172.20.0.5", 40000), base_url="https://hub.test") as proxied:
        assert proxied.get("/admin", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 403
        forged = {"X-Forwarded-For": f"{vpn_ip}, 203.0.113.9"}
        assert proxied.get("/admin", headers=forged).status_code == 403
        assert proxied.get("/admin", headers={"X-Forwarded-For": vpn_ip}).status_code == 200
    # A stranger can't claim a VPN address without a trusted proxy in front.
    with TestClient(app, client=("203.0.113.9", 40000), base_url="https://hub.test") as stranger:
        assert stranger.get("/admin", headers={"X-Forwarded-For": vpn_ip}).status_code == 403

    # Turned off, the VPN is away for the web page too.
    hub.config.hub.web_over_vpn = False
    assert not hub.can_open_web(vpn_ip)


def test_web_networks_add_ranges_but_never_public_ones(hub):
    import ipaddress

    assert not hub.can_open_web("10.189.25.4")
    hub._web_nets = [ipaddress.ip_network("10.189.25.0/24"), ipaddress.ip_network("0.0.0.0/0")]
    assert hub.can_open_web("10.189.25.4")
    assert not hub.can_open_web("8.8.8.8")  # even a catch-all range never lets the internet in
    assert not hub.can_open_web("127.0.0.1")
    assert not hub.can_open_web(None)


def test_pool_vpn_client_address_opens_the_web_page(hub, tmp_path):
    from hub.dropbox import import_dropped

    from .test_services import _client_conf

    hub.config.vpn.provider = "pool"
    drop = tmp_path / "import"
    drop.mkdir()
    (drop / "vpn.pool.1.conf").write_text(_client_conf(1))  # Address = 10.11.12.2/32
    assert import_dropped(hub.vault, drop) == ["vpn.pool.1"]
    assert not hub.is_home("10.11.12.2") and hub.can_open_web("10.11.12.2")


def test_test_button_waits_for_a_check_already_running_and_tests_again(hub):
    """The check started right after a save must not swallow the Test button (it used to answer from the old result)."""
    _plex_on(hub)
    hub.vault.set("plex.token", "x" * 20)

    async def go():
        with respx.mock() as mock:
            async def slow(request):
                await asyncio.sleep(0.3)
                return httpx.Response(401)

            route = mock.get("http://plex.test/library/sections").mock(side_effect=slow)
            first = asyncio.create_task(hub.keychecks.run(secret="plex.token"))
            await asyncio.sleep(0.05)
            route.mock(return_value=httpx.Response(200, json={}))
            second = await hub.keychecks.run(secret="plex.token")
            await first
            return route.call_count, second

    calls, second = asyncio.run(go())
    assert calls == 2 and second[0][1]["state"] == "ok"
    assert hub.keychecks.results["plex"]["state"] == "ok"


def test_save_all_saves_every_changed_key_at_once_and_tests_each_once(hub, people, home_client, monkeypatch):
    _plex_on(hub)
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/connections").text
    # Text key rows have no Save button of their own; they belong to the one Save all form.
    assert "form=saveall name='v:plex.token'" in page and "id=saveall" in page and "Save all" in page
    runs = []
    monkeypatch.setattr(hub.keychecks, "after_save_many", lambda names: runs.append(list(names)))
    r = home_client.post("/admin/secrets/bulk", data={
        "csrf": csrf, "v:plex.token": " plex-1 ", "v:sonarr.api_key": "sonarr-2", "v:radarr.api_key": "",
        "v:wireguard.server_private_key": "nope", "v:made.up": "x"}, follow_redirects=False)
    assert r.status_code == 303 and "Saved%202%20keys" in r.headers["location"]
    assert hub.vault.get("plex.token") == "plex-1" and hub.vault.get("sonarr.api_key") == "sonarr-2"
    assert not hub.vault.has("radarr.api_key") and not hub.vault.has("made.up")
    assert hub.vault.get("wireguard.server_private_key") != "nope"
    assert runs == [["plex.token", "sonarr.api_key"]]
    # Nothing typed: nothing saved. Without the form token: refused.
    assert "Nothing%20to%20save" in home_client.post("/admin/secrets/bulk", data={"csrf": csrf}, follow_redirects=False).headers["location"]
    assert home_client.post("/admin/secrets/bulk", data={"v:plex.token": "x"}).status_code == 403


def test_after_save_many_runs_a_shared_check_once(hub):
    hub.vault.set("vpn.pia.admin_username", "p1234567")
    hub.vault.set("vpn.pia.admin_password", "pw")
    seen = []

    async def go():
        orig = hub.keychecks.run

        async def spy(ids=None, secret=None):
            seen.append(ids)
            return []
        hub.keychecks.run = spy  # type: ignore[method-assign]
        hub.keychecks.after_save_many(["vpn.pia.admin_username", "vpn.pia.admin_password"])
        await asyncio.sleep(0)
        hub.keychecks.run = orig  # type: ignore[method-assign]
    asyncio.run(go())
    assert seen == [["pia"]]


def test_iptv_providers_and_logins_listed_added_and_removed(hub, people, home_client):
    csrf = _sign_in(people, home_client)
    v0 = hub.tv_app.config_version()
    r = home_client.post("/admin/iptv/login", data={"csrf": csrf, "provider": "Strong", "server": "http://strong.test:8080",
                                                    "login": "one", "username": "u1", "password": "pw-1"}, follow_redirects=False)
    assert "Saved%20the%20Strong%20login%20one" in r.headers["location"]
    # A second login with the same provider can leave the server empty.
    home_client.post("/admin/iptv/login", data={"csrf": csrf, "provider": "strong", "server": "", "login": "two",
                                                "username": "u2", "password": "pw-2"})
    home_client.post("/admin/iptv/login", data={"csrf": csrf, "provider": "Other", "server": "http://other.test",
                                                "login": "main", "username": "u3", "password": "pw-3"})
    assert hub.tv_app.config_version() > v0
    from hub.iptvplay import logins
    got = {(lg["provider"], lg["login"]): lg["server"] for lg in logins(hub)}
    assert got == {("Strong", "one"): "http://strong.test:8080", ("Strong", "two"): "http://strong.test:8080",
                   ("Other", "main"): "http://other.test"}
    page = home_client.get("/admin/playlists?tab=providers").text
    assert "2 logins" in page and "1 login " in page and "pw-1" not in page and "iptv.Strong.one.password" not in page
    # A new provider needs its server; bad names are refused.
    r = home_client.post("/admin/iptv/login", data={"csrf": csrf, "provider": "New", "login": "x", "username": "u",
                                                    "password": "p"}, follow_redirects=False)
    assert "server%20address" in r.headers["location"]
    r = home_client.post("/admin/iptv/login/remove", data={"csrf": csrf, "provider": "Strong", "login": "one"}, follow_redirects=False)
    assert "Removed" in r.headers["location"] and not hub.vault.has("iptv.Strong.one.password")
    assert ("Strong", "one") not in {(lg["provider"], lg["login"]) for lg in logins(hub)}


def test_one_provider_with_a_name_address_and_every_login(hub, people, home_client):
    from hub import iptvplay

    csrf = _sign_in(people, home_client)
    # The first provider becomes the main one (the guide, films and series load from it).
    r = home_client.post("/admin/iptv/provider/add", data={"csrf": csrf, "name": "Strong", "server": "http://strong.test:8080",
                                                           "username": "u1", "password": "pw-1"}, follow_redirects=False)
    assert "Added%20Strong" in r.headers["location"]
    assert hub.vault.get("iptv.xtream_username") == "u1" and hub.vault.get("iptv.xtream_server") == "http://strong.test:8080"
    for user in ("u2", "u3"):
        home_client.post("/admin/iptv/provider/login", data={"csrf": csrf, "provider": "thomas-creek", "username": user,
                                                             "password": f"pw-{user}"})
    got = {(lg["provider"], lg["username"]) for lg in iptvplay.logins(hub)}
    assert got == {("thomas-creek", "u1"), ("thomas-creek", "u2"), ("thomas-creek", "u3")}
    [p] = iptvplay.providers(hub)
    assert p["name"] == "Strong" and [lg["username"] for lg in p["logins"]] == ["u1", "u2", "u3"]
    # The same username again only changes its password.
    home_client.post("/admin/iptv/provider/login", data={"csrf": csrf, "provider": "thomas-creek", "username": "u2", "password": "new"})
    assert len(iptvplay.logins(hub)) == 3 and hub.vault.get("iptv.thomas-creek.2.password") == "new"
    page = home_client.get("/admin/playlists?tab=providers").text
    assert ">Strong<" in page and "3 logins" in page and "pw-1" not in page and "Xtream username" not in page
    # A new address moves every login with it.
    home_client.post("/admin/iptv/provider/save", data={"csrf": csrf, "provider": "thomas-creek", "name": "Strong TV",
                                                        "server": "http://new.test"})
    assert {lg["server"] for lg in iptvplay.logins(hub)} == {"http://new.test"}
    assert iptvplay.providers(hub)[0]["name"] == "Strong TV"
    # The TV keeps the original login first for its list.
    assert hub.tv_app._source()["playlists"][0]["username"] == "u1"
    # Removing the first login hands its place to the next one, so the catalog keeps loading.
    home_client.post("/admin/iptv/login/remove", data={"csrf": csrf, "provider": "thomas-creek", "login": "main"})
    assert hub.vault.get("iptv.xtream_username") == "u2" and hub.vault.get("iptv.xtream_password") == "new"
    assert sorted(lg["username"] for lg in iptvplay.logins(hub)) == ["u2", "u3"]
    # A second provider, and one typed under another name with the same address, which can be moved over.
    r = home_client.post("/admin/iptv/provider/add", data={"csrf": csrf, "name": "Strong TV", "server": "http://x.test",
                                                           "username": "a", "password": "b"}, follow_redirects=False)
    assert "already%20listed" in r.headers["location"]
    home_client.post("/admin/iptv/login", data={"csrf": csrf, "provider": "Dup", "server": "http://new.test", "login": "one",
                                                "username": "u9", "password": "pw-9"})
    assert next(p for p in iptvplay.providers(hub) if p["id"] == "Dup")["same_as_main"]
    assert "Move to Strong TV" in home_client.get("/admin/playlists?tab=providers").text
    home_client.post("/admin/iptv/provider/merge", data={"csrf": csrf, "provider": "Dup"})
    assert {(lg["provider"], lg["username"]) for lg in iptvplay.logins(hub)} == {
        ("thomas-creek", "u2"), ("thomas-creek", "u3"), ("thomas-creek", "u9")}
    home_client.post("/admin/iptv/provider/remove", data={"csrf": csrf, "provider": "thomas-creek"})
    assert iptvplay.logins(hub) == [] and not hub.vault.has("iptv.xtream_server")


def test_pia_refusal_says_what_to_fix():
    from hub.vpn_pia import normalize_username, refusal

    assert normalize_username(" P1234567 ") == "p1234567" and normalize_username("me@x.com") == "me@x.com"
    assert "not the email" in refusal(401, "me@x.com", "admin page")
    assert "look like p1234567" in refusal(401, "dylan", "1Password")
    assert "check the password" in refusal(401, "p1234567", "admin page") and "admin page" in refusal(401, "p1234567", "admin page")
    assert "limiting" in refusal(429, "p1234567", "admin page")


def test_metadata_sources_section_and_key_checks(hub, people, home_client):
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/connections").text
    assert "Artwork, ratings and subtitles" in page
    assert "Edit on Connections" in home_client.get("/admin/watching").text
    for name in ("tmdb.api_key", "fanart.api_key", "omdb.api_key", "opensubtitles.api_key", "subdl.api_key"):
        assert f"name='v:{name}'" in page
    home_client.post("/admin/secrets/bulk", data={"csrf": csrf, "v:tmdb.api_key": "a" * 32, "v:omdb.api_key": "om1",
                                                  "v:opensubtitles.api_key": "os1", "v:subdl.api_key": "sd1",
                                                  "v:fanart.api_key": "fa1"})
    with respx.mock() as mock:
        mock.get("https://api.themoviedb.org/3/configuration").mock(return_value=httpx.Response(200, json={}))
        mock.get("https://webservice.fanart.tv/v3/movies/603").mock(return_value=httpx.Response(401))
        mock.get("https://www.omdbapi.com/").mock(return_value=httpx.Response(
            401, json={"Response": "False", "Error": "Invalid API key!"}))
        mock.post("https://api.opensubtitles.com/api/v1/download").mock(return_value=httpx.Response(
            404, json={"message": "Invalid file_id"}))
        mock.get("https://api.subdl.com/api/v1/subtitles").mock(return_value=httpx.Response(
            200, json={"status": True, "subtitles": []}))
        asyncio.run(hub.keychecks.run(ids=["tmdb", "fanart", "omdb", "opensubtitles", "subdl"]))
    states = {k: hub.keychecks.results[k]["state"] for k in ("tmdb", "fanart", "omdb", "opensubtitles", "subdl")}
    assert states == {"tmdb": "ok", "fanart": "bad", "omdb": "bad", "opensubtitles": "ok", "subdl": "ok"}
    # The long TMDB Read Access Token works for TMDB but not for the TV app: say so.
    hub.vault.set("tmdb.api_key", "eyJhbGciOiJIUzI1NiJ9.x.y")
    with respx.mock() as mock:
        route = mock.get("https://api.themoviedb.org/3/configuration").mock(return_value=httpx.Response(200, json={}))
        asyncio.run(hub.keychecks.run(ids=["tmdb"]))
        assert route.calls[0].request.headers["authorization"].startswith("Bearer ")
    assert hub.keychecks.results["tmdb"]["state"] == "warn"


def test_catalog_is_one_ai_status_line_with_nothing_to_answer(hub, people, home_client):
    from hub.iptvcanon import keep_apart, merge, observe, search, unsure
    observe(hub.db, [
        {"provider": "p", "kind": "movie", "stream_id": "1", "name": "Star Wars", "year": 1977},
        {"provider": "p", "kind": "movie", "stream_id": "2", "name": "Star Wars", "year": 1978},
        {"provider": "p", "kind": "movie", "stream_id": "3", "name": "Gladiator", "year": 2000},
        {"provider": "p", "kind": "movie", "stream_id": "4", "name": "Gladiator", "year": 2001},
    ])
    stars, glad = sorted(unsure(hub.db)["unsure"], key=lambda row: row["title"], reverse=True)
    merge(hub.db, [glad["left"], glad["right"]])
    keep_apart(hub.db, stars["id"])
    _sign_in(people, home_client)
    page = home_client.get("/admin/watching").text
    assert "the AI merged 1 duplicate copies and kept 1 look-alikes separate" in page
    assert "Same title" not in page and "/admin/catalog/" not in page and "<h2>Catalog</h2>" not in page
    assert len(search(hub.db, "gladiator")["items"]) == 1

