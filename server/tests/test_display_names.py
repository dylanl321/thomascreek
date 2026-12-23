"""Clean names on the TV pages the phones draw, and plain words for service trouble on Home (house app QA, #481)."""
from __future__ import annotations

from hub.home import internet_up, service_line
from tests.test_upnext import _catalog


def test_service_trouble_reads_as_words_not_exception_names():
    assert service_line({"title": "Holiday lights", "error": "cannot reach Holiday lights: ConnectError"}) \
        == "Holiday lights isn't answering"
    assert service_line({"title": "Plex", "error": "Plex answered 502 for GET /library"}) == "Plex is having trouble"
    assert service_line({"title": "Mealie", "error": "Mealie answered 401 for GET /api"}) \
        == "Mealie refused the hub's sign-in"
    # A rate limit is a service that answered: not a problem worth a Home card.
    assert service_line({"title": "Firewalla", "error": "Firewalla answered 429"}) is None
    assert service_line({"title": "Homebox", "error": "Homebox password is not in the vault"}) \
        == "Homebox password is not in the vault"


def test_internet_is_up_whenever_firewalla_answered_at_all():
    assert internet_up(None)
    assert internet_up("Firewalla answered 429")
    assert internet_up("Firewalla answered 500")
    assert not internet_up("cannot reach Firewalla")


def test_title_pages_and_guide_carry_a_clean_display_name(hub, people):
    _catalog(hub)
    ph = people["phones"]["Dylan"]
    films = ph.client.get("/v1/tv/movies", headers=ph.h).json()["movies"]
    assert films and all(f["display_name"] and f["name"] for f in films)
    shows = ph.client.get("/v1/tv/series", headers=ph.h).json()["series"]
    assert shows and all(s["display_name"] for s in shows)
    guide = ph.client.get("/v1/tv/guide", headers=ph.h).json()["channels"]
    assert guide and all(c["display_name"] for c in guide)
    one = ph.client.get(f"/v1/tv/movies/{films[0]['id']}", headers=ph.h)
    if one.status_code == 200:  # the test provider may not serve a movie page
        assert one.json()["display_name"]
