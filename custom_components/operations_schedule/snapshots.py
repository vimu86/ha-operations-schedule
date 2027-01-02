"""Keep numeric copies of schedule columns to compare them with what happened."""

import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .config import SnapshotConfig
from .coordinator import ScheduleCoordinator
from .plan import slot_key

_LOGGER = logging.getLogger(__name__)

SNAPSHOTS = "operations_schedule_snapshots"
# Attempts, one per minute, before a missing daily snapshot is reported.
WARN_AFTER = 10


@dataclass(slots=True)
class SnapshotRuntime:
    """One column and its latest snapshot."""

    schedule_id: str
    config: SnapshotConfig
    content: dict[str, Any] | None = None
    daily_date: str | None = None
    failures: int = 0
    listeners: set[Callable[[], None]] = field(default_factory=set)


def _number(value: Any) -> float | int | None:
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            raise ValueError(f"{value!r} is not a number") from None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{value!r} is not a number")
    return value


class SnapshotManager:
    """Take the snapshots of all schedules once a day and on request."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ScheduleCoordinator,
        configs: dict[str, tuple[SnapshotConfig, ...]],
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.items = {
            schedule_id: [SnapshotRuntime(schedule_id, config) for config in snapshots]
            for schedule_id, snapshots in configs.items()
            if snapshots
        }
        self._stores: dict[str, Store[dict[str, Any]]] = {
            schedule_id: Store(hass, 1, f"operations_schedule_snapshots.{schedule_id}", private=True)
            for schedule_id in self.items
        }

    async def async_load(self) -> None:
        """Restore the latest snapshots."""
        for schedule_id, items in self.items.items():
            stored = await self._stores[schedule_id].async_load() or {}
            for item in items:
                if (saved := stored.get(item.config.id)) is not None:
                    item.content = saved["content"]
                    item.daily_date = saved["daily_date"]

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Look for due snapshots every minute, which also catches up after a downtime."""
        timers: list[CALLBACK_TYPE] = []
        if self.items:
            timers.append(async_track_time_change(self.hass, self._async_daily, second=30))

        @callback
        def stop(_: Event | None = None) -> None:
            while timers:
                timers.pop()()

        # Unlike a one-time listener, this one can also be removed after the event.
        remove_listener = self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, stop)

        @callback
        def unload() -> None:
            stop()
            remove_listener()

        return unload

    def _read(self, item: SnapshotRuntime, reason: str) -> dict[str, Any]:
        """Evaluate the template for the days of the current plan."""
        runtime = self.coordinator.schedules[item.schedule_id]
        plan, state = runtime.plan, runtime.state
        if plan is None or state is None:
            raise ValueError("the schedule is unavailable")
        data = item.config.template.async_render()
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                raise ValueError("the template does not return a mapping") from None
        if not isinstance(data, dict):
            raise ValueError("the template does not return a mapping")  # noqa: TRY004
        start = dt_util.parse_datetime(str(data.get("start")))
        minutes, values = data.get("resolution_minutes"), data.get("values")
        if start is None or start.tzinfo is None or not isinstance(values, list) or not values:
            raise ValueError("the template does not return start and values")
        if type(minutes) is not int or minutes <= 0:
            raise ValueError("resolution_minutes is not a positive integer")
        first, end = state.days[0].slots[0].start, state.days[-1].slots[-1].end
        if start != first:
            raise ValueError("the data does not start with the first day of the schedule")
        zone = ZoneInfo(state.time_zone)
        selections = plan.selections[item.config.device] if item.config.device else None
        duration = timedelta(minutes=runtime.config.resolution_minutes)
        rows = []
        for index, value in enumerate(values):
            instant = first + timedelta(minutes=minutes * index)
            if instant >= end:
                break
            row = {"timestamp": instant.astimezone(zone).isoformat(), "value": _number(value)}
            if selections is not None:
                slot = first + (instant - first) // duration * duration
                selection = selections.get(slot_key(slot))
                row["mode"] = selection.mode if selection else None
            rows.append(row)
        if all(row["value"] is None for row in rows):
            raise ValueError("the data contains no values")
        return {
            "created": self.coordinator.clock().isoformat(),
            "reason": reason,
            "unit": data.get("unit"),
            "data": rows,
        }

    async def _async_take(
        self, schedule_id: str, items: list[SnapshotRuntime], reason: str
    ) -> dict[str, str]:
        """Take the given snapshots, keep the old ones of failed columns and return errors."""
        errors: dict[str, str] = {}
        taken = []
        for item in items:
            try:
                item.content = self._read(item, reason)
            except (ValueError, TemplateError) as err:
                errors[item.config.id] = str(err)
            else:
                taken.append(item)
        if not taken:
            return errors
        if reason == "daily":
            for item in taken:
                item.daily_date = self._today(schedule_id)
        for item in taken:
            for listener in tuple(item.listeners):
                listener()
        await self._stores[schedule_id].async_save(
            {
                item.config.id: {"content": item.content, "daily_date": item.daily_date}
                for item in self.items[schedule_id]
                if item.content is not None
            }
        )
        return errors

    def _today(self, schedule_id: str) -> str | None:
        """Return the first day of the plan, null while it is not the current day."""
        state = self.coordinator.schedules[schedule_id].state
        today = self.coordinator.clock().astimezone(ZoneInfo(self.hass.config.time_zone)).date()
        return str(today) if state is not None and state.days[0].date == today else None

    async def _async_daily(self, _: datetime) -> None:
        now = self.coordinator.clock().astimezone(ZoneInfo(self.hass.config.time_zone))
        for schedule_id, items in self.items.items():
            today = self._today(schedule_id)
            due = [
                item for item in items
                if item.daily_date != str(now.date()) and now.time() >= item.config.daily_time
            ]
            if today is None or not due:
                continue
            errors = await self._async_take(schedule_id, due, "daily")
            for item in due:
                error = errors.get(item.config.id)
                item.failures = item.failures + 1 if error else 0
                if item.failures == WARN_AFTER:
                    _LOGGER.warning(
                        "Daily snapshot %s of schedule %s is not possible yet: %s",
                        item.config.id, schedule_id, error,
                    )

    async def async_take(self, schedule_id: str) -> None:
        """Take all snapshots of a schedule now."""
        errors = await self._async_take(schedule_id, self.items[schedule_id], "manual")
        if errors:
            raise HomeAssistantError(
                f"No snapshot of {', '.join(f'{key} ({text})' for key, text in errors.items())}"
            )
