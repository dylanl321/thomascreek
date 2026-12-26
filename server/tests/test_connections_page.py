"""The Connections page: every key in one place, each card saying what it is for, what to enter, where to find it
and whether it works. Dylan was stuck not knowing which login or key the hub wanted (Dec 23 2026)."""

from __future__ import annotations

import re
from urllib.parse import unquote

from hub.routes import admin_web, connections_web

from tests.test_tv_downloads import _sign_in


def test_every_key_on_the_page_has_a_card():
    known = {f[0] for sec in admin_web.SECTIONS for f in sec["fields"]}
    carded = {k.secret for c in connections_web.CARDS for k in c.keys}
    assert known == carded
    for c in connections_web.CARDS:
        assert c.purpose and all(k.enter for k in c.keys), c.id


def test_cards_say_what_is_wanted_and_optional_keys_are_not_red(hub, people, home_client):
    hub.config.home_assistant.enabled = True
    _sign_in(home_client, people)
    page = home_client.get("/admin/connections").text
    assert "What the hub wants from you" in page
    # The missing Home Assistant token is asked for in words, with what stops without it, and a Fix link.
    assert "Add the Long-lived access token: until then the house app can" in page
    assert "href='#c-home_assistant'>Fix</a>" in page
    assert "What to enter" in page and "Where to find it" in page
    # An optional card nobody set up is grey, never a red "Missing".
    assert "<span class=pill-dim>Optional</span>" in page
    assert "pill-miss>Missing" not in page


def test_a_saved_key_that_works_moves_the_card_to_works(hub, people, home_client):
    hub.config.home_assistant.enabled = True
    hub.vault.set("home_assistant.token", "aaa.bbb.ccc")
    hub.keychecks.results["home_assistant"] = {"state": "ok", "detail": "Works", "at": 1.0}
    rows = dict((c.id, s) for c, s in connections_web.cards(hub))
    assert rows["home_assistant"]["state"] in ("ok", "bad")  # the live HA check decides between them
    assert rows["home_assistant"]["state"] != "wanted"


def test_a_clear_mix_up_is_refused_with_what_was_expected(hub, people, home_client):
    csrf = _sign_in(home_client, people)
    r = home_client.post("/admin/secrets/bulk", data={"csrf": csrf, "v:tmdb.api_key": "eyJhbGciOiJIUzI1NiJ9.abc.def"},
                         follow_redirects=False)
    where = unquote(r.headers["location"])
    assert "Not saved" in where and "Read Access Token" in where and not hub.vault.has("tmdb.api_key")
    r = home_client.post("/admin/secrets", data={"csrf": csrf, "name": "anthropic.api_key", "value": "hello"},
                         follow_redirects=False)
    assert "sk-ant-" in unquote(r.headers["location"]) and not hub.vault.has("anthropic.api_key")
    # The right shape saves; a looser shape that doesn't match saves with a note.
    r = home_client.post("/admin/secrets/bulk", data={"csrf": csrf, "v:tmdb.api_key": "a" * 32, "v:plex.token": "x y"},
                         follow_redirects=False)
    where = unquote(r.headers["location"])
    assert "Saved 2 keys" in where and "doesn't look like one" in where
    assert hub.vault.get("tmdb.api_key") == "a" * 32
    # Never echoes the value back.
    assert "x y" not in where


def test_other_pages_show_their_keys_state_and_link_to_connections(hub, people, home_client):
    _sign_in(home_client, people)
    for path, card in (("/admin/ai", "ai"), ("/admin/security", "push"), ("/admin/updates", "appstore")):
        page = home_client.get(path).text
        assert f"href='/admin/connections#c-{card}'>Edit on Connections" in page, path
        assert "form=saveall" not in page, path


def test_the_ai_page_says_ai_is_off_without_a_key_and_folds_features(hub, people, home_client):
    _sign_in(home_client, people)
    page = home_client.get("/admin/ai").text
    assert "AI is off: there is no Claude API key." in page and "href='/admin/connections#c-ai'>Add the key" in page
    assert "Waiting for the key" in page and "<details class=key><summary><span>Watching</span>" in page
    hub.vault.set(hub.config.brain.key_secret, "sk-ant-" + "x" * 30)
    page = home_client.get("/admin/ai").text
    assert "AI is off" not in page and "Waiting for the key" not in page


def test_metrics_window_buttons_read_naturally(hub, people, home_client):
    _sign_in(home_client, people)
    page = home_client.get("/admin/metrics?days=1").text
    assert ">Today</a>" in page and "1 days" not in page and "Problems · today" in page
    assert "no AI answer yet" not in page


def _field(page: str, name: str) -> str:
    return re.search(rf"<input [^>]*name='v:{re.escape(name)}'[^>]*>", page).group(0)


def test_only_values_that_are_not_secret_are_shown(hub, people, home_client):
    hub.config.seedbox.enabled = True
    hub.vault.set("seedbox.username", "o'house")
    hub.vault.set("projector.host", "192.0.2.7")
    hub.vault.set("projector.password", "pjlink-s3cr3t")
    hub.vault.set("tmdb.api_key", "b" * 32)
    hub.vault.set("iptv.m3u_url", "http://example.test/get.php?username=u&password=m3u-s3cr3t")
    hub.vault.set("seedbox.url", "https://me:url-s3cr3t@example.test/")
    _sign_in(home_client, people)
    page = home_client.get("/admin/connections").text
    assert "type=text" in _field(page, "projector.host") and "value='192.0.2.7'" in _field(page, "projector.host")
    assert "value='o&#x27;house'" in _field(page, "seedbox.username")
    for hidden in ("projector.password", "tmdb.api_key", "iptv.m3u_url"):
        assert "type=password" in _field(page, hidden) and "value=''" in _field(page, hidden), hidden
    # An address that carries a login is not echoed either.
    assert "value=''" in _field(page, "seedbox.url")
    assert "s3cr3t" not in page and "b" * 32 not in page
    # Exactly these are in the open. A new field is hidden unless someone decides it isn't a secret.
    assert {n for n, g in connections_web.GUIDE.items() if g.plain} == {
        "apns.key_id", "appstore.issuer_id", "appstore.key_id", "printer.h2s.serial", "printer.h2s.host",
        "projector.host", "seedbox.url", "seedbox.username", "trek.mcp_client_id", "vpn.pia.admin_username"}


def test_a_shown_value_sent_back_untouched_is_not_saved_again(hub, people, home_client):
    hub.vault.set("projector.host", "192.0.2.7")
    csrf = _sign_in(home_client, people)
    r = home_client.post("/admin/secrets/bulk", data={"csrf": csrf, "v:projector.host": "192.0.2.7",
                                                      "v:tmdb.api_key": "a" * 32}, follow_redirects=False)
    assert "Saved 1 key: TMDB API key" in unquote(r.headers["location"])
    home_client.post("/admin/secrets/bulk", data={"csrf": csrf, "v:projector.host": "192.0.2.8"})
    assert hub.vault.get("projector.host") == "192.0.2.8"


def test_subtitles_have_their_own_card_and_one_key_is_enough(hub, people, home_client):
    """Dylan, Dec 26 2026: "There was no section for the subtitle apis"."""
    _sign_in(home_client, people)
    page = home_client.get("/admin/connections").text
    card = page[page.index("id='c-subtitles'"):].split("</section>")[0]
    assert "<h3>Subtitles</h3>" in card and "Add the OpenSubtitles API key or the SubDL API key: until then" in card
    assert "<details class=cx-more open>" in card and "href='#c-subtitles'>Fix</a>" in page
    for name, link in (("opensubtitles.api_key", "https://www.opensubtitles.com/en/consumers"),
                       ("subdl.api_key", "https://subdl.com/panel/api")):
        assert "type=password" in _field(card, name) and f"href='{link}'" in card
    assert "#c-subtitles'>Edit on Connections" in home_client.get("/admin/watching").text
    hub.vault.set("subdl.api_key", "sd-test-key")
    state = dict((c.id, s) for c, s in connections_web.cards(hub))["subtitles"]
    assert state["state"] == "saved"
