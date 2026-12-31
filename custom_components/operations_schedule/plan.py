"""Persist and reconcile schedule plans without silently replacing bad data."""

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import probatio
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.json import save_json

from .config import ScheduleConfig, normalize_schedules, validate_domain
from .time_model import TimeState, generate_days

_MISSING = object()


class PlanStorageError(Exception):
    """The stored plan cannot be read, validated, or saved."""


class InvalidPlanStorageError(PlanStorageError):
    """The stored plan is readable but invalid."""


@dataclass(frozen=True, slots=True)
class Selection:
    """A selected mode and its origin."""

    mode: str
    source: str


@dataclass(frozen=True, slots=True)
class Plan:
    """A committed plan with sparse selections and a complete horizon."""

    config: ScheduleConfig
    time_zone: str
    revision: int
    slots: tuple[str, ...]
    selections: dict[str, dict[str, Selection]]
    reset_pending: bool = False
    generation: str | None = None

    def snapshot(self) -> dict[str, Any]:
        """Return a compact public snapshot of the committed plan."""
        result: dict[str, Any] = {
            "schedule_id": self.config.id,
            "name": self.config.name,
            "start": self.slots[0],
            "resolution_minutes": self.config.resolution_minutes,
            "time_zone": self.time_zone,
            "revision": self.revision,
            "devices": [
                {
                    "id": device.id,
                    "name": device.name,
                    "modes": [asdict(mode) for mode in device.modes],
                    "slots": [
                        {
                            "mode": selection.mode if selection else None,
                            "source": selection.source if selection else "unset",
                        }
                        for start in self.slots
                        for selection in (self.selections[device.id].get(start),)
                    ],
                }
                for device in self.config.devices
            ],
        }
        if self.generation is not None:
            result["generation"] = self.generation
        return result

    def serialize(self) -> dict[str, Any]:
        """Return the versioned representation written atomically to storage."""
        result: dict[str, Any] = {
            "version": 1,
            "config": asdict(self.config),
            "time_zone": self.time_zone,
            "revision": self.revision,
            "slots": list(self.slots),
            "selections": {
                device: {start: asdict(value) for start, value in selections.items()}
                for device, selections in self.selections.items()
            },
            "reset_pending": self.reset_pending,
        }
        if self.generation is not None:
            result["generation"] = self.generation
        return result


def slot_key(value: datetime) -> str:
    """Format a UTC slot start consistently for storage and clients."""
    return value.isoformat().replace("+00:00", "Z")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate storage key: {key}")
        result[key] = value
    return result


def _read(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file, object_pairs_hook=_unique_object)
    except FileNotFoundError:
        return _MISSING
    except (ValueError, RecursionError, UnicodeDecodeError) as err:
        raise InvalidPlanStorageError(f"Invalid plan storage: {err}") from err
    except OSError as err:
        raise PlanStorageError(f"Cannot read plan storage: {err}") from err


def _write(path: str, data: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save_json(path, data, private=True, atomic_writes=True)
    except (OSError, HomeAssistantError) as err:
        raise PlanStorageError(f"Cannot write plan storage: {err}") from err


class PlanStorage:
    """Use Home Assistant's atomic JSON helper in its storage directory."""

    def __init__(self, hass: HomeAssistant, schedule_id: str) -> None:
        self.hass = hass
        self.schedule_id = schedule_id
        self.path = hass.config.path(".storage", f"operations_schedule.{schedule_id}")

    async def async_load(self) -> Plan | None:
        """Load and validate a plan; malformed files are left untouched."""
        data = await self.hass.async_add_executor_job(_read, self.path)
        if data is _MISSING:
            return None
        try:
            return _validate(data, self.schedule_id)
        except (
            ValueError, TypeError, KeyError, OverflowError, probatio.Invalid, ZoneInfoNotFoundError
        ) as err:
            raise InvalidPlanStorageError(f"Invalid plan storage: {err}") from err

    async def async_save(self, plan: Plan) -> None:
        """Save before the plan becomes visible to consumers."""
        await self.hass.async_add_executor_job(_write, self.path, plan.serialize())


def _validate(data: Any, schedule_id: str) -> Plan:
    required = {"version", "config", "time_zone", "revision", "slots", "selections"}
    if not isinstance(data, dict) or not required <= set(data) or set(data) - required - {
        "reset_pending", "generation"
    } or type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Invalid storage envelope or version")
    pending = data.get("reset_pending", False)
    if type(pending) is not bool:
        raise ValueError("Invalid reset marker")
    generation = data.get("generation")
    if generation is not None and (
        not isinstance(generation, str)
        or len(generation) != 32
        or any(c not in "0123456789abcdef" for c in generation)
    ):
        raise ValueError("Invalid generation")
    (config,) = normalize_schedules(validate_domain({"schedules": [data["config"]]}))
    if config.id != schedule_id:
        raise ValueError("Stored schedule ID does not match")
    zone = ZoneInfo(data["time_zone"])
    revision = data["revision"]
    if type(revision) is not int or revision < 0:
        raise ValueError("Invalid revision")
    slots = data["slots"]
    if not isinstance(slots, list) or not slots or not all(isinstance(s, str) for s in slots):
        raise ValueError("Invalid slot list")
    first = datetime.fromisoformat(slots[0])
    if first.tzinfo is None:
        raise ValueError("Slot timestamp has no offset")
    days = generate_days(first.astimezone(zone).date(), config.days, config.resolution_minutes, zone)
    expected = tuple(slot_key(slot.start) for day in days for slot in day.slots)
    if tuple(slots) != expected:
        raise ValueError("Stored slots do not match the stored horizon")
    raw_selections = data["selections"]
    if not isinstance(raw_selections, dict) or set(raw_selections) != {
        device.id for device in config.devices
    }:
        raise ValueError("Stored devices do not match configuration")
    selections: dict[str, dict[str, Selection]] = {}
    for device in config.devices:
        entries = raw_selections[device.id]
        if not isinstance(entries, dict):
            raise ValueError("Invalid device selections")  # noqa: TRY004
        allowed = {mode.id for mode in device.modes}
        selections[device.id] = {}
        for start, choice in entries.items():
            if start not in expected or not isinstance(choice, dict) or set(choice) != {
                "mode", "source"
            }:
                raise ValueError("Invalid selection")
            if choice["mode"] not in allowed or choice["source"] not in {"manual", "algorithm"}:
                raise ValueError("Invalid mode or selection origin")
            selections[device.id][start] = Selection(**choice)
    if pending and any(selections.values()):
        raise ValueError("Pending reset contains selections")
    return Plan(config, zone.key, revision, expected, selections, pending, generation)


def same_grid(plan: Plan, config: ScheduleConfig, time_zone: str) -> bool:
    """Return whether slot starts keep their meaning under the given settings."""
    return (
        plan.time_zone == time_zone
        and plan.config.resolution_minutes == config.resolution_minutes
    )


def reconcile_plan(config: ScheduleConfig, state: TimeState, old: Plan | None) -> Plan:
    """Keep selections whose device, mode and slot still exist on an unchanged grid."""
    slots = tuple(slot_key(slot.start) for day in state.days for slot in day.slots)
    if (
        old is not None
        and not old.reset_pending
        and same_grid(old, config, state.time_zone)
    ):
        if old.config == config and old.slots == slots:
            return old
        slot_set = set(slots)
        selections = {}
        for device in config.devices:
            modes = {mode.id for mode in device.modes}
            selections[device.id] = {
                start: selection
                for start, selection in old.selections.get(device.id, {}).items()
                if start in slot_set and selection.mode in modes
            }
    else:
        selections = {device.id: {} for device in config.devices}
    return Plan(
        config, state.time_zone, 0 if old is None else old.revision + 1, slots, selections,
        generation=None if old is None else old.generation,
    )


def pending_reset(plan: Plan) -> Plan:
    """Durably clear choices if a changed configuration cannot build a horizon."""
    return Plan(
        plan.config,
        plan.time_zone,
        plan.revision + 1,
        plan.slots,
        {device.id: {} for device in plan.config.devices},
        True,
        plan.generation,
    )
