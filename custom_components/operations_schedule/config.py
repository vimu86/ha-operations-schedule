"""Validate and normalize Operations Schedule configuration."""

from dataclasses import dataclass
from datetime import time
from typing import Any

import probatio
from homeassistant.const import MAX_LENGTH_STATE_STATE, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.template import Template

NOT_SELECTED = "not_selected"
# Leaves time after midnight for the forecasts to move to the new day.
DEFAULT_SNAPSHOT_TIME = time(0, 6)
RESERVED_MODE_IDS = frozenset({NOT_SELECTED, STATE_UNKNOWN, STATE_UNAVAILABLE})


@dataclass(frozen=True, slots=True)
class ModeConfig:
    """A stable mode identifier and its display name."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class DeviceConfig:
    """An independently scheduled device column."""

    id: str
    name: str
    modes: tuple[ModeConfig, ...]


@dataclass(frozen=True, slots=True)
class ScheduleConfig:
    """The normalized, plan-defining configuration for a schedule."""

    id: str
    name: str
    resolution_minutes: int
    days: int
    devices: tuple[DeviceConfig, ...]


@dataclass(frozen=True, slots=True)
class SnapshotConfig:
    """A column of which numeric copies are kept."""

    id: str
    name: str
    template: Template
    device: str | None
    daily_time: time


def _id(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise probatio.Invalid("ID must be a non-empty string")
    return cv.slug(value)


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise probatio.Invalid("Name must be a non-empty string")
    return str(value)


def _resolution(value: Any) -> int:
    if type(value) is not int or value not in (15, 30, 60):
        raise probatio.Invalid("resolution_minutes must be 15, 30, or 60")
    return value


def _days(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 5:
        raise probatio.Invalid("days must be an integer from 1 to 5")
    return value


MODE_SCHEMA = probatio.Schema(
    {probatio.Required("id"): _id, probatio.Required("name"): _name}
)
DEVICE_SCHEMA = probatio.Schema(
    {
        probatio.Required("id"): _id,
        probatio.Required("name"): _name,
        probatio.Required("modes"): [MODE_SCHEMA],
    }
)
SNAPSHOT_SCHEMA = probatio.Schema(
    {
        probatio.Required("id"): _id,
        probatio.Required("name"): _name,
        probatio.Required("template"): cv.template,
        probatio.Optional("device"): _id,
    }
)
SCHEDULE_SCHEMA = probatio.Schema(
    {
        probatio.Required("id"): _id,
        probatio.Required("name"): _name,
        probatio.Required("resolution_minutes"): _resolution,
        probatio.Required("days"): _days,
        probatio.Required("devices"): [DEVICE_SCHEMA],
        probatio.Optional("snapshots"): [SNAPSHOT_SCHEMA],
        probatio.Optional("snapshot_time"): cv.time,
    }
)


def _schedule(value: Any) -> dict[str, Any]:
    if isinstance(value, dict) and "display_templates" in value:
        raise probatio.Invalid(
            "Schedule display_templates were removed; move templates to card columns"
        )
    return SCHEDULE_SCHEMA(value)


DOMAIN_SCHEMA = probatio.Schema({probatio.Optional("schedules"): [_schedule]})


def _unique_ids(items: list[dict[str, Any]], label: str) -> None:
    seen: set[str] = set()
    for item in items:
        item_id = item["id"]
        if item_id in seen:
            raise probatio.Invalid(f"Duplicate {label} ID: {item_id}")
        seen.add(item_id)


def validate_domain(value: Any) -> dict[str, Any]:
    """Validate schema, limits and identities."""
    data = DOMAIN_SCHEMA(value)
    if "schedules" not in data:
        return data
    schedules = data["schedules"]
    if not schedules:
        raise probatio.Invalid("schedules must contain at least one schedule")
    _unique_ids(schedules, "schedule")
    for schedule in schedules:
        devices = schedule["devices"]
        if not 1 <= len(devices) <= 9:
            raise probatio.Invalid("A schedule must have 1 to 9 devices")
        _unique_ids(devices, "device")
        snapshots = schedule.get("snapshots", [])
        _unique_ids(snapshots, "snapshot")
        device_ids = {device["id"] for device in devices}
        for snapshot in snapshots:
            if snapshot.get("device") not in device_ids | {None}:
                raise probatio.Invalid(f"Unknown snapshot device: {snapshot['device']}")
        for device in devices:
            modes = device["modes"]
            if not 1 <= len(modes) <= 9:
                raise probatio.Invalid("A device must have 1 to 9 modes")
            _unique_ids(modes, "mode")
            mode_ids = {mode["id"] for mode in modes}
            reserved = mode_ids & RESERVED_MODE_IDS
            if reserved:
                raise probatio.Invalid(
                    f"Mode IDs are reserved: {', '.join(sorted(reserved))}"
                )
            if any(len(mode_id) > MAX_LENGTH_STATE_STATE for mode_id in mode_ids):
                raise probatio.Invalid(
                    f"Mode IDs must not exceed {MAX_LENGTH_STATE_STATE} characters"
                )
    return data


def normalize_schedules(data: dict[str, Any]) -> tuple[ScheduleConfig, ...]:
    """Convert validated configuration into immutable, comparable values."""
    return tuple(
        ScheduleConfig(
            id=schedule["id"],
            name=schedule["name"],
            resolution_minutes=schedule["resolution_minutes"],
            days=schedule["days"],
            devices=tuple(
                DeviceConfig(
                    id=device["id"],
                    name=device["name"],
                    modes=tuple(ModeConfig(**mode) for mode in device["modes"]),
                )
                for device in schedule["devices"]
            ),
        )
        for schedule in data.get("schedules", [])
    )


def normalize_snapshots(data: dict[str, Any]) -> dict[str, tuple[SnapshotConfig, ...]]:
    """Return the snapshots of each schedule; they are not part of its plan."""
    return {
        schedule["id"]: tuple(
            SnapshotConfig(
                item["id"], item["name"], item["template"], item.get("device"),
                schedule.get("snapshot_time", DEFAULT_SNAPSHOT_TIME),
            )
            for item in schedule.get("snapshots", [])
        )
        for schedule in data.get("schedules", [])
    }
