"""Light programs: a different effect, colour or scene for a light every day.

Per light (e.g. a Christmas tree or a fairy light chain) the dashboard stores a program:

* ``rotate`` – a list of steps; every day the next one (by date, so the order survives restarts),
* ``weekday`` – one step per weekday (Monday … Sunday); an empty day leaves the light as it is.

A step is an effect of the light (``effect``), a colour with brightness (``color``) or a scene
(``scene``). It is applied whenever the light is switched on – whoever switches it (automation,
Hue app, dashboard) – and at midnight while the light is on, so the new day's step shows up.
"""

from __future__ import annotations

from datetime import date, datetime
import logging
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .const import SIGNAL_DATA
from .store import CoreStore, now_ms

_LOGGER = logging.getLogger(__name__)

SIGNAL_LIGHTPROG = "smarthome_ui_lightprog"
MODES = ("rotate", "weekday")
KINDS = ("effect", "color", "scene")
_OFF = {"off", "unavailable", "unknown"}


def clean_step(step: Any) -> dict[str, Any] | None:
    """Return a valid step or None (empty day)."""
    if not isinstance(step, dict):
        return None
    kind = step.get("kind")
    out: dict[str, Any] = {"kind": kind}
    if kind == "effect" and isinstance(step.get("effect"), str) and step["effect"]:
        out["effect"] = step["effect"]
    elif kind == "color":
        rgb = step.get("rgb")
        if not (isinstance(rgb, (list, tuple)) and len(rgb) == 3):
            return None
        try:
            out["rgb"] = [max(0, min(255, int(c))) for c in rgb]
        except (TypeError, ValueError):
            return None
    elif kind == "scene" and str(step.get("scene", "")).startswith("scene."):
        out["scene"] = step["scene"]
    else:
        return None
    if kind != "scene" and step.get("brightness") not in (None, ""):
        try:
            out["brightness"] = max(1, min(100, int(step["brightness"])))
        except (TypeError, ValueError):
            pass
    if isinstance(step.get("label"), str) and step["label"].strip():
        out["label"] = step["label"].strip()[:40]
    return out


class LightPrograms:
    """Daily effects, colours or scenes per light."""

    def __init__(self, hass: HomeAssistant, store: CoreStore) -> None:
        """Initialize."""
        self.hass = hass
        self.store = store
        self._unsub: list[CALLBACK_TYPE] = []

    @property
    def data(self) -> dict[str, Any]:
        """Return the stored programs (entity_id -> program)."""
        return self.store.data.setdefault("lightprog", {})

    def program(self, entity_id: str) -> dict[str, Any]:
        """Return one program with defaults."""
        own = self.data.get(entity_id) or {}
        week = list(own.get("week") or [])[:7]
        week += [None] * (7 - len(week))
        return {
            "enabled": own.get("enabled", True),
            "mode": own.get("mode") if own.get("mode") in MODES else "rotate",
            "steps": [s for s in (clean_step(x) for x in own.get("steps") or []) if s],
            "week": [clean_step(x) for x in week],
            "midnight": own.get("midnight", True),
            "last": own.get("last"),
        }

    def step_for(self, entity_id: str, day: date) -> dict[str, Any] | None:
        """Return the step of a day (None: leave the light as it is)."""
        if entity_id not in self.data:
            return None
        p = self.program(entity_id)
        if not p["enabled"]:
            return None
        if p["mode"] == "weekday":
            return p["week"][day.weekday()]
        steps = p["steps"]
        return steps[day.toordinal() % len(steps)] if steps else None

    def _save(self) -> None:
        self.store.save(SIGNAL_DATA)
        async_dispatcher_send(self.hass, SIGNAL_LIGHTPROG)

    @callback
    def set(self, entity_id: str, values: dict[str, Any]) -> None:
        """Create or change a light's program (only known keys)."""
        own = dict(self.data.get(entity_id) or {})
        if "enabled" in values:
            own["enabled"] = bool(values["enabled"])
        if "midnight" in values:
            own["midnight"] = bool(values["midnight"])
        if values.get("mode") in MODES:
            own["mode"] = values["mode"]
        if "steps" in values:
            own["steps"] = [s for s in (clean_step(x) for x in values["steps"] or []) if s][:31]
        if "week" in values:
            week = list(values["week"] or [])[:7]
            own["week"] = [clean_step(x) for x in week + [None] * (7 - len(week))]
        self.data[entity_id] = own
        self._save()

    @callback
    def remove(self, entity_id: str) -> None:
        """Delete a light's program."""
        if self.data.pop(entity_id, None) is not None:
            self._save()

    # ---------------------------------------------------------------- applying

    async def async_apply(
        self,
        entity_id: str,
        why: str = "manual",
        step: dict[str, Any] | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Apply today's step (or the given one) to a light that is on; return the step."""
        trial = step is not None
        step = clean_step(step) if trial else self.step_for(entity_id, dt_util.now().date())
        state = self.hass.states.get(entity_id)
        if step is None or state is None:
            return None
        if state.state in _OFF and not force:
            return None
        try:
            if step["kind"] == "scene":
                await self.hass.services.async_call(
                    "scene", "turn_on", {"entity_id": step["scene"]}, blocking=True
                )
            else:
                data: dict[str, Any] = {"entity_id": entity_id}
                if step["kind"] == "effect":
                    data["effect"] = step["effect"]
                else:
                    data["rgb_color"] = step["rgb"]
                    # a running effect would keep going over the colour
                    if "off" in (state.attributes.get("effect_list") or []):
                        data["effect"] = "off"
                if "brightness" in step:
                    data["brightness_pct"] = step["brightness"]
                await self.hass.services.async_call("light", "turn_on", data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("Light program %s: %s", entity_id, err)
            return None
        if not trial and entity_id in self.data:
            own = dict(self.data[entity_id])
            own["last"] = {"t": now_ms(), "why": why, "step": step}
            self.data[entity_id] = own
            self._save()
        return step

    @callback
    def _changed(self, event: Event) -> None:
        entity_id = event.data["entity_id"]
        if entity_id not in self.data:
            return
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if new is None or new.state != "on" or (old is not None and old.state == "on"):
            return
        self.hass.async_create_task(self.async_apply(entity_id, "on"))

    @callback
    def _midnight(self, _now: datetime) -> None:
        for entity_id in list(self.data):
            p = self.program(entity_id)
            state = self.hass.states.get(entity_id)
            if p["enabled"] and p["midnight"] and state is not None and state.state == "on":
                self.hass.async_create_task(self.async_apply(entity_id, "midnight"))

    @callback
    def async_setup(self) -> None:
        """Start listening."""
        self._unsub.append(self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._changed))
        self._unsub.append(
            async_track_time_change(self.hass, self._midnight, hour=0, minute=0, second=5)
        )

    @callback
    def async_stop(self) -> None:
        """Stop."""
        for unsub in self._unsub:
            unsub()
        self._unsub.clear()

    def info(self) -> dict[str, Any]:
        """Return all programs with today's and tomorrow's step."""
        today = dt_util.now().date()
        tomorrow = date.fromordinal(today.toordinal() + 1)
        return {
            "today": today.isoformat(),
            "programs": {
                entity_id: {
                    **self.program(entity_id),
                    "step_today": self.step_for(entity_id, today),
                    "step_tomorrow": self.step_for(entity_id, tomorrow),
                }
                for entity_id in self.data
            },
        }
