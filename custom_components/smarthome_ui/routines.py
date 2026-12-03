"""Routines "Gute Nacht" and "Alle weg": switch off what is chosen in the dashboard.

Each routine has a list of entities (lights, switches, plugs, fans, media players, covers …) and a
trigger of its own:

* ``night`` – at a time of day (``at``, if ``time_on``; only while someone is home), from the
  dashboard's good-night check or the service ``smarthome_ui.run_routine``,
* ``away`` – once nobody is home for ``delay`` minutes (persons), or the same service.

Running switches off what is on (covers close); entities that are off, unavailable or unknown are
left alone. The last run (when, why, how many) is kept for the dashboard.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_change

from .const import SIGNAL_DATA
from .store import CoreStore, now_ms

_LOGGER = logging.getLogger(__name__)

SIGNAL_ROUTINES = "smarthome_ui_routines"
ROUTINES = ("night", "away")
DEFAULTS: dict[str, dict[str, Any]] = {
    "night": {"enabled": False, "time_on": False, "at": "23:30", "entities": []},
    "away": {"enabled": False, "delay": 10, "entities": []},
}
# what "off" means per domain
_OFF: dict[str, tuple[str, str]] = {
    "light": ("light", "turn_off"),
    "switch": ("switch", "turn_off"),
    "fan": ("fan", "turn_off"),
    "input_boolean": ("input_boolean", "turn_off"),
    "media_player": ("media_player", "turn_off"),
    "humidifier": ("humidifier", "turn_off"),
    "cover": ("cover", "close_cover"),
}
_IDLE = {"off", "closed", "closing", "unavailable", "unknown", "standby", ""}


def _hm(value: Any, default: str) -> tuple[int, int]:
    try:
        hour, minute = str(value or default).split(":")[:2]
        return int(hour) % 24, int(minute) % 60
    except ValueError:
        hour, minute = default.split(":")
        return int(hour), int(minute)


class Routines:
    """Good night and everybody gone."""

    def __init__(
        self, hass: HomeAssistant, store: CoreStore, home_count: Callable[[], int]
    ) -> None:
        """Initialize."""
        self.hass = hass
        self.store = store
        self.home_count = home_count
        self._unsub: list[CALLBACK_TYPE] = []
        self._sched: list[CALLBACK_TYPE] = []
        self._away_timer: CALLBACK_TYPE | None = None

    @property
    def data(self) -> dict[str, Any]:
        """Return the stored routines."""
        return self.store.data.setdefault("routines", {})

    def settings(self, key: str) -> dict[str, Any]:
        """Return one routine's settings with defaults."""
        return {**DEFAULTS[key], **(self.data.get(key) or {})}

    def _save(self) -> None:
        self.store.save(SIGNAL_DATA)
        async_dispatcher_send(self.hass, SIGNAL_ROUTINES)

    @callback
    def set(self, key: str, values: dict[str, Any]) -> None:
        """Change a routine (only known keys)."""
        own = dict(self.data.get(key) or {})
        for k, v in values.items():
            if k in DEFAULTS[key]:
                own[k] = v
        if "entities" in own:
            own["entities"] = [e for e in dict.fromkeys(own["entities"]) if isinstance(e, str)]
        self.data[key] = own
        self._schedule()
        self._save()

    # ---------------------------------------------------------------- running

    def pending(self, key: str) -> list[str]:
        """Return the chosen entities that are on right now."""
        out = []
        for entity_id in self.settings(key)["entities"]:
            state = self.hass.states.get(entity_id)
            domain = entity_id.split(".")[0]
            if state is None or domain not in _OFF or state.state in _IDLE:
                continue
            out.append(entity_id)
        return out

    async def async_run(self, key: str, why: str = "manual") -> list[str]:
        """Switch off (close) the chosen entities that are on; return them."""
        todo = self.pending(key)
        by_service: dict[tuple[str, str], list[str]] = {}
        for entity_id in todo:
            by_service.setdefault(_OFF[entity_id.split(".")[0]], []).append(entity_id)
        done: list[str] = []
        for (domain, service), entities in by_service.items():
            try:
                await self.hass.services.async_call(
                    domain, service, {"entity_id": entities}, blocking=True
                )
                done.extend(entities)
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.warning("Routine %s: %s.%s failed: %s", key, domain, service, err)
        own = dict(self.data.get(key) or {})
        own["last"] = {"t": now_ms(), "why": why, "count": len(done)}
        self.data[key] = own
        self._save()
        return done

    # ---------------------------------------------------------------- triggers

    @callback
    def _night_time(self, _now: datetime) -> None:
        s = self.settings("night")
        if s["enabled"] and s["time_on"] and self.home_count() > 0:
            self.hass.async_create_task(self.async_run("night", "time"))

    @callback
    def _persons(self, event: Event) -> None:
        if not event.data["entity_id"].startswith("person."):
            return
        s = self.settings("away")
        if not s["enabled"]:
            return
        if self.home_count() > 0:
            if self._away_timer:
                self._away_timer()
                self._away_timer = None
            return
        old = event.data.get("old_state")
        if old is None or old.state != "home" or self._away_timer:
            return

        @callback
        def gone(_now: Any) -> None:
            self._away_timer = None
            if self.home_count() == 0 and self.settings("away")["enabled"]:
                self.hass.async_create_task(self.async_run("away", "away"))

        self._away_timer = async_call_later(self.hass, max(0, int(s["delay"] or 0)) * 60, gone)

    @callback
    def _schedule(self) -> None:
        for unsub in self._sched:
            unsub()
        self._sched.clear()
        s = self.settings("night")
        if s["enabled"] and s["time_on"]:
            hour, minute = _hm(s["at"], "23:30")
            self._sched.append(
                async_track_time_change(
                    self.hass, self._night_time, hour=hour, minute=minute, second=0
                )
            )

    @callback
    def async_setup(self) -> None:
        """Start the triggers."""
        self._schedule()
        self._unsub.append(self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._persons))

    @callback
    def async_stop(self) -> None:
        """Stop."""
        for unsub in [*self._unsub, *self._sched]:
            unsub()
        self._unsub.clear()
        self._sched.clear()
        if self._away_timer:
            self._away_timer()
            self._away_timer = None

    def info(self) -> dict[str, Any]:
        """Return both routines for the dashboard."""
        return {key: {**self.settings(key), "pending": self.pending(key)} for key in ROUTINES}
