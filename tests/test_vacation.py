"""Holiday mode: heating down, hot water down, only important notifications, back when home."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def test_vacation(hass: HomeAssistant, notify_calls, freezer) -> None:
    freezer.move_to("2026-12-20 10:00:00")
    entry = MockConfigEntry(domain="smarthome_ui", data={}, title="Smarthome UI Core")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    runtime.store.set_notify({"sources": {"hh.waste": {"push": True}}})
    temps = async_mock_service(hass, "climate", "set_temperature")
    numbers = async_mock_service(hass, "number", "set_value")
    hass.states.async_set("climate.bad", "heat", {"temperature": 22, "min_temp": 5})
    hass.states.async_set("climate.aus", "off", {"temperature": 20})
    hass.states.async_set("number.lwz_tagbetrieb_temperatursoll_hk_1", "21", {"min": 5, "max": 30})
    hass.states.async_set(
        "number.lwz_komfortbetrieb_warmwasser_temperatursoll", "50", {"min": 10, "max": 65}
    )
    hass.states.async_set("person.anna", "not_home")
    await hass.async_block_till_done()
    vac = runtime.vacation
    until = int((dt_util.utcnow() + timedelta(hours=30)).timestamp() * 1000)
    await vac.async_set(True, {"until": until})
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.bad": 19.0}
    assert {c.data["entity_id"]: c.data["value"] for c in numbers} == {
        "number.lwz_tagbetrieb_temperatursoll_hk_1": 18.0,
        "number.lwz_komfortbetrieb_warmwasser_temperatursoll": 40.0,
    }
    assert hass.states.get("switch.security_vacation").state == "on"
    # only important notifications: waste is held back, security goes out
    notify_calls.clear()
    assert not runtime.engine.send("Müll", "Restmüll rausstellen", src="hh.waste")
    assert runtime.engine.send("Alarm", "Bewegung im Flur", src="sec.alarm")
    assert vac.info()["suppressed"] == 1
    # 24 h before the return date: heating and hot water back
    temps.clear()
    numbers.clear()
    freezer.tick(timedelta(hours=7))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert {c.data["entity_id"]: c.data["temperature"] for c in temps} == {"climate.bad": 22}
    assert vac.info()["preheated"]
    # somebody comes home: off, summary push
    notify_calls.clear()
    hass.states.async_set("person.anna", "home")
    await hass.async_block_till_done()
    assert not vac.on and hass.states.get("switch.security_vacation").state == "off"
    msg = next(c.data for c in notify_calls if c.data.get("title") == "Willkommen zurück")
    assert "1 Mitteilung zurückgehalten" in msg["message"]
    assert vac.settings()["until"] is None


async def test_vacation_heat_pump_eco_ventilation_lights(hass: HomeAssistant, notify_calls) -> None:
    """Eco setpoints go down too, ventilation to a level, lights off – and everything comes back."""
    entry = MockConfigEntry(domain="smarthome_ui", data={}, title="Smarthome UI Core")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    numbers = async_mock_service(hass, "number", "set_value")
    selects = async_mock_service(hass, "select", "select_option")
    lights_off = async_mock_service(hass, "light", "turn_off")
    hass.states.async_set("number.lwz_tagbetrieb_temperatursoll_hk_1", "22", {"min": 5})
    hass.states.async_set(
        "number.lwz_absenkbetrieb_temperatursoll_hk_1",
        "21.5",
        {"min": 5, "friendly_name": "LWZ Ecobetrieb Temperatursoll HK 1"},
    )
    hass.states.async_set("number.lwz_absenkbetrieb_warmwasser_temperatursoll", "50", {"min": 10})
    hass.states.async_set(
        "select.lwz_lufterstufe_eco",
        "0",
        {"options": ["0", "1", "2", "3"], "friendly_name": "Lüfterstufe Eco"},
    )
    hass.states.async_set("select.lwz_lufterstufe_komfort", "1", {"options": ["0", "1", "2", "3"]})
    hass.states.async_set("sensor.lwz_intensivluftung_dauer", "60")
    hass.states.async_set("light.flur", "on")
    hass.states.async_set("light.bad", "off")
    await hass.async_block_till_done()
    vac = runtime.vacation
    await vac.async_set(True, {"offset": 3, "hot_water": 45, "ventilation": 1})
    assert {c.data["entity_id"]: c.data["value"] for c in numbers} == {
        "number.lwz_tagbetrieb_temperatursoll_hk_1": 19.0,
        "number.lwz_absenkbetrieb_temperatursoll_hk_1": 18.5,
        "number.lwz_absenkbetrieb_warmwasser_temperatursoll": 45.0,
    }
    # only the level that differs is changed
    assert [(c.data["entity_id"], c.data["option"]) for c in selects] == [
        ("select.lwz_lufterstufe_eco", "1")
    ]
    assert lights_off[0].data["entity_id"] == ["light.flur"]
    numbers.clear()
    selects.clear()
    await vac.async_set(False)
    assert {c.data["entity_id"]: c.data["value"] for c in numbers} == {
        "number.lwz_tagbetrieb_temperatursoll_hk_1": 22.0,
        "number.lwz_absenkbetrieb_temperatursoll_hk_1": 21.5,
        "number.lwz_absenkbetrieb_warmwasser_temperatursoll": 50.0,
    }
    assert [(c.data["entity_id"], c.data["option"]) for c in selects] == [
        ("select.lwz_lufterstufe_eco", "0")
    ]
