"""Usage of the dashboard: what is opened, clicked and scrolled to – counted per day.

Only counters are kept, in a file of their own: ``days[YYYY-MM-DD][key] = n``. The dashboard
builds the keys (``<device>|<kind>|<page>|…``, device ``phone``/``tablet``/``desk``), so no
user, time of day or entity value ends up here. ``labels`` keeps a readable name per key part
(the title of a section, the text of a button). Days older than ``KEEP_DAYS`` are dropped.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

KEY = "smarthome_ui_core.usage"
KEEP_DAYS = 90
MAX_KEYS_DAY = 4000
MAX_KEY_LEN = 160
MAX_LABELS = 3000
MAX_LABEL_LEN = 60
MAX_ADD = 50_000


class Usage:
    """Counters of the dashboard's use (per day), saved delayed."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the counters."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, 1, KEY)
        self.days: dict[str, dict[str, int]] = {}
        self.labels: dict[str, str] = {}
        self.enabled = True
        self.since: str | None = None

    async def async_load(self) -> None:
        """Load the stored counters."""
        stored = await self._store.async_load() or {}
        self.days = {
            d: {k: int(n) for k, n in (v or {}).items()}
            for d, v in (stored.get("days") or {}).items()
        }
        self.labels = dict(stored.get("labels") or {})
        self.enabled = stored.get("enabled", True) is not False
        self.since = stored.get("since")
        self._prune()

    def _data(self) -> dict[str, Any]:
        return {
            "days": self.days,
            "labels": self.labels,
            "enabled": self.enabled,
            "since": self.since,
        }

    async def async_flush(self) -> None:
        """Write pending changes now."""
        await self._store.async_save(self._data())

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 30)

    def _today(self) -> str:
        return dt_util.now().date().isoformat()

    def _prune(self) -> None:
        cutoff = (dt_util.now().date() - timedelta(days=KEEP_DAYS - 1)).isoformat()
        for day in [d for d in self.days if d < cutoff]:
            del self.days[day]

    @callback
    def add(self, counts: dict[str, int], labels: dict[str, str] | None = None) -> int:
        """Add counts to today; return how many keys were taken."""
        if not self.enabled:
            return 0
        day = self._today()
        if self.since is None:
            self.since = day
        bucket = self.days.setdefault(day, {})
        taken = 0
        for key, n in counts.items():
            key = str(key)[:MAX_KEY_LEN]
            n = int(n)
            if n <= 0 or (key not in bucket and len(bucket) >= MAX_KEYS_DAY):
                continue
            bucket[key] = min(bucket.get(key, 0) + min(n, MAX_ADD), 10**9)
            taken += 1
        for key, text in (labels or {}).items():
            text = " ".join(str(text).split())[:MAX_LABEL_LEN]
            if text and (key in self.labels or len(self.labels) < MAX_LABELS):
                self.labels[str(key)[:MAX_KEY_LEN]] = text
        self._prune()
        self._save()
        return taken

    def info(self, days: int = 30) -> dict[str, Any]:
        """Return the counters of the last days (summed) and the total per day."""
        days = max(1, min(int(days), KEEP_DAYS))
        cutoff = (dt_util.now().date() - timedelta(days=days - 1)).isoformat()
        total: dict[str, int] = {}
        per_day: dict[str, int] = {}
        for day, bucket in self.days.items():
            if day < cutoff:
                continue
            per_day[day] = sum(n for k, n in bucket.items() if "|view|" in k)
            for key, n in bucket.items():
                total[key] = total.get(key, 0) + n
        return {
            "enabled": self.enabled,
            "since": self.since,
            "days": days,
            "counts": total,
            "per_day": dict(sorted(per_day.items())),
            "labels": self.labels,
        }

    @callback
    def set_enabled(self, on: bool) -> None:
        """Switch counting on or off (what was counted stays)."""
        self.enabled = bool(on)
        self._save()

    @callback
    def clear(self) -> None:
        """Delete all counters."""
        self.days = {}
        self.labels = {}
        self.since = None
        self._save()
