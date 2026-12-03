"""Routines "Gute Nacht" and "Alle weg": switch off what was chosen."""

from __future__ import annotations

from datetime import datetime, timedelta

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.smarthome_ui.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    hass.states.async_set("person.anna", "home")
    hass.states.async_set("person.ben", "not_home")
    hass.states.async_set("light.kueche", "on")
    hass.states.async_set("light.flur", "off")
    hass.states.async_set("fan.ventilator", "on")
    hass.states.async_set("media_player.tv", "on")
    hass.states.async_set("cover.wohnzimmer", "open")
    hass.states.async_set("sensor.temp", "21")
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="Smarthome UI Core")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_routines(hass: HomeAssistant, notify_calls, hass_ws_client, freezer) -> None:
    tz = dt_util.get_default_time_zone()
    calls = {
        f"{d}.{s}": async_mock_service(hass, d, s)
        for d, s in (
            ("light", "turn_off"),
            ("fan", "turn_off"),
            ("media_player", "turn_off"),
            ("cover", "close_cover"),
        )
    }
    entry = await _setup(hass)
    rt = entry.runtime_data.routines
    client = await hass_ws_client(hass)
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 3, 22, 0, tzinfo=tz)))
    # nothing chosen, nothing on: off by default
    await client.send_json_auto_id({"type": "smarthome_ui/routines/info"})
    res = (await client.receive_json())["result"]
    assert res["night"]["enabled"] is False and res["away"]["entities"] == []
    # choose for the night: lights, fan, TV, cover; a sensor is ignored
    await client.send_json_auto_id(
        {
            "type": "smarthome_ui/routines/set",
            "routine": "night",
            "enabled": True,
            "time_on": True,
            "at": "22:30",
            "entities": [
                "light.kueche",
                "light.flur",
                "fan.ventilator",
                "media_player.tv",
                "cover.wohnzimmer",
                "sensor.temp",
            ],
        }
    )
    res = (await client.receive_json())["result"]
    assert sorted(res["night"]["pending"]) == sorted(
        ["cover.wohnzimmer", "light.kueche", "media_player.tv", "fan.ventilator"]
    )
    # at 22:30 (someone home): only what is on goes off, the cover closes
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 3, 22, 30, 1, tzinfo=tz)))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    offs = {e for s in calls.values() for c in s for e in c.data["entity_id"]}
    assert offs == {"light.kueche", "fan.ventilator", "media_player.tv", "cover.wohnzimmer"}
    assert rt.settings("night")["last"]["why"] == "time"
    assert rt.settings("night")["last"]["count"] == 4
    # everybody gone: after the delay, the away routine runs (not before)
    rt.set("away", {"enabled": True, "delay": 10, "entities": ["light.flur"]})
    hass.states.async_set("light.flur", "on")
    hass.states.async_set("person.anna", "not_home")
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert "light.flur" not in {e for c in calls["light.turn_off"] for e in c.data["entity_id"]}
    # back home within the delay: cancelled
    hass.states.async_set("person.anna", "home")
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert "last" not in rt.settings("away")
    # gone for good
    hass.states.async_set("person.anna", "not_home")
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert rt.settings("away")["last"]["why"] == "away"
    # the service and the dashboard run it too (returns what was switched)
    hass.states.async_set("light.flur", "on")
    res = await hass.services.async_call(
        DOMAIN, "run_routine", {"routine": "away"}, blocking=True, return_response=True
    )
    assert res == {"switched": ["light.flur"]}
