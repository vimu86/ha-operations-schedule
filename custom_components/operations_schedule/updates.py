"""Validate and apply schedule update requests."""

from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .plan import Plan, Selection, slot_key
from .time_model import Slot, TimeState, parse_timestamp

Update = tuple[str, Slot, str | None]


def validate_changes(
    plan: Plan, state: TimeState, source: str, changes: list[Any]
) -> list[Update]:
    """Validate a whole patch or complete algorithm plan before applying it."""
    devices = {device.id: device for device in plan.config.devices}
    slots = {slot.start: slot for day in state.days for slot in day.slots}
    zone = ZoneInfo(state.time_zone)
    if not changes or len(changes) > len(devices):
        raise ValueError("changes must contain one or more distinct configured devices")
    seen_devices: set[str] = set()
    updates: list[Update] = []
    for group in changes:
        if not isinstance(group, dict) or set(group) != {"id", "slots"}:
            raise ValueError("Each device group must contain only id and slots")
        device_id = group["id"]
        if not isinstance(device_id, str) or device_id not in devices:
            raise ValueError("Unknown device ID")
        if device_id in seen_devices:
            raise ValueError(f"Duplicate device: {device_id}")
        seen_devices.add(device_id)
        entries = group["slots"]
        if not isinstance(entries, list) or not entries or len(entries) > len(slots):
            raise ValueError(f"Invalid slot count for device {device_id}")
        seen_slots: set[datetime] = set()
        allowed = {mode.id for mode in devices[device_id].modes}
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"start", "mode"}:
                raise ValueError("Each slot must contain only start and mode")
            instant = parse_timestamp(entry["start"], zone)
            if instant not in slots:
                raise ValueError("Timestamp is not a slot start in the current horizon")
            if instant in seen_slots:
                raise ValueError(f"Duplicate slot for device {device_id}")
            seen_slots.add(instant)
            mode = entry["mode"]
            if mode is not None and (not isinstance(mode, str) or mode not in allowed):
                raise ValueError(f"Unknown mode for device {device_id}")
            updates.append((device_id, slots[instant], mode))
        if source == "algorithm" and len(seen_slots) != len(slots):
            raise ValueError(f"Algorithm plan must include every slot for device {device_id}")
    if source == "algorithm" and seen_devices != set(devices):
        raise ValueError("Algorithm plan must include every device")
    return updates


def apply_changes(
    plan: Plan, source: str, updates: list[Update], now: datetime
) -> tuple[Plan, list[dict[str, str]], list[Slot]]:
    """Apply validated changes without mutating the committed plan."""
    selections = {device: entries.copy() for device, entries in plan.selections.items()}
    skipped: list[dict[str, str]] = []
    changed: list[Slot] = []
    for device_id, slot, mode in updates:
        start = slot_key(slot.start)
        old = plan.selections[device_id].get(start)
        old_mode = old.mode if old else None
        if source == "algorithm":
            past = slot.end <= now
            manual = old is not None and old.source == "manual"
            if past or manual:
                reason = "past" if past else "manual"
                if mode != old_mode:
                    skipped.append({"id": device_id, "start": start, "reason": reason})
                continue
        new = Selection(mode, source) if mode is not None else None
        if new == old:
            continue
        if new is None:
            selections[device_id].pop(start, None)
        else:
            selections[device_id][start] = new
        changed.append(slot)
    if not changed:
        return plan, skipped, changed
    return replace(plan, revision=plan.revision + 1, selections=selections), skipped, changed
