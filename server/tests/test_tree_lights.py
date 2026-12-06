"""The Christmas tree's WLED controller: the menu, one segment per strand, vibes, colors, presets and who may."""

from __future__ import annotations

import copy
import json
from typing import Any

import httpx
import pytest

from hub.adapters.base import Unreachable
from hub.treelights import split_segments

EFFECTS = ["Solid", "Blink", "Breathe", "Wipe", "Wipe Random", "Random Colors", "Sweep", "Dynamic", "Colorloop",
           "Rainbow", "Scan", "Scan Dual", "Fade", "Theater", "Theater Rainbow", "Running", "Saw", "Twinkle",
           "Dissolve", "Dissolve Rnd", "Sparkle", "Sparkle Dark", "Sparkle+", "Strobe", "Strobe Rainbow",
           "Strobe Mega", "Blink Rainbow", "Android", "Chase", "Chase Random", "Chase Rainbow", "Chase Flash",
           "Chase Flash Rnd", "Rainbow Runner", "Colorful", "Traffic Light", "Sweep Random", "Chase 2", "Aurora",
           "Stream", "Scanner", "Lighthouse", "Fireworks", "Rain", "Tetrix", "Fire Flicker", "Gradient", "Loading",
           "Rolling Balls", "Fairy", "Two Dots", "Fairytwinkle", "Running Dual", "RSVD", "Chase 3", "Tri Wipe",
           "Tri Fade", "Lightning", "ICU", "Multi Comet", "Scanner Dual", "Stream 2", "Oscillate", "Pride 2015",
           "Juggle", "Palette", "Fire 2012", "Colorwaves", "Bpm", "Fill Noise", "Noise 1", "Noise 2", "Noise 3",
           "Noise 4", "Colortwinkles", "Lake", "Meteor", "Meteor Smooth", "Railway", "Ripple", "Twinklefox",
           "Twinklecat", "Halloween Eyes", "Solid Pattern", "Solid Pattern Tri", "Spots", "Spots Fade", "Glitter",
           "Candle", "Fireworks Starburst", "Fireworks 1D", "Bouncing Balls", "Sinelon", "Sinelon Dual",
           "Sinelon Rainbow", "Popcorn", "Drip", "Plasma", "Percent", "Ripple Rainbow", "Heartbeat", "Pacifica",
           "Candle Multi", "Solid Glitter", "Sunrise", "Phased", "Twinkleup", "Noise Pal", "Sine", "Phased Noise",
           "Flow"]
PALETTES = ["Default", "* Random Cycle", "* Color 1", "* Colors 1&2", "* Color Gradient", "* Colors Only", "Party",
            "Cloud", "Lava", "Ocean", "Forest", "Rainbow", "Rainbow Bands", "Sunset", "Rivendell", "Breeze",
            "Red & Blue", "Yellowout", "Analogous", "Splash", "Pastel", "Sunset 2", "Beach", "Vintage", "Departure",
            "Landscape", "Beech", "Sherbet", "Hult", "Hult 64", "Drywet", "Jul", "Grintage", "Rewhi", "Tertiary",
            "Fire", "Icefire", "Cyane", "Light Pink", "Autumn", "Magenta", "Magred", "Yelmag", "Yelblu",
            "Orange & Teal", "Tiamat", "April Night", "Orangery", "C9", "Sakura", "Aurora", "Atlantica", "C9 2",
            "C9 New", "Temperature", "Aurora 2", "Retro Clown", "Candy"]
# What the real tree answered (Dec 6 2026): one 500-LED segment over two buses, pebbles then C9s.
CFG = {"hw": {"led": {"total": 500, "ins": [{"start": 0, "len": 300, "type": 30},
                                           {"start": 300, "len": 200, "type": 30}]}}}


class FakeWled:
    def __init__(self):
        self.state: dict[str, Any] = {"on": True, "bri": 128, "seg": [
            {"id": 0, "start": 0, "stop": 500, "on": True, "bri": 255,
             "col": [[74, 194, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]],
             "fx": 80, "sx": 128, "ix": 128, "pal": 53, "rev": False}]}
        self.info: dict[str, Any] = {"live": False, "leds": {"count": 500}}
        self.presets: dict[str, Any] = {"0": {}}
        self.posts: list[dict[str, Any]] = []
        self.down = False

    def answer(self, method: str, path: str, body: Any = None) -> httpx.Response:
        if self.down:
            raise Unreachable("cannot reach Christmas tree: ConnectError")
        req = httpx.Request(method, "http://tree.test" + path)
        if method == "GET":
            data = {"/json/cfg": CFG, "/json/eff": EFFECTS, "/json/pal": PALETTES, "/presets.json": self.presets,
                    "/json/si": {"state": self.state, "info": self.info}, "/json/info": self.info}[path]
            return httpx.Response(200, json=copy.deepcopy(data), request=req)
        body = {k: v for k, v in body.items() if k != "v"}
        self.posts.append(copy.deepcopy(body))
        self.apply(body)
        return httpx.Response(200, json=copy.deepcopy(self.state), request=req)

    def apply(self, body: dict[str, Any]) -> None:
        for k in ("on", "bri"):
            if k in body:
                self.state[k] = body[k]
        if "psave" in body:
            self.presets[str(body["psave"])] = {"n": body["n"], **copy.deepcopy({k: v for k, v in self.state.items()})}
        if "pdel" in body:
            self.presets.pop(str(body["pdel"]), None)
        if "ps" in body:
            p = self.presets[str(body["ps"])]
            self.state.update({k: copy.deepcopy(v) for k, v in p.items() if k in ("on", "bri", "seg")})
        for change in body.get("seg", []):
            segs = {s["id"]: s for s in self.state["seg"]}
            if change.get("stop") == 0:
                segs.pop(change["id"], None)
            else:
                blank = {"id": change["id"], "on": True, "bri": 255, "fx": 0, "sx": 128, "ix": 128, "pal": 0,
                         "col": [[255, 160, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]], "rev": False}
                segs.setdefault(change["id"], blank).update(copy.deepcopy(change))
            self.state["seg"] = [segs[k] for k in sorted(segs)]


@pytest.fixture
def tree(hub):
    hub.config.hub.dry_run = False
    hub.config.tree_lights.enabled = True
    hub.config.tree_lights.url = "http://tree.test"
    fake = FakeWled()
    t = hub.tree_lights

    async def request(method, path, **kw):
        return fake.answer(method, path, kw.get("json"))

    t.request = request  # type: ignore[method-assign]
    return fake


def _seg(fake, i):
    return next(s for s in fake.state["seg"] if s["id"] == i)


def test_a_change_costs_one_read_and_one_write(people, tree, hub):
    ph = people["phones"]["Avery"]
    ph.client.get("/v1/tree", headers=ph.h)
    calls = []
    t = hub.tree_lights
    inner = t.request

    async def counting(method, path, **kw):
        calls.append((method, path))
        return await inner(method, path, **kw)

    t.request = counting
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "classic"})
    assert calls == [("GET", "/json/si"), ("POST", "/json/state")], calls


def test_the_body_lists_both_strands_and_the_menu(people, tree):
    ph = people["phones"]["Avery"]
    r = ph.client.get("/v1/tree", headers=ph.h)
    assert r.status_code == 200, r.text
    b = r.json()
    assert [(o["id"], o["leds"]) for o in b["outputs"]] == [("pebbles", 300), ("c9", 200)]
    assert b["on"] is True and b["brightness"] == 50
    assert b["outputs"][0]["effect"] == "twinkle" and b["outputs"][0]["palette"] == "classic_new"
    assert {"classic", "warm", "candy_cane", "snowfall", "rising"} <= {v["id"] for v in b["vibes"]}
    assert {q["id"] for q in b["quick"]} >= {"on", "off", "warm", "classic"}
    climbs = [e for e in b["effects"] if e["group"] == "Climb the tree"]
    assert climbs and all(e["climbs"] for e in climbs)
    assert b["can_save"] is True and b["presets"] == [] and b["live"] is False
    assert not tree.posts, "reading the tree never changes it"


def test_a_vibe_splits_the_tree_into_strands_and_snow_falls_from_the_top(people, tree):
    ph = people["phones"]["Avery"]
    r = ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "snowfall"})
    assert r.status_code == 200, r.text
    assert [(s["start"], s["stop"]) for s in tree.state["seg"]] == [(0, 300), (300, 500)]
    peb, c9 = _seg(tree, 0), _seg(tree, 1)
    assert EFFECTS[peb["fx"]] == "Meteor" and peb["rev"] is True
    assert EFFECTS[c9["fx"]] == "Solid" and c9["rev"] is False
    assert r.json()["vibe"] == "snowfall" and r.json()["summary"] == "Snowfall"
    # Candy cane climbs: same effect on both strands, bottom to top.
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "candy_cane"})
    assert all(EFFECTS[s["fx"]] == "Running" and s["rev"] is False for s in tree.state["seg"])
    assert len(tree.state["seg"]) == 2, "the split happens once"
    # Dylan's two classics: his Fairy preset and the slow C9 drift, at a quarter brightness.
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "classic_glow"})
    assert all(EFFECTS[s["fx"]] == "Pride 2015" and PALETTES[s["pal"]] == "C9 2" and s["sx"] == 7
               for s in tree.state["seg"]) and tree.state["bri"] == 64
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "classic_fairy"})
    assert all(EFFECTS[s["fx"]] == "Fairy" and s["sx"] == 28 and s["col"][0] == [255, 147, 41, 0]
               for s in tree.state["seg"])
    # After Snowfall, a new effect on both strands climbs on both.
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "snowfall"})
    ph.client.post("/v1/tree/effect", headers=ph.h, json={"effect": "fill_up"})
    assert all(EFFECTS[s["fx"]] == "Wipe" and s["rev"] is False for s in tree.state["seg"])
    ph.client.post("/v1/tree/effect", headers=ph.h, json={"down": True})
    assert all(s["rev"] is True for s in tree.state["seg"])


def test_one_strand_at_a_time(people, tree):
    ph = people["phones"]["Avery"]
    ph.client.post("/v1/tree/color", headers=ph.h, json={"color": "red", "output": "c9"})
    peb, c9 = _seg(tree, 0), _seg(tree, 1)
    assert c9["col"][0] == [255, 0, 0, 0] and EFFECTS[peb["fx"]] == "Twinklefox", "the pebbles keep their look"
    assert peb["col"][0] == [74, 194, 0, 0]
    r = ph.client.post("/v1/tree/effect", headers=ph.h, json={"effect": "rockets", "speed": 80, "output": "pebbles"})
    assert r.status_code == 200, r.text
    assert EFFECTS[_seg(tree, 0)["fx"]] == "Fireworks 1D" and _seg(tree, 0)["sx"] == 204
    ph.client.post("/v1/tree/power", headers=ph.h, json={"on": False, "output": "c9"})
    assert _seg(tree, 1)["on"] is False and tree.state["on"] is True
    ph.client.post("/v1/tree/brightness", headers=ph.h, json={"percent": 40, "output": "pebbles"})
    assert _seg(tree, 0)["bri"] == 102
    assert ph.client.post("/v1/tree/effect", headers=ph.h, json={"effect": "nope"}).status_code == 404
    assert ph.client.post("/v1/tree/power", headers=ph.h, json={"on": True, "output": "roof"}).status_code == 404


def test_quick_buttons_and_colors(people, tree):
    ph = people["phones"]["Avery"]
    b = ph.client.post("/v1/tree/quick", headers=ph.h, json={"id": "off"}).json()
    assert b["on"] is False and b["summary"] == "Off"
    ph.client.post("/v1/tree/quick", headers=ph.h, json={"id": "warm"})
    assert tree.state["on"] is True and all(s["col"][0] == [255, 147, 41, 0] for s in tree.state["seg"])
    ph.client.post("/v1/tree/quick", headers=ph.h, json={"id": "dim"})
    assert tree.state["bri"] == 64
    # A white from the picker uses the white LEDs; a color on a palette effect makes it steady.
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "classic"})
    ph.client.post("/v1/tree/color", headers=ph.h, json={"color": "#FFFFFF"})
    assert all(s["col"][0][3] == 255 and EFFECTS[s["fx"]] == "Solid" for s in tree.state["seg"])
    assert ph.client.post("/v1/tree/color", headers=ph.h, json={"color": "teal"}).status_code == 400


def test_presets_save_recall_and_delete(people, tree):
    ph = people["phones"]["Avery"]
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "fireside"})
    r = ph.client.post("/v1/tree/presets", headers=ph.h, json={"name": "  Cozy   night "})
    assert r.status_code == 200, r.text
    assert r.json()["presets"] == [{"id": 1, "name": "Cozy night"}]
    ph.client.post("/v1/tree/vibe", headers=ph.h, json={"id": "rainbow"})
    ph.client.post("/v1/tree/presets/1/apply", headers=ph.h)
    assert {"ps": 1} in tree.posts and EFFECTS[_seg(tree, 0)["fx"]] == "Candle Multi"
    # Saving the same name again replaces it rather than adding a second.
    ph.client.post("/v1/tree/presets", headers=ph.h, json={"name": "cozy night"})
    assert len([k for k in tree.presets if k != "0"]) == 1
    assert ph.client.delete("/v1/tree/presets/1", headers=ph.h).json()["presets"] == []
    assert ph.client.post("/v1/tree/presets/1/apply", headers=ph.h).status_code == 404


def test_kids_can_play_but_not_save(people, tree):
    kid = people["phones"]["Theo"]
    b = kid.client.get("/v1/tree", headers=kid.h).json()
    assert b["can_save"] is False
    assert kid.client.post("/v1/tree/vibe", headers=kid.h, json={"id": "rainbow"}).status_code == 200
    r = kid.client.post("/v1/tree/presets", headers=kid.h, json={"name": "Mine"})
    assert r.status_code == 403 and r.json()["ask_parent"] is True
    tree.presets["3"] = {"n": "Grown-ups'", "on": True}
    assert kid.client.delete("/v1/tree/presets/3", headers=kid.h).status_code == 403


def test_guests_and_unassigned_phones_dont_get_it(hub, people, tree):
    guest = hub.db.add_person("Visitor", "guest")
    ph = people["phones"]["Avery"]
    hub.db.update("devices", "id", ph.device_id, {"person_id": guest["id"]})
    assert ph.client.get("/v1/tree", headers=ph.h).status_code == 403
    assert hub.features.for_subject(hub.subject_for_person(guest))["tree"]["hidden"] is True
    assert hub.features.for_subject(hub.subject_for_person(people["theo"]))["tree"]["hidden"] is False


def test_off_hub_and_unplugged_tree_say_what_happens(hub, people, tree):
    ph = people["phones"]["Avery"]
    tree.down = True
    r = ph.client.post("/v1/tree/quick", headers=ph.h, json={"id": "on"})
    assert r.status_code == 503 and "plugged in" in r.json()["message"]
    hub.config.tree_lights.enabled = False
    assert ph.client.get("/v1/tree", headers=ph.h).json()["error"] == "not_set_up"


def test_practice_mode_and_the_activity_log(hub, people, tree):
    ph = people["phones"]["Avery"]
    hub.config.hub.dry_run = True
    b = ph.client.post("/v1/tree/quick", headers=ph.h, json={"id": "off"}).json()
    assert b["dry_run"] is True and tree.posts == []
    hub.config.hub.dry_run = False
    ph.client.post("/v1/tree/quick", headers=ph.h, json={"id": "off"})
    rows = hub.db.all("SELECT action, outcome FROM activity WHERE action='tree.control'")
    assert [r["outcome"] for r in rows] == ["dry_run", "ok"]


def test_a_streaming_light_show_is_named_not_fought(people, tree):
    tree.info["live"] = True
    b = people["phones"]["Avery"].client.get("/v1/tree", headers=people["phones"]["Avery"].h).json()
    assert b["live"] is True and "light show" in b["note"]


def test_split_keeps_the_look_and_drops_extra_segments():
    outs = [{"id": "a", "name": "A", "start": 0, "stop": 300}, {"id": "b", "name": "B", "start": 300, "stop": 500}]
    st = {"seg": [{"id": 0, "start": 0, "stop": 500, "fx": 80, "pal": 53, "col": [[1, 2, 3, 0]]},
                  {"id": 4, "start": 10, "stop": 20, "fx": 1}]}
    ch = split_segments(st, outs)
    assert ch[0] == {"id": 0, "start": 0, "stop": 300, "n": "A", "fx": 80, "pal": 53, "col": [[1, 2, 3, 0]]}
    assert ch[1]["start"] == 300 and ch[1]["fx"] == 80
    assert {"id": 4, "stop": 0} in ch
    done = {"seg": [{"id": 0, "start": 0, "stop": 300}, {"id": 1, "start": 300, "stop": 500}]}
    assert split_segments(done, outs) == []
    json.dumps(ch)


def test_a_setting_can_be_laid_over_the_config_file(tmp_path, monkeypatch):
    from hub.config import load_config

    f = tmp_path / "config.yaml"
    f.write_text("hub:\n  dry_run: false\ntree_lights:\n  name: Tree\n")
    monkeypatch.setenv("HUB_CONFIG_PATCH", '{"tree_lights": {"enabled": true, "url": "http://tree.test"}}')
    c = load_config(f)
    assert c.tree_lights.enabled and c.tree_lights.url == "http://tree.test" and c.tree_lights.name == "Tree"
    assert c.hub.dry_run is False
    monkeypatch.setenv("HUB_CONFIG_PATCH", "{not json")
    assert load_config(f).tree_lights.url is None
