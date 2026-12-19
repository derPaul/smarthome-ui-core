"""Usage of the dashboard: counters per day, labels, switching off and deleting."""

from __future__ import annotations

from datetime import datetime

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smarthome_ui.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def test_usage(hass: HomeAssistant, hass_ws_client, freezer) -> None:
    tz = dt_util.get_default_time_zone()
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="Smarthome UI Core")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    usage = entry.runtime_data.usage
    client = await hass_ws_client(hass)
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 1, 10, 0, tzinfo=tz)))

    async def ws(**msg):
        await client.send_json_auto_id(msg)
        res = await client.receive_json()
        assert res["success"], res
        return res["result"]

    res = await ws(
        type="smarthome_ui/usage/add",
        counts={"desk|view|home": 2, "desk|click|home|energy|nav": 3},
        labels={"sec:home|energy": "  Energie   heute "},
    )
    assert res == {"taken": 2, "enabled": True}
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 2, 10, 0, tzinfo=tz)))
    await ws(type="smarthome_ui/usage/add", counts={"desk|view|home": 1})
    info = await ws(type="smarthome_ui/usage/info", days=30)
    assert info["counts"] == {"desk|view|home": 3, "desk|click|home|energy|nav": 3}
    assert info["per_day"] == {"2026-12-01": 2, "2026-12-02": 1}
    assert info["labels"] == {"sec:home|energy": "Energie heute"}
    assert info["since"] == "2026-12-01"
    # only today
    assert (await ws(type="smarthome_ui/usage/info", days=1))["counts"] == {"desk|view|home": 1}

    # switched off: nothing is added, what was counted stays
    await ws(type="smarthome_ui/usage/set", enabled=False)
    res = await ws(type="smarthome_ui/usage/add", counts={"desk|view|home": 5})
    assert res == {"taken": 0, "enabled": False}
    assert usage.days["2026-12-02"] == {"desk|view|home": 1}

    # older than 90 days are dropped
    await ws(type="smarthome_ui/usage/set", enabled=True)
    freezer.move_to(dt_util.as_utc(datetime(2027, 3, 1, 10, 0, tzinfo=tz)))
    await ws(type="smarthome_ui/usage/add", counts={"phone|view|home": 1})
    assert "2026-12-01" not in usage.days and "2026-12-02" in usage.days

    info = await ws(type="smarthome_ui/usage/set", clear=True)
    assert info["counts"] == {} and info["since"] is None
    await hass.config_entries.async_unload(entry.entry_id)
