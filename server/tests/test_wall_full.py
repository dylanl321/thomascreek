"""The page of what is on takes the whole tablet (wallon.beside)."""

from __future__ import annotations

from .test_wall_lights import room  # noqa: F401
from .test_wall_media import EID, FILM, _box, _plays, tablet  # noqa: F401


def _shape(layout):
    return [(t["tile"], t["x"], t["y"], t["w"], t["h"]) for t in layout]


def test_no_part_of_the_page_of_what_is_on_is_kept_empty(hub, room, monkeypatch):  # noqa: F811
    """Dylan, Dec 26 2026: "Why does the right side always have empty space"."""
    def seen():
        got = room.client.get("/v1/wall/screen", headers=room.h).json()["screen"]
        assert got["id"] == "basement_movie"
        return got

    def tile():
        tiles = room.client.get("/v1/wall/data", headers=room.h).json()["tiles"]
        return next(t for t in tiles.values() if t.get("style") == "now")

    hub.wall.assign(room.device_id, None)
    hub.home.states[EID]["attributes"]["friendly_name"] = "Basement Apple TV"
    hub.home.states[EID]["state"] = "playing"
    _plays(hub, title="Up", kind="movie", movie_id=FILM, position_s=60, duration_s=5760, paused=False)
    whole = [("media", 0, 0, 12, 8)]

    def app(version):
        hub.db.update("devices", "id", room.device_id, {"app_version": version})

    app("0.9.5")
    got = seen()
    assert _shape(got["layout"]) == _shape(got["idle"]["layout"]) == whole and got["layout"][0]["params"]["clock"]
    lights = tile()["lights"]
    assert lights["title"] == "Lights" and lights["buttons"][0]["action"] == "lights.scene"

    app("0.9.4")    # that one draws neither inside the page: a line under it, while there are lamps to set
    got = seen()
    assert _shape(got["layout"]) == [("media", 0, 0, 12, 7), ("media_lights", 0, 7, 12, 1)]
    assert _shape(got["idle"]["layout"]) == [("media", 0, 0, 9, 8), ("clock", 9, 3, 3, 2)]
    assert "lights" not in tile() and "clock" not in got["layout"][0]["params"]
    monkeypatch.setattr(hub.wall_lights, "lamps", lambda s, area: {})
    assert _shape(seen()["layout"]) == whole
    app("0.9.5")
    assert "lights" not in tile()
