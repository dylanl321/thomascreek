"""The permissions and replies used by Family > Shopping and the household chores view."""
from unittest.mock import AsyncMock

import pytest

from hub.adapters.base import AdapterError
from tests.conftest import Phone


@pytest.mark.parametrize("role", ["adult", "tablet", "child", "guest"])
def test_family_list_permissions(hub, home_client, role):
    person = hub.db.add_person("Test profile", role)
    phone = Phone(home_client)
    phone.enroll()
    hub.db.update("devices", "id", phone.device_id, {"person_id": person["id"], "status": "active"})
    phone.sign_in()
    hub.mealie = AsyncMock()
    hub.mealie.shopping.return_value = [{"id": "basket", "name": "Groceries", "items": []}]
    hub.config.hub.dry_run = False
    headers = phone.h
    lists = home_client.get("/v1/shopping", headers=headers)
    add = home_client.post("/v1/shopping/basket/items", headers=headers, json={"text": "Rice"})
    check = home_client.patch("/v1/shopping/basket/items/rice", headers=headers, json={"done": True})
    boards = home_client.get("/v1/chores/all", headers=headers)
    assert boards.status_code == (200 if role == "adult" else 403)
    if role == "guest":
        assert lists.status_code == add.status_code == check.status_code == 403
        hub.mealie.shopping.assert_not_awaited()
        hub.mealie.add_item.assert_not_awaited()
        hub.mealie.set_item_done.assert_not_awaited()
        return
    assert lists.json()["lists"] == hub.mealie.shopping.return_value
    assert add.json() == check.json() == {"ok": True}
    hub.mealie.add_item.assert_awaited_once_with("basket", "Rice")
    hub.mealie.set_item_done.assert_awaited_once_with("rice", True)

    hub.config.hub.dry_run = True
    hub.config.hub.live_actions = []
    practice = home_client.post("/v1/shopping/basket/items", headers=headers, json={"text": "Tea"})
    assert practice.json()["dry_run"] is True
    hub.mealie.add_item.assert_awaited_once()
    hub.mealie.shopping.side_effect = AdapterError("Shopping unavailable")
    assert home_client.get("/v1/shopping", headers=headers).status_code == 503
