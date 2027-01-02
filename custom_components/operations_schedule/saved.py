"""Save selections in numbered slots and apply them to the current days."""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant

from .plan import (
    _MISSING,
    InvalidPlanStorageError,
    Plan,
    Selection,
    _read,
    _write,
    slot_key,
)
from .time_model import Slot, TimeState

SAVE_SLOTS = (1, 2, 3, 4)


@dataclass(frozen=True, slots=True)
class SavedPlan:
    """Selections by device, day (0 is today) and local start time (HH:MM)."""

    saved_at: str
    resolution_minutes: int
    selections: dict[str, list[dict[str, Selection]]]

    def serialize(self) -> dict[str, Any]:
        """Return the representation written to storage."""
        return {
            "saved_at": self.saved_at,
            "resolution_minutes": self.resolution_minutes,
            "selections": {
                device: [
                    {time: {"mode": item.mode, "source": item.source} for time, item in day.items()}
                    for day in days
                ]
                for device, days in self.selections.items()
            },
        }


def _local_time(slot: Slot) -> str:
    """Drop the UTC offset that labels carry in the repeated hour of a DST change."""
    return slot.label[:5]


def capture(plan: Plan, state: TimeState, now: datetime) -> SavedPlan:
    """Describe all selections independently of the date."""
    selections: dict[str, list[dict[str, Selection]]] = {}
    for device, entries in plan.selections.items():
        selections[device] = []
        for day in state.days:
            times: dict[str, Selection] = {}
            for slot in day.slots:
                if (selection := entries.get(slot_key(slot.start))) is not None:
                    times.setdefault(_local_time(slot), selection)
            selections[device].append(times)
    return SavedPlan(slot_key(now.replace(microsecond=0)), plan.config.resolution_minutes, selections)


def _replace_selections(
    plan: Plan, selections: dict[str, dict[str, Selection]], slots: list[Slot]
) -> tuple[Plan, list[Slot]]:
    """Return the next revision and the slots that differ, or the same plan."""
    changed = [
        slot
        for slot in slots
        if any(
            selections[device].get(slot_key(slot.start)) != entries.get(slot_key(slot.start))
            for device, entries in plan.selections.items()
        )
    ]
    if not changed:
        return plan, changed
    return replace(plan, revision=plan.revision + 1, selections=selections), changed


def restore(
    plan: Plan, state: TimeState, saved: SavedPlan, now: datetime
) -> tuple[Plan, list[Slot]]:
    """Replace the selections of the running and all later slots."""
    if saved.resolution_minutes != plan.config.resolution_minutes:
        raise ValueError(
            f"it was saved with {saved.resolution_minutes}-minute slots, but the schedule "
            f"now uses {plan.config.resolution_minutes}-minute slots"
        )
    slots = [slot for day in state.days for slot in day.slots]
    selections: dict[str, dict[str, Selection]] = {}
    for device in plan.config.devices:
        modes = {mode.id for mode in device.modes}
        saved_days = saved.selections.get(device.id, [])
        entries = selections[device.id] = {}
        for index, day in enumerate(state.days):
            times = saved_days[index] if index < len(saved_days) else {}
            for slot in day.slots:
                start = slot_key(slot.start)
                if slot.end <= now:
                    selection = plan.selections[device.id].get(start)
                else:
                    selection = times.get(_local_time(slot))
                    if selection is not None and selection.mode not in modes:
                        selection = None
                if selection is not None:
                    entries[start] = selection
    return _replace_selections(plan, selections, slots)


def clear(plan: Plan, state: TimeState) -> tuple[Plan, list[Slot]]:
    """Remove every selection, including those of completed slots."""
    slots = [slot for day in state.days for slot in day.slots]
    return _replace_selections(plan, {device: {} for device in plan.selections}, slots)


def _validate(data: Any) -> dict[int, SavedPlan]:
    if not isinstance(data, dict) or set(data) != {"version", "slots"} or data["version"] != 1:
        raise ValueError("Invalid storage envelope or version")
    result = {}
    for key, item in data["slots"].items():
        number = int(key)
        if number not in SAVE_SLOTS or set(item) != {
            "saved_at", "resolution_minutes", "selections"
        } or type(item["resolution_minutes"]) is not int:
            raise ValueError("Invalid saved slot")
        datetime.fromisoformat(item["saved_at"])
        selections = {
            device: [
                {time: Selection(**choice) for time, choice in day.items()} for day in days
            ]
            for device, days in item["selections"].items()
        }
        for choice in (c for days in selections.values() for day in days for c in day.values()):
            if not isinstance(choice.mode, str) or choice.source not in {"manual", "algorithm"}:
                raise ValueError("Invalid saved selection")
        result[number] = SavedPlan(item["saved_at"], item["resolution_minutes"], selections)
    return result


class SavedPlanStorage:
    """Keep the saved slots of one schedule apart from its current plan."""

    def __init__(self, hass: HomeAssistant, schedule_id: str) -> None:
        self.hass = hass
        self.path = hass.config.path(".storage", f"operations_schedule_saved.{schedule_id}")

    async def async_load(self) -> dict[int, SavedPlan]:
        """Load all saved slots; malformed files are left untouched."""
        data = await self.hass.async_add_executor_job(_read, self.path)
        if data is _MISSING:
            return {}
        try:
            return _validate(data)
        except (ValueError, TypeError, KeyError, AttributeError) as err:
            raise InvalidPlanStorageError(f"Invalid saved slots: {err}") from err

    async def async_save(self, slots: dict[int, SavedPlan]) -> None:
        """Write all saved slots atomically."""
        data = {"version": 1, "slots": {str(key): item.serialize() for key, item in slots.items()}}
        await self.hass.async_add_executor_job(_write, self.path, data)
