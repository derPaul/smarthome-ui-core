"""Light programs: a different effect, colour or scene every day."""

from __future__ import annotations

from datetime import datetime

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.smarthome_ui.const import DOMAIN
from custom_components.smarthome_ui.lightprog import clean_step
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

EFFECTS = ["off", "candle", "fire", "sparkle", "glisten"]


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    hass.states.async_set("light.baum", "off", {"effect_list": EFFECTS})
    hass.states.async_set("light.kette", "off", {"effect_list": EFFECTS})
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="Smarthome UI Core")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_clean_step() -> None:
    assert clean_step({"kind": "effect", "effect": "fire", "brightness": 150}) == {
        "kind": "effect",
        "effect": "fire",
        "brightness": 100,
    }
    assert clean_step({"kind": "color", "rgb": [300, -4, "20"]}) == {
        "kind": "color",
        "rgb": [255, 0, 20],
    }
    assert clean_step({"kind": "scene", "scene": "scene.abend", "brightness": 50}) == {
        "kind": "scene",
        "scene": "scene.abend",
    }
    assert clean_step({"kind": "scene", "scene": "light.x"}) is None
    assert clean_step({"kind": "color", "rgb": [1, 2]}) is None
    assert clean_step(None) is None


async def test_lightprog(hass: HomeAssistant, hass_ws_client, freezer) -> None:
    tz = dt_util.get_default_time_zone()
    lights = async_mock_service(hass, "light", "turn_on")
    scenes = async_mock_service(hass, "scene", "turn_on")
    entry = await _setup(hass)
    rt = entry.runtime_data
    client = await hass_ws_client(hass)
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 9, 17, 0, tzinfo=tz)))  # Wednesday
    # the midnight schedule was set up at the real time: plan it again from the test time
    rt.lightprog.async_stop()
    rt.lightprog.async_setup()

    # tree: order, every day the next one
    steps = [
        {"kind": "effect", "effect": "candle"},
        {"kind": "color", "rgb": [255, 0, 0], "brightness": 60},
        {"kind": "scene", "scene": "scene.weihnachten"},
    ]
    await client.send_json_auto_id(
        {"type": "smarthome_ui/lightprog/set", "entity_id": "light.baum", "steps": steps}
    )
    res = (await client.receive_json())["result"]
    prog = res["programs"]["light.baum"]
    today = datetime(2026, 12, 9).date().toordinal()
    assert prog["mode"] == "rotate" and len(prog["steps"]) == 3
    assert prog["step_today"] == clean_step(steps[today % 3])
    assert prog["step_tomorrow"] == clean_step(steps[(today + 1) % 3])

    # chain: per weekday, Wednesday sparkle, Thursday left alone
    week = [None] * 7
    week[2] = {"kind": "effect", "effect": "sparkle", "brightness": 80}
    await client.send_json_auto_id(
        {
            "type": "smarthome_ui/lightprog/set",
            "entity_id": "light.kette",
            "mode": "weekday",
            "week": week,
        }
    )
    res = (await client.receive_json())["result"]
    kette = res["programs"]["light.kette"]
    assert kette["step_today"] == {"kind": "effect", "effect": "sparkle", "brightness": 80}
    assert kette["step_tomorrow"] is None

    # switched on (by anyone): today's step is applied once
    hass.states.async_set("light.kette", "on", {"effect_list": EFFECTS})
    await hass.async_block_till_done()
    assert lights[-1].data == {
        "entity_id": "light.kette",
        "effect": "sparkle",
        "brightness_pct": 80,
    }
    n = len(lights)
    # a change while on (our own call, a new brightness) does not apply again
    hass.states.async_set("light.kette", "on", {"effect_list": EFFECTS, "brightness": 10})
    await hass.async_block_till_done()
    assert len(lights) == n
    assert rt.lightprog.program("light.kette")["last"]["why"] == "on"

    # the tree on a colour day: colour with brightness and the effect stopped
    hass.states.async_set("light.baum", "on", {"effect_list": EFFECTS})
    await hass.async_block_till_done()
    step = clean_step(steps[today % 3])
    if step["kind"] == "scene":
        assert scenes[-1].data == {"entity_id": "scene.weihnachten"}
    elif step["kind"] == "color":
        assert lights[-1].data == {
            "entity_id": "light.baum",
            "rgb_color": [255, 0, 0],
            "effect": "off",
            "brightness_pct": 60,
        }
    else:
        assert lights[-1].data == {"entity_id": "light.baum", "effect": "candle"}

    # midnight: lights that are on get the new day's step; the chain has none on Thursday
    lights.clear()
    scenes.clear()
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 10, 0, 0, 5, tzinfo=tz)))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    nxt = clean_step(steps[(today + 1) % 3])
    done = [c.data.get("entity_id") for c in lights] + [c.data["entity_id"] for c in scenes]
    assert "light.kette" not in done
    assert (nxt["scene"] if nxt["kind"] == "scene" else "light.baum") in done

    # try a step out from the editor: also when the light is off (switches it on)
    hass.states.async_set("light.kette", "off", {"effect_list": EFFECTS})
    await hass.async_block_till_done()
    lights.clear()
    await client.send_json_auto_id(
        {
            "type": "smarthome_ui/lightprog/apply",
            "entity_id": "light.kette",
            "step": {"kind": "effect", "effect": "fire"},
        }
    )
    res = (await client.receive_json())["result"]
    assert res["applied"] == {"kind": "effect", "effect": "fire"}
    assert lights[-1].data == {"entity_id": "light.kette", "effect": "fire"}
    # "apply today" leaves a light that is off alone
    await client.send_json_auto_id(
        {"type": "smarthome_ui/lightprog/apply", "entity_id": "light.baum"}
    )
    hass.states.async_set("light.baum", "off", {"effect_list": EFFECTS})
    await hass.async_block_till_done()
    await client.send_json_auto_id(
        {"type": "smarthome_ui/lightprog/apply", "entity_id": "light.baum"}
    )
    await client.receive_json()
    res = (await client.receive_json())["result"]
    assert res["applied"] is None

    # switched off in the editor: nothing happens on switching on; removed: gone
    await client.send_json_auto_id(
        {"type": "smarthome_ui/lightprog/set", "entity_id": "light.baum", "enabled": False}
    )
    await client.receive_json()
    lights.clear()
    scenes.clear()
    hass.states.async_set("light.baum", "on", {"effect_list": EFFECTS})
    await hass.async_block_till_done()
    assert not lights and not scenes
    await client.send_json_auto_id(
        {"type": "smarthome_ui/lightprog/remove", "entity_id": "light.baum"}
    )
    res = (await client.receive_json())["result"]
    assert list(res["programs"]) == ["light.kette"]

    # only lights
    await client.send_json_auto_id(
        {"type": "smarthome_ui/lightprog/set", "entity_id": "switch.x", "steps": []}
    )
    assert (await client.receive_json())["success"] is False
