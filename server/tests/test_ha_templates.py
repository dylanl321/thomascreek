"""Home Assistant's registries read through templates, the way used until its websocket answers."""

import asyncio
import json
import re

from hub.adapters import homeassistant


def test_devices_are_read_in_parts(hub, monkeypatch):
    known = [{"id": f"d{i}", "entities": [f"light.l{i}"]} for i in range(10)]
    asked = []

    async def render(template):
        part, parts = map(int, re.search(r"\[(\d+)::(\d+)\]", template).groups())
        assert "%(" not in template
        asked.append(part)
        return json.dumps({"devices": known[part::parts], "platforms": [["media_player.tv", "cast"]]})

    monkeypatch.setattr(hub.ha, "render", render)
    got = asyncio.run(hub.ha.devices())
    assert asked == list(range(homeassistant.DEVICE_PARTS))
    assert sorted(d["id"] for d in got["devices"]) == sorted(d["id"] for d in known)
    assert got["platforms"] == [["media_player.tv", "cast"]]
