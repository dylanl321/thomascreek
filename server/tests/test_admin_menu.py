"""The admin menu: every page has exactly one home, nothing shows twice, old links still open, and the shared kit
(routes/admin_ui.py) escapes what it is given and never breaks a page on odd data.

The case that started this (Dec 23 2026): merges had left Watching, Connections, AI and App updates in the menu
list twice, so the side menu showed them twice.
"""

from __future__ import annotations

import re

from fastapi.routing import APIRoute

from hub.routes import admin_ui, admin_web

from tests.test_tv_downloads import _sign_in

# Admin GET routes that are not pages of their own: JSON, fragments a page loads, pictures, sign-in steps.
NOT_PAGES = re.compile(r"\.(json|svg)$|/login/|/poll|/test$|/pipeline|/iptv/read|/scans/|/media/")


def _menu_links(text: str) -> list[str]:
    nav = text[text.index("<nav class=areas"):text.index("</nav>", text.index("<nav class=areas"))]
    return re.findall(r"<a href=(/admin[^\s>]*)", nav)


def test_no_page_shows_twice_in_the_menu(hub, people, home_client):
    _sign_in(home_client, people)
    paths = [p for p, _ in admin_web.AREAS]
    assert len(paths) == len(set(paths)), "a page is listed twice in MENU"
    labels = [label for _, label in admin_web.AREAS]
    assert len(labels) == len(set(labels))
    for path in ("/admin", "/admin/connections", "/admin/watching", "/admin/people"):
        links = _menu_links(home_client.get(path).text)
        assert len(links) == len(set(links)), (path, links)


def _all_routes(routes):
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:  # FastAPI keeps an included router whole
            yield from _all_routes(inner.routes)
        else:
            yield r


def test_every_admin_page_has_a_home_in_the_menu(hub, home_client):
    routes = [r.path for r in _all_routes(home_client.app.router.routes)
              if isinstance(r, APIRoute) and "GET" in r.methods and r.path.startswith("/admin")
              and r.path not in admin_web.ALIASES and not NOT_PAGES.search(r.path)]
    assert len(routes) > 15
    for path in routes:
        concrete = re.sub(r"\{[^}]+\}", "x", path)
        home = admin_web._here(concrete)
        assert home in {p for p, _ in admin_web.AREAS}, path
        assert home != "/admin" or concrete == "/admin", f"{path} lands on Overview: add it to MENU or add_subpage"


def test_a_sub_page_lights_its_parent_and_shows_under_it(hub, people, home_client):
    _sign_in(home_client, people)
    page = home_client.get("/admin/why").text
    assert "<a href=/admin/ai class=on" in page
    assert "<a href=/admin/why class=on aria-current=page" in page
    # Its parent page shows the child but is itself the current page.
    ai = home_client.get("/admin/ai").text
    assert "<a href=/admin/ai class=on aria-current=page" in ai and "href=/admin/why " in ai
    # Elsewhere the child is folded away.
    assert "href=/admin/why " not in home_client.get("/admin/people").text
    # A TV's own page lights TVs.
    assert admin_web._here("/admin/devices/abc123") == "/admin/devices"
    assert admin_web._here("/admin/network/devices") == "/admin/network"
    assert admin_web._here("/admin/nothing-here") == "/admin"


def test_old_links_open_the_page_that_has_them_now(hub, people, home_client):
    _sign_in(home_client, people)
    r = home_client.get("/admin/tvs?tab=home", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "/admin/devices?tab=home"
    for old, new in admin_web.ALIASES.items():
        assert home_client.get(old, follow_redirects=False).headers["location"] == new
    # The original addresses still answer as themselves.
    for path in ("/admin/watching", "/admin/connections", "/admin/devices", "/admin/ambiance", "/admin/downloads"):
        assert home_client.get(path).status_code == 200, path


def test_forms_from_a_sub_page_return_to_it(hub, people, home_client):
    csrf = _sign_in(home_client, people)
    back = home_client.post("/admin/services/check", data={"csrf": csrf}, follow_redirects=False,
                            headers={"referer": "https://hub.local:8443/admin/network/devices"})
    assert back.headers["location"].startswith("/admin/network/devices?m=")


def test_other_pages_add_sub_pages_and_badges_for_themselves(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(admin_web, "_ADDED_KIDS", {})
    monkeypatch.setattr(admin_web, "_BADGES", {})
    monkeypatch.setattr(admin_web, "CHILDREN", dict(admin_web.CHILDREN))
    monkeypatch.setattr(admin_web, "PAGE_PATHS", set(admin_web.PAGE_PATHS))
    admin_web.add_subpage("/admin/network", "/admin/network/kids", "Kids online")
    admin_web.add_subpage("/admin/nowhere", "/admin/nowhere/x", "Lost")  # no such parent: ignored
    admin_web.add_badge("/admin/playlists", lambda h: (3, "bad"))
    admin_web.add_badge("/admin/ai", lambda h: 1 / 0)  # a broken badge never breaks the page
    _sign_in(home_client, people)
    page = home_client.get("/admin/network/kids")  # not served in this test; the menu logic is what we check
    assert admin_web._here("/admin/network/kids") == "/admin/network"
    text = home_client.get("/admin/people").text
    assert re.search(r"href=/admin/playlists[^>]*>.*?<span class='n bad'>3</span>", text)
    assert "/admin/nowhere" not in text
    assert page.status_code in (200, 404)


def test_menu_badges_are_kept_for_a_moment(hub, monkeypatch):
    calls = []
    monkeypatch.setattr(admin_web, "_count_now", lambda h: calls.append(1) or {"/admin/people": (2, "warn")})
    monkeypatch.setattr(admin_web, "_COUNTS_TTL_S", 20.0)
    admin_web.forget_counts()
    assert admin_web._counts(hub) == admin_web._counts(hub) == {"/admin/people": (2, "warn")}
    assert len(calls) == 1
    admin_web.forget_counts()
    admin_web._counts(hub)
    assert len(calls) == 2


def test_menu_pages_say_where_you_are(hub, people, home_client):
    _sign_in(home_client, people)
    page = home_client.get("/admin/watching").text
    assert "<title>Sources · Thomas Creek Hub</title>" in page
    assert "id=navfind" in page and "<main id=main>" in page and "class=skip" in page
    assert "<div class=grp>Watching</div>" in page and "<div class=grp>House</div>" in page


# -- the shared kit ------------------------------------------------------------------


def test_the_kit_escapes_and_survives_odd_data():
    evil = "<script>x</script>"
    out = admin_ui.head(evil, evil, crumbs=[("/admin", evil)], flash=evil, level="bad")
    assert "<script>x" not in out and "Needs you" in out
    tiles = admin_ui.stats([admin_ui.Stat(evil, 1234567, evil, "warn", "/admin/x", [1, None, 3, 2], delta=-12),
                            admin_ui.Stat("Odd", None), admin_ui.Stat("Bool", True)])
    assert "<script>x" not in tiles and "1.2M" in tiles and "▼ 12%" in tiles and "class='stat warn'" in tiles
    assert admin_ui.spark([1]) == "" and admin_ui.spark([]) == ""
    assert admin_ui.spark([1, None, 2, 3]).count("<polyline") == 1  # the gap breaks the line; one lone point drops
    assert "Nothing to chart yet" in admin_ui.bars([("a", None)])
    assert "height:100.0%" in admin_ui.bars([("a", 2), ("b", 4)])
    assert "aria-valuenow=50" in admin_ui.meter(5, 10, label="Logins")
    assert "class='meter bad'" in admin_ui.meter(99, 100) and "–" in admin_ui.meter(1, 0)
    assert admin_ui.num(None) == "–" and admin_ui.num(float("nan")) == "–" and admin_ui.num(1234) == "1,234"
    assert admin_ui.size(5 * 1024**3) == "5.0 GB" and admin_ui.ms(1800) == "1.8 s" and admin_ui.ago(None) == "never"
    assert "<script>x" not in admin_ui.failed(evil, evil, detail=evil)
    assert "Nothing" in admin_ui.empty("Nothing")


def test_the_kit_table_sorts_filters_and_says_when_empty():
    cols = [admin_ui.Col("Name", "name", sort="name"), admin_ui.Col("Link", lambda r: f"<a href=/x>{r['name']}</a>"),
            admin_ui.Col("Size", "n", sort="n", num=True, wide=True)]
    rows = [{"name": "<b>A</b>", "n": 2, "g": "ok"}, {"name": "B", "n": 10, "g": "bad"}]
    out = admin_ui.table(cols, rows, id="t1", search=lambda r: r["name"], group=lambda r: r["g"],
                         row_level=lambda r: r["g"])
    assert "id='t1'" in out and "data-group='bad'" in out and "class=lv-bad" in out
    assert "&lt;b&gt;A&lt;/b&gt;" in out and "<a href=/x>" in out and "data-v='10'" in out
    assert "aria-sort=none" in out and "class='wide num'" in out
    assert "Nothing here" in admin_ui.table(cols, [], empty_text="Nothing here")
    bar = admin_ui.filters("t1", groups=[("", "All", 2), ("bad", "Broken", 1)])
    assert "data-for='t1'" in bar and "class='fchip on' data-group=''" in bar
    assert "aria-current=page" in admin_ui.tabs([("/a", "A"), ("/b", "B")], "/b", counts={"/a": 3})
    assert "data-src='/admin/x.html'" in admin_ui.loading("/admin/x.html")


def test_a_new_page_adds_its_own_menu_entry(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(admin_web, "_ADDED_PAGES", {})
    monkeypatch.setattr(admin_web, "AREAS", list(admin_web.AREAS))
    monkeypatch.setattr(admin_web, "PAGE_PATHS", set(admin_web.PAGE_PATHS))
    monkeypatch.setattr(admin_web, "ICONS", dict(admin_web.ICONS))
    admin_web.add_page("/admin/test-tablets", "Wall tablets", group="Watching", after="/admin/devices",
                       icon='<rect x="4" y="3" width="16" height="18" rx="2"/>', words="screens kiosk")
    admin_web.add_page("/admin/test-tablets", "Again", group="Watching")  # once only
    admin_web.add_page("/admin/x", "X", group="No such group")  # ignored
    _sign_in(home_client, people)
    links = _menu_links(home_client.get("/admin/people").text)
    assert links.index("/admin/test-tablets") == links.index("/admin/devices") + 1
    assert links.count("/admin/test-tablets") == 1 and "/admin/x" not in links
    assert admin_web._here("/admin/test-tablets") == "/admin/test-tablets"
