"""Camera events in plain words: the alert line, the overnight note and search (hub/camerasense.py).

Built from Frigate's event data only; models are called through the brain router (text, no pictures), and a
person only hears about the cameras they may see.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

import pytest

from hub.brain.models import Completion, Router
from hub.camerasense import frigate_description, sentence

from tests import test_alerts
from tests.test_alerts import ev, who

sent = test_alerts.sent  # the push-capturing fixture

CAMS = {"140_frontdoor": {"enabled": True, "name": "Front Door"},
        "140_driveway": {"enabled": True, "name": "Driveway"},
        "140_backyard": {"enabled": True, "name": "Backyard"}}


def _fake_frigate(hub, rows):
    """Frigate's /api/events over a list, honouring the filters the hub sends."""
    calls = []

    async def events(camera=None, limit=25, before=None, label=None, *, after=None, sub_label=None):
        calls.append({"camera": camera, "label": label, "after": after, "before": before, "sub_label": sub_label})
        out = [e for e in rows
               if (not camera or e["camera"] in camera.split(","))
               and (not label or e["label"] in label.split(","))
               and (not sub_label or (e.get("sub_label") or "") in sub_label.split(","))
               and (after is None or e["start_time"] >= after)
               and (before is None or e["start_time"] < before)]
        return sorted(out, key=lambda e: e["start_time"], reverse=True)[:limit]

    hub.frigate.events = events
    hub.frigate._info = dict(CAMS)
    return calls


def _e(cam, label, ts, sub=None, zones=None, eid=None, **kw):
    return {"id": eid or f"{ts}-{cam}-{label}", "camera": cam, "label": label, "sub_label": sub, "start_time": ts,
            "end_time": ts + 20, "zones": zones or [], "has_snapshot": True, "false_positive": False, **kw}


class FakeProvider:
    def __init__(self, text):
        self.text, self.calls = text, []

    async def complete(self, *, model, system, prompt, schema, max_tokens, effort=None):
        self.calls.append({"system": system, "prompt": prompt})
        return Completion(text=self.text, model=model, tokens_in=100, tokens_out=20)


def _brain_on(hub, text):
    hub.vault.set(hub.config.brain.key_secret, "sk-test")
    p = FakeProvider(text)
    hub.brain.router = Router(hub, provider=p)
    return p


# -- the alert line -----------------------------------------------------------
def test_sentences_say_where_who_and_from_where():
    assert sentence(_e("140_frontdoor", "person", 0, zones=["front_porch"]), "Front Door") == \
        "Someone came up to the front porch by the front door"
    assert sentence(_e("140_frontdoor", "person", 0), "Front Door", "driveway") == \
        "Someone walked from the driveway to the front door"
    assert sentence(_e("140_frontdoor", "person", 0, sub="Avery"), "Front Door") == "Avery at the front door"
    assert sentence(_e("140_driveway", "car", 0), "Driveway") == "A car pulled into the driveway"
    assert sentence(_e("140_frontdoor", "package", 0), "Front Door") == "A package was left at the front door"
    assert sentence(_e("140_backyard", "deer", 0), "Backyard") == "A deer at the backyard"


def test_frigates_own_description_wins_and_is_one_line():
    told = "A courier in a brown uniform sets a box down. Then leaves."
    e = _e("140_frontdoor", "person", 0, data={"description": told})
    assert frigate_description(e) == "A courier in a brown uniform sets a box down."
    assert frigate_description(_e("140_frontdoor", "person", 0)) is None


async def test_alert_body_tells_the_story_from_the_driveway(hub, people, sent):
    hub.frigate._info = dict(CAMS)
    now = time.time()
    hub.alerts.set_prefs(people["dylan"]["id"], {"cameras": {"140_frontdoor": ["person"]}})
    await hub.alerts.on_frigate(ev("140_driveway", eid="d1"), now=now)
    sent.clear()
    assert await hub.alerts.on_frigate(ev(eid="f1"), now=now + 40) == 2
    assert sent[0]["title"] == "Person at the front door"
    assert sent[0]["body"] == "Someone walked from the driveway to the front door"


async def test_alert_body_stays_plain_when_there_is_nothing_to_add(hub, people, sent):
    hub.frigate._info = dict(CAMS)
    assert await hub.alerts.on_frigate(ev(eid="p1")) == 2
    assert sent[0]["body"] == "Front Door camera"


async def test_alert_body_says_nobody_is_home(hub, people, sent):
    hub.frigate._info = dict(CAMS)
    hub.home.states["zone.home"] = {"entity_id": "zone.home", "state": "0", "attributes": {}}
    await hub.alerts.on_frigate(ev(eid="a1"))
    assert sent[0]["body"] == "At the front door while nobody's home"
    rows = hub.alerts.history(people["dylan"]["id"], kind="camera")
    assert rows[0]["body"] == "At the front door while nobody's home"


async def test_a_person_without_the_cameras_gets_no_camera_alert_or_history(hub, people, sent):
    hub.frigate._info = dict(CAMS)
    hub.db.update("people", "id", people["avery"]["id"], {"denies": [{"capability": "cameras"}]})
    assert await hub.alerts.on_frigate(ev(eid="x1")) == 1
    assert who(hub, sent) == ["Dylan"]
    assert hub.alerts.history(people["avery"]["id"], kind="camera") == []


async def test_a_deny_for_one_camera_keeps_only_that_camera_away(hub, people, sent):
    hub.frigate._info = dict(CAMS)
    hub.home.entity_area["camera.140_frontdoor"] = "porch"
    hub.db.update("people", "id", people["avery"]["id"], {"denies": [{"action": "camera.view", "areas": ["porch"]}]})
    assert await hub.alerts.on_frigate(ev(eid="y1")) == 1
    assert who(hub, sent) == ["Dylan"]
    sent.clear()
    hub.alerts.set_prefs(people["avery"]["id"], {"cameras": {"140_driveway": ["person"]}})
    assert await hub.alerts.on_frigate(ev("140_driveway", eid="y2")) == 1
    assert who(hub, sent) == ["Avery"]


# -- search in plain words ----------------------------------------------------
async def test_when_did_the_package_arrive(hub, people):
    now = time.time()
    _fake_frigate(hub, [_e("140_frontdoor", "person", now - 7200), _e("140_frontdoor", "package", now - 3600, eid="pk"),
                        _e("140_driveway", "car", now - 1800)])
    s = hub.subject_for_person(people["dylan"])
    out = await hub.camera_sense.search("when did the package arrive", s)
    assert out["by"] == "rules" and out["count"] == 1
    assert out["items"][0]["id"] == "pk" and out["items"][0]["line"] == "A package was left at the front door"
    assert out["answer"].startswith("A package was left at the front door at ")


async def test_search_counts_and_respects_camera_and_day_words(hub, people):
    now = hub.policy.now()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    y = (day0 - timedelta(days=1)).timestamp()
    rows = [_e("140_driveway", "car", y + 3600 * 9), _e("140_driveway", "truck", y + 3600 * 15),
            _e("140_frontdoor", "car", y + 3600 * 10), _e("140_driveway", "car", day0.timestamp() + 60)]
    calls = _fake_frigate(hub, rows)
    out = await hub.camera_sense.search("how many cars in the driveway yesterday",
                                        hub.subject_for_person(people["dylan"]))
    assert out["count"] == 2
    assert out["answer"].startswith("2 times yesterday: first at 9:00 AM")
    assert calls[-1]["camera"] == "140_driveway" and calls[-1]["before"] == day0.timestamp()


async def test_search_only_reads_the_cameras_a_person_may_see(hub, people):
    now = time.time()
    hub.home.entity_area["camera.140_backyard"] = "yard"
    calls = _fake_frigate(hub, [_e("140_backyard", "person", now - 60), _e("140_frontdoor", "person", now - 120)])
    hub.db.update("people", "id", people["avery"]["id"], {"denies": [{"action": "camera.view", "areas": ["yard"]}]})
    avery = hub.subject_for_person(hub.db.person(people["avery"]["id"]))
    out = await hub.camera_sense.search("anyone around today", avery)
    assert [i["camera"] for i in out["items"]] == ["140_frontdoor"]
    assert calls[-1]["camera"] == "140_driveway,140_frontdoor"


def test_search_route_kids_refused_grown_ups_answered(hub, people, home_client):
    now = time.time()
    _fake_frigate(hub, [_e("140_frontdoor", "package", now - 600)])
    r = home_client.get("/v1/cameras/search?q=package", headers=people["phones"]["Theo"].h)
    assert r.status_code == 403
    r = home_client.get("/v1/cameras/search?q=when%20did%20the%20package%20arrive", headers=people["phones"]["Dylan"].h)
    assert r.status_code == 200 and r.json()["items"][0]["camera"] == "140_frontdoor"
    assert home_client.get("/v1/cameras/search?q=%20", headers=people["phones"]["Dylan"].h).status_code == 400


async def test_search_asks_the_model_only_when_the_words_dont_parse_and_logs_cost(hub, people):
    now = time.time()
    _fake_frigate(hub, [_e("140_backyard", "fox", now - 3600), _e("140_frontdoor", "person", now - 60)])
    p = _brain_on(hub, '{"labels": ["fox"], "cameras": ["140_backyard", "nope"], "names": [], '
                       '"after_hours_ago": 12, "before_hours_ago": 0, "oldest_first": false, "count": false}')
    out = await hub.camera_sense.search("anything sneaky out back", hub.subject_for_person(people["dylan"]))
    assert out["by"] == "ai" and out["filter"]["cameras"] == ["140_backyard"]
    assert [i["label"] for i in out["items"]] == ["fox"]
    assert "base64" not in p.calls[0]["prompt"] and "snapshot" not in p.calls[0]["prompt"]
    runs = hub.db.all("SELECT job, cost_usd FROM ai_runs WHERE job='camera_search'", [])
    assert len(runs) == 1 and runs[0]["cost_usd"] > 0
    # Words the rules understand never reach the model.
    await hub.camera_sense.search("when did the package arrive", hub.subject_for_person(people["dylan"]))
    assert len(p.calls) == 1


# -- the overnight note -------------------------------------------------------
def _night_rows(hub):
    start, end, _ = hub.camera_sense.night()
    return start, end, [
        _e("140_driveway", "car", start + 600), _e("140_driveway", "car", start + 700),       # one visit
        _e("140_frontdoor", "person", start + 3 * 3600, eid="late"),
        _e("140_backyard", "fox", start + 4 * 3600),
        _e("140_frontdoor", "package", end - 900, eid="box"),
        _e("140_frontdoor", "person", end + 3600),                                          # after the night
    ]


async def test_overnight_plain_summary_folds_visits(hub, people, monkeypatch):
    start, end, rows = _night_rows(hub)
    _fake_frigate(hub, rows)
    monkeypatch.setattr(time, "time", lambda: end + 60)
    out = await hub.camera_sense.overnight(hub.subject_for_person(people["dylan"]), use_ai=False)
    assert out["by"] == "rules" and out["ready"] is True
    assert out["counts"] == {"car": 1, "person": 1, "animal": 1, "package": 1}
    assert [v["times"] for v in out["visits"]][0] == 2
    assert out["summary"].startswith("Overnight: 1 person, 1 package, 1 car and 1 animal. "
                                     "Someone at the front door at ")


async def test_overnight_ai_words_are_costed_and_cached(hub, people, monkeypatch):
    start, end, rows = _night_rows(hub)
    _fake_frigate(hub, rows)
    monkeypatch.setattr(time, "time", lambda: end + 60)
    p = _brain_on(hub, '{"summary": "Someone came to the front door around 1 AM; a package arrived before 6."}')
    s = hub.subject_for_person(people["dylan"])
    out = await hub.camera_sense.overnight(s)
    assert out["by"] == "ai" and out["summary"].startswith("Someone came to the front door")
    await hub.camera_sense.overnight(s)
    assert len(p.calls) == 1
    assert hub.db.one("SELECT COUNT(*) AS n FROM ai_runs WHERE job='camera_overnight'", [])["n"] == 1


async def test_overnight_leaves_out_cameras_a_person_may_not_see(hub, people, monkeypatch):
    start, end, rows = _night_rows(hub)
    _fake_frigate(hub, rows)
    hub.home.entity_area["camera.140_frontdoor"] = "porch"
    monkeypatch.setattr(time, "time", lambda: end + 60)
    hub.db.update("people", "id", people["avery"]["id"], {"denies": [{"action": "camera.view", "areas": ["porch"]}]})
    avery = hub.subject_for_person(hub.db.person(people["avery"]["id"]))
    out = await hub.camera_sense.overnight(avery, use_ai=False)
    assert {v["camera"] for v in out["visits"]} == {"140_driveway", "140_backyard"}
    kid = await hub.camera_sense.overnight(hub.subject_for_person(people["theo"]), use_ai=False)
    assert kid["summary"] is None and kid["visits"] == []


async def test_morning_note_goes_once_quietly_and_to_history(hub, people, sent, monkeypatch):
    start, end, rows = _night_rows(hub)
    _fake_frigate(hub, rows)
    monkeypatch.setattr(time, "time", lambda: end + 120)
    hub.alerts.set_prefs(people["avery"]["id"], {"overnight": False})
    n = await hub.camera_sense.morning(end + 120)
    assert n == 1 and who(hub, sent) == ["Dylan"]
    assert sent[0]["silent"] is True and sent[0]["title"] == "Overnight on the cameras"
    assert hub.alerts.history(people["avery"]["id"], kind="summary")[0]["title"] == "Overnight on the cameras"
    assert hub.alerts.history(people["theo"]["id"], kind="summary") == []
    assert await hub.camera_sense.morning(end + 600) == 0                # once a morning
    hub.camera_sense._summary_day = None
    assert await hub.camera_sense.morning(end + 900) == 0                # and across a restart


def test_overnight_route(hub, people, home_client):
    start, end, rows = _night_rows(hub)
    _fake_frigate(hub, rows)
    day = datetime.fromtimestamp(end, hub.policy.tz).strftime("%Y-%m-%d")
    r = home_client.get(f"/v1/cameras/overnight?day={day}", headers=people["phones"]["Dylan"].h)
    assert r.status_code == 200 and r.json()["day"] == day
    assert home_client.get("/v1/cameras/overnight", headers=people["phones"]["Theo"].h).status_code == 403
    assert home_client.get("/v1/cameras/overnight?day=nope", headers=people["phones"]["Dylan"].h).status_code == 400


@pytest.mark.parametrize("q,labels", [("did a deer come by", ["deer"]), ("any cats", ["cat"]),
                                      ("animals in the backyard", None)])
def test_animal_words(hub, q, labels):
    hub.frigate._info = dict(CAMS)
    f = hub.camera_sense.parse(q, set(CAMS))
    if labels:
        assert f.labels[-len(labels):] == labels
    else:
        assert "fox" in f.labels and f.cameras == ["140_backyard"]


# -- history by day and by camera ---------------------------------------------
def _summary_rows():
    return [{"camera": "140_frontdoor", "day": "2026-12-21", "label": "person", "count": 4},
            {"camera": "140_frontdoor", "day": "2026-12-21", "label": "package", "count": 1},
            {"camera": "140_driveway", "day": "2026-12-21", "label": "truck", "count": 2},
            {"camera": "140_backyard", "day": "2026-12-20", "label": "fox", "count": 3},
            {"camera": "140_backyard", "day": "bad", "label": "fox", "count": 3}]


def test_days_count_by_kind_and_camera_for_this_person_only(hub, people, home_client):
    _fake_frigate(hub, [])

    async def summary(timezone=None):
        return _summary_rows()

    hub.frigate.events_summary = summary
    r = home_client.get("/v1/cameras/days", headers=people["phones"]["Dylan"].h).json()["days"]
    assert [d["day"] for d in r] == ["2026-12-21", "2026-12-20"]
    assert r[0]["count"] == 7 and r[0]["kinds"] == {"person": 4, "package": 1, "car": 2}
    assert r[0]["cameras"] == {"140_frontdoor": 5, "140_driveway": 2}
    hub.home.entity_area["camera.140_backyard"] = "yard"
    hub.db.update("people", "id", people["avery"]["id"], {"denies": [{"action": "camera.view", "areas": ["yard"]}]})
    r = home_client.get("/v1/cameras/days", headers=people["phones"]["Avery"].h).json()["days"]
    assert [d["day"] for d in r] == ["2026-12-21"]
    assert home_client.get("/v1/cameras/days", headers=people["phones"]["Theo"].h).status_code == 403


def test_events_by_kind_and_day_with_lines_and_camera_denies(hub, people, home_client):
    now = time.time()
    calls = _fake_frigate(hub, [_e("140_frontdoor", "package", now - 300), _e("140_driveway", "truck", now - 200),
                                _e("140_backyard", "fox", now - 100)])
    h = people["phones"]["Dylan"].h
    r = home_client.get("/v1/cameras/events", params={"kind": "car", "after": now - 3600}, headers=h).json()
    assert [i["label"] for i in r["items"]] == ["truck"] and r["items"][0]["line"] == "A truck pulled into the driveway"
    assert calls[-1]["after"] == now - 3600
    assert home_client.get("/v1/cameras/events", params={"kind": "ufo"}, headers=h).status_code == 400
    hub.home.entity_area["camera.140_backyard"] = "yard"
    hub.db.update("people", "id", people["avery"]["id"], {"denies": [{"action": "camera.view", "areas": ["yard"]}]})
    ha = people["phones"]["Avery"].h
    r = home_client.get("/v1/cameras/events", headers=ha).json()
    assert {i["camera"] for i in r["items"]} == {"140_frontdoor", "140_driveway"}
    assert home_client.get("/v1/cameras/events", params={"camera": "140_backyard"}, headers=ha).status_code == 404


def test_recordings_by_day_and_hour_and_a_clamped_clip(hub, people, home_client):
    _fake_frigate(hub, [])
    asked = []

    async def summary(camera, timezone=None):
        return [{"day": "2026-12-22", "events": 9, "hours": [{"hour": "18", "duration": 3600, "events": 4},
                                                              {"hour": "7", "duration": 1500.0, "events": 0},
                                                              {"hour": "3", "duration": 0}]},
                {"day": "2026-12-21", "hours": [{"hour": "23", "duration": 600}]}]

    class Resp:
        content = b"mp4"

    async def clip(camera, start, end):
        asked.append((camera, start, end))
        return Resp()

    hub.frigate.recordings_summary = summary
    hub.frigate.recording_clip = clip
    h = people["phones"]["Dylan"].h
    r = home_client.get("/v1/cameras/140_frontdoor/recordings", headers=h).json()
    assert r["days"][0] == {"day": "2026-12-22", "hours": [{"hour": 7, "minutes": 25, "events": 0},
                                                           {"hour": 18, "minutes": 60, "events": 4}]}
    got = home_client.get("/v1/cameras/140_frontdoor/recording.mp4", params={"start": 1000, "seconds": 9999}, headers=h)
    assert got.status_code == 200 and got.content == b"mp4" and asked[-1] == ("140_frontdoor", 1000, 1180)
    assert home_client.get("/v1/cameras/nope/recordings", headers=h).status_code == 404
    kid = people["phones"]["Theo"].h
    assert home_client.get("/v1/cameras/140_frontdoor/recordings", headers=kid).status_code == 403


# -- the picture, when Frigate has no words -----------------------------------
class _Block:
    type = "text"

    def __init__(self, text):
        self.text = text


class _Usage:
    input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens = 900, 15, 0, 0


class _Messages:
    def __init__(self, line, delay=0.0):
        self.line, self.delay, self.calls = line, delay, []

    async def create(self, **kw):
        self.calls.append(kw)
        await asyncio.sleep(self.delay)

        class R:
            content = [_Block('{"line": "%s"}' % self.line)]
            model = kw["model"]
            usage = _Usage()
        return R()


def _see_on(hub, line, delay=0.0):
    _brain_on(hub, "{}")
    msgs = _Messages(line, delay)

    class Client:
        messages = msgs

    hub.brain.router.provider._anthropic = lambda: Client()

    async def snap(_eid, height=None):
        assert height == 360
        return b"\xff\xd8jpg"

    hub.frigate.event_snapshot = snap
    return msgs


async def test_claude_words_replace_the_alert_line_quietly_and_reach_history_and_search(hub, people, sent):
    hub.frigate._info = dict(CAMS)
    msgs = _see_on(hub, "Delivery driver leaving a box on the porch.")
    e = ev(eid="see1")
    assert await hub.alerts.on_frigate(e) == 2
    first = len(sent)
    for _ in range(100):  # the alert started the look in the background
        if "see1" in hub.camera_sense.seen() and not hub.camera_sense._seeing:
            break
        await asyncio.sleep(0.01)
    line = "Delivery driver leaving a box on the porch"
    assert await hub.camera_sense._see(e, "Front Door") is None  # never twice for one event
    content = msgs.calls[0]["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"
    assert hub.alerts.history(people["dylan"]["id"], kind="camera")[0]["body"] == line
    assert hub.camera_sense.seen()["see1"] == line
    assert hub.db.one("SELECT COUNT(*) AS n FROM ai_runs WHERE job='camera_see'", [])["n"] == 1
    assert len(sent) == first  # nothing new rang
    rows = hub.camera_sense.lines([{"id": "see1", "camera": "140_frontdoor", "label": "person"}])
    assert frigate_description(rows[0]) == line


async def test_no_picture_goes_out_when_frigate_described_it_or_the_day_is_spent(hub, people, sent, monkeypatch):
    hub.frigate._info = dict(CAMS)
    msgs = _see_on(hub, "Someone")
    e = {**ev(eid="see2"), "data": {"description": "A man waves at the door."}}
    await hub.alerts.on_frigate(e)
    assert sent[0]["body"] == "A man waves at the door."
    await asyncio.sleep(0)
    assert msgs.calls == []
    monkeypatch.setattr("hub.camerasense.SEE_PER_DAY", 0)
    assert await hub.camera_sense.see(ev(eid="see3"), "Front Door") is None and msgs.calls == []


async def test_a_slow_answer_is_dropped(hub, people, monkeypatch):
    hub.frigate._info = dict(CAMS)
    monkeypatch.setattr("hub.camerasense.SEE_TIMEOUT_S", 0.05)
    _see_on(hub, "Too late", delay=1.0)
    assert await hub.camera_sense._see(ev(eid="see4"), "Front Door") is None
    assert "see4" not in hub.camera_sense.seen()
