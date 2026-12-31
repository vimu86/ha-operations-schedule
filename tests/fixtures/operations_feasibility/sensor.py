"""Test-only sensors for the YAML setup spike."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import MATCH_ALL


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Create test sensors for the configured schedules and optional snapshot."""
    entities: list[SensorEntity] = [
        FixtureSensor(schedule) for schedule in discovery_info["schedules"]
    ]
    if discovery_info["snapshot"]:
        entities.append(FixtureSnapshot())
    async_add_entities(entities)


class FixtureSensor(SensorEntity):
    """A static sensor identifying its schedule and device."""

    _attr_native_value = "not_selected"

    def __init__(self, schedule):
        """Set the independent schedule's identity."""
        self._attr_name = f"Feasibility {schedule['id']} {schedule['device']}"
        self._attr_unique_id = f"{schedule['id']}_{schedule['device']}"
        self._attr_extra_state_attributes = {"schedule_id": schedule["id"]}


class FixtureSnapshot(SensorEntity):
    """A small test snapshot that excludes its attributes from Recorder."""

    _attr_name = "Feasibility snapshot"
    _attr_unique_id = "snapshot"
    _attr_native_value = "ready"
    _attr_extra_state_attributes = {
        "revision": 7,
        "devices": [{"device": "car", "slots": [{"mode": "charging"}]}],
    }
    _unrecorded_attributes = frozenset({MATCH_ALL})
