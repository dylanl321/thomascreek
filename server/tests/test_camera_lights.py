"""A light that is part of a doorbell or camera is not a room light (Dec 23 2026: the wall tablet's Living Room
showed "Living Doorbell Basic" among its lights and counted it as on)."""


def _room(body, rid):
    return next(r for r in body["rooms"] if r["id"] == rid)


def test_doorbell_and_camera_lights_are_not_room_lights(hub, people, home_client):
    st = hub.home.states
    st["light.living_doorbell_basic"] = {"entity_id": "light.living_doorbell_basic", "state": "on",
                                         "attributes": {"friendly_name": "Living Doorbell Basic"}}
    st["light.porch_cam_status"] = {"entity_id": "light.porch_cam_status", "state": "on",
                                    "attributes": {"friendly_name": "Porch status light"}}
    for eid in ("light.living_doorbell_basic", "light.porch_cam_status"):
        hub.home.entity_area[eid] = "kitchen"
    hub.home.entity_device["light.porch_cam_status"] = "dev_porch"
    hub.home.ha_devices["dev_porch"] = {"id": "dev_porch", "entities": ["camera.porch", "light.porch_cam_status"]}
    st["light.creek_ptz_floodlight"] = {"entity_id": "light.creek_ptz_floodlight", "state": "off",
                                        "attributes": {"friendly_name": "Creek PTZ Floodlight"}}
    hub.home.entity_area["light.creek_ptz_floodlight"] = "kitchen"
    hub.home.entity_device["light.creek_ptz_floodlight"] = "dev_creek"
    hub.home.ha_devices["dev_creek"] = {"id": "dev_creek", "entities": ["camera.creek", "light.creek_ptz_floodlight"]}
    ph = people["phones"]["Dylan"]
    body = home_client.get("/v1/home", headers=ph.h).json()
    ids = {d["id"] for d in body["devices"]}
    assert "light.living_doorbell_basic" not in ids and "light.porch_cam_status" not in ids
    assert "light.creek_ptz_floodlight" in ids  # a camera's floodlight is a real light
    kitchen = _room(body, "kitchen")
    assert "light.living_doorbell_basic" not in kitchen["device_ids"]
    # The chip's count and the room's list come from the same devices.
    on = [d for d in body["devices"]
          if d["id"] in kitchen["device_ids"] and d["kind"] == "light" and d["state"].get("on")]
    assert kitchen["summary"].startswith(f"{len(on)} light") or (not on and "light" not in kitchen["summary"])
