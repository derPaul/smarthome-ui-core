"""Blueprint "Schalter-Tasten": short, long and held presses per button."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.components.blueprint import models
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml

from .test_blueprints_heating import FOLDER, _automation


def test_switch_blueprint_valid() -> None:
    bp = models.Blueprint(
        load_yaml(FOLDER / "switch_buttons.yaml"),
        expected_domain="automation",
        schema=BLUEPRINT_SCHEMA,
    )
    assert bp.metadata["source_url"].endswith("switch_buttons.yaml")


async def test_switch_buttons(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    on = "event.dimmer_button_1"
    up = "event.dimmer_button_2"
    for eid in (on, up):
        hass.states.async_set(eid, "unknown", {"event_types": ["short_release", "long_press"]})
    toggle = async_mock_service(hass, "light", "toggle")
    turn_on = async_mock_service(hass, "light", "turn_on")
    await _automation(
        hass,
        "switch_buttons",
        {
            "button_1": [on],
            "short_1": [{"action": "light.toggle", "target": {"entity_id": "light.a"}}],
            "long_1": [{"action": "light.turn_on", "target": {"entity_id": "light.b"}}],
            "button_2": [up],
            "hold_2": [
                {
                    "action": "light.turn_on",
                    "target": {"entity_id": "light.a"},
                    "data": {"brightness_step_pct": 10},
                }
            ],
        },
    )

    async def press(eid: str, kind: str, n: int) -> None:
        stamp = (dt_util.utcnow() + timedelta(milliseconds=n)).isoformat()
        hass.states.async_set(eid, stamp, {"event_type": kind})
        await hass.async_block_till_done()

    await press(on, "initial_press", 1)  # ignored
    await press(on, "short_release", 2)
    assert [c.data["entity_id"] for c in toggle] == [["light.a"]]
    assert not turn_on
    await press(on, "long_press", 3)
    assert [c.data["entity_id"] for c in turn_on] == [["light.b"]]
    await press(up, "repeat", 4)
    await press(up, "repeat", 5)
    assert [c.data.get("brightness_step_pct") for c in turn_on[1:]] == [10, 10]
    await press(up, "short_release", 6)  # no action for short on button 2
    assert len(toggle) == 1 and len(turn_on) == 3
    # restored old event (restart): nothing
    hass.states.async_set(on, "unavailable", {})
    hass.states.async_set(on, "2026-01-01T10:00:00+00:00", {"event_type": "short_release"})
    await hass.async_block_till_done()
    assert len(toggle) == 1


async def test_switch_buttons_zigbee2mqtt(
    hass: HomeAssistant, entry: MockConfigEntry, mqtt_mock
) -> None:
    toggle = async_mock_service(hass, "light", "toggle")
    turn_on = async_mock_service(hass, "light", "turn_on")
    turn_off = async_mock_service(hass, "light", "turn_off")
    await _automation(
        hass,
        "switch_buttons",
        {
            "z2m_name": "Office - Switch",
            "short_1": [{"action": "light.toggle", "target": {"entity_id": "light.a"}}],
            "hold_2": [
                {
                    "action": "light.turn_on",
                    "target": {"entity_id": "light.a"},
                    "data": {"brightness_step_pct": 10},
                }
            ],
            "long_4": [{"action": "light.turn_off", "target": {"entity_id": "all"}}],
        },
    )
    topic = "zigbee2mqtt/Office - Switch/action"
    for payload in (
        "on_press",
        "on_press_release",
        "up_hold",
        "up_hold",
        "up_hold_release",
        "off_press",
        "off_hold",
        "off_hold_release",
        "down_press_release",
    ):
        async_fire_mqtt_message(hass, topic, payload)
        await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "zigbee2mqtt/Other/action", "on_press_release")
    await hass.async_block_till_done()
    assert len(toggle) == 1
    assert [c.data.get("brightness_step_pct") for c in turn_on] == [10, 10]
    assert len(turn_off) == 1


async def _settle(hass: HomeAssistant) -> None:
    """Let pending callbacks run without waiting for automations that wait themselves."""
    for _ in range(20):
        await asyncio.sleep(0)


async def test_switch_buttons_double_zigbee2mqtt(
    hass: HomeAssistant, entry: MockConfigEntry, mqtt_mock, freezer
) -> None:
    toggle = async_mock_service(hass, "light", "toggle")
    strip = async_mock_service(hass, "switch", "toggle")
    turn_on = async_mock_service(hass, "light", "turn_on")
    await _automation(
        hass,
        "switch_buttons",
        {
            "z2m_name": "Office - Switch",
            "short_1": [{"action": "light.toggle", "target": {"entity_id": "light.a"}}],
            "double_1": [{"action": "switch.toggle", "target": {"entity_id": "switch.leiste"}}],
            "short_2": [{"action": "light.turn_on", "target": {"entity_id": "light.a"}}],
        },
    )
    topic = "zigbee2mqtt/Office - Switch/action"

    async def send(*payloads: str) -> None:
        for payload in payloads:
            async_fire_mqtt_message(hass, topic, payload)
            await _settle(hass)

    async def later(seconds: float) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await _settle(hass)

    # double: the strip toggles once, the light not at all
    await send("on_press", "on_press_release", "on_press", "on_press_release")
    await later(2)
    assert len(strip) == 1 and not toggle
    # single: after the window the light toggles, the strip not
    await send("on_press", "on_press_release")
    await later(1)
    await later(1)
    assert len(toggle) == 1 and len(strip) == 1
    # a button without double reacts at once
    await later(2)
    await send("up_press", "up_press_release")
    assert len(turn_on) == 1


async def test_switch_buttons_double_event(
    hass: HomeAssistant, entry: MockConfigEntry, freezer
) -> None:
    on = "event.dimmer_button_1"
    hass.states.async_set(on, "unknown", {"event_types": ["initial_press", "short_release"]})
    toggle = async_mock_service(hass, "light", "toggle")
    strip = async_mock_service(hass, "switch", "toggle")
    await _automation(
        hass,
        "switch_buttons",
        {
            "button_1": [on],
            "short_1": [{"action": "light.toggle", "target": {"entity_id": "light.a"}}],
            "double_1": [{"action": "switch.toggle", "target": {"entity_id": "switch.leiste"}}],
        },
    )

    async def press(kind: str) -> None:
        hass.states.async_set(on, dt_util.utcnow().isoformat(), {"event_type": kind})
        await _settle(hass)
        freezer.tick(timedelta(milliseconds=120))

    async def later(seconds: float) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await _settle(hass)

    for kind in ("initial_press", "short_release", "initial_press", "short_release"):
        await press(kind)
    await later(2)
    assert len(strip) == 1 and not toggle
    await press("initial_press")
    await press("short_release")
    await later(1)
    await later(1)
    assert len(toggle) == 1 and len(strip) == 1
