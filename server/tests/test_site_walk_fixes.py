"""Small fixes from the Dec 23 walk of the live hub site."""
from hub import netdevices
from hub.routes import admin_overview, netdevices_web, wall_web


def _objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for v in schema.values():
            yield from _objects(v)
    elif isinstance(schema, list):
        for v in schema:
            yield from _objects(v)


def test_device_naming_schema_is_accepted_by_structured_output():
    # Every object needs additionalProperties: false, or the model call fails with BadRequestError.
    assert all(o.get("additionalProperties") is False for o in _objects(netdevices._schema()))


def test_device_naming_failure_reads_as_words():
    assert "Error" not in netdevices_web._ai_why("BadRequestError")
    assert "switched off" in netdevices_web._ai_why("off")


def test_overview_pipeline_steps_use_whole_words():
    assert admin_overview._short({"id": "fetch", "name": "Downloading"}) == "Download"
    assert admin_overview._short({"id": "find", "name": "Finding a copy"}) == "Finding"


def test_wall_screen_twins_read_their_moment():
    screens = {"kitchen": {"name": "Kitchen"}, "family_day": {"name": "Kitchen"}}
    assert wall_web.label(screens, "family_day") == "Kitchen (Family day)"
    assert wall_web.label({"master": {"name": "Master"}}, "master") == "Master"
