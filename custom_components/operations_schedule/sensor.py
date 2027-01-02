"""Schedule snapshot and current-mode sensors."""

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .config import NOT_SELECTED, DeviceConfig
from .coordinator import ScheduleCoordinator, ScheduleRuntime
from .plan import slot_key
from .snapshots import SNAPSHOTS, SnapshotManager, SnapshotRuntime


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create sensors for configured schedules."""
    coordinator: ScheduleCoordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for runtime in coordinator.schedules.values():
        entities.append(PlanSensor(coordinator, runtime))
        entities.extend(
            ModeSensor(coordinator, runtime, device) for device in runtime.config.devices
        )
    snapshots: SnapshotManager = hass.data[SNAPSHOTS]
    entities.extend(ColumnSnapshotSensor(item) for items in snapshots.items.values() for item in items)
    async_add_entities(entities)


class ScheduleSensor(SensorEntity):
    """A push-updated sensor bound to one schedule."""

    _attr_should_poll = False

    def __init__(self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime) -> None:
        self.coordinator = coordinator
        self.runtime = runtime

    async def async_added_to_hass(self) -> None:
        """Listen for committed changes while the entity exists."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_subscribe(self.runtime.config.id, self._changed)
        )

    @callback
    def _changed(self) -> None:
        try:
            self.async_write_ha_state()
        except Exception:
            # Bypass a failed entity callback so stale schedule data is not left available.
            state = self.hass.states.get(self.entity_id)
            name = state.attributes.get("friendly_name") if state is not None else None
            attributes = {"friendly_name": name} if isinstance(name, str) else {}
            self.hass.states.async_set(self.entity_id, STATE_UNAVAILABLE, attributes)
            raise

    @property
    def available(self) -> bool:
        """Do not present stale data as a usable plan."""
        return self.runtime.state is not None and self.runtime.plan is not None


class ModeSensor(ScheduleSensor):
    """The currently scheduled mode of one device."""

    def __init__(
        self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime, device: DeviceConfig
    ) -> None:
        super().__init__(coordinator, runtime)
        self.device = device
        self._attr_name = f"Operations Schedule {runtime.config.name} {device.name}"
        self._attr_unique_id = f"schedule:{runtime.config.id}:device:{device.id}"
        self._attr_extra_state_attributes = {
            "schedule_id": runtime.config.id,
            "device_id": device.id,
        }

    @property
    def native_value(self) -> str | None:
        state, plan = self.runtime.state, self.runtime.plan
        if state is None or plan is None:
            return None
        selection = plan.selections[self.device.id].get(slot_key(state.current_slot.start))
        return selection.mode if selection else NOT_SELECTED


class PlanSensor(ScheduleSensor):
    """Expose one coherent schedule snapshot without recording its attributes."""

    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime) -> None:
        super().__init__(coordinator, runtime)
        self._attr_name = f"Operations Schedule {runtime.config.name} Plan"
        self._attr_unique_id = f"schedule:{runtime.config.id}:snapshot"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.runtime.snapshot_ready = True
        self.async_on_remove(self._snapshot_removed)

    @callback
    def _snapshot_removed(self) -> None:
        self.runtime.snapshot_ready = False

    @property
    def native_value(self) -> int | None:
        return self.runtime.plan.revision if self.available and self.runtime.plan is not None else None

    @property
    def extra_state_attributes(self) -> dict | None:
        return self.runtime.plan.snapshot() if self.available and self.runtime.plan is not None else None


class ColumnSnapshotSensor(SensorEntity):
    """The latest numeric copy of one column; the state is the time it was taken."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:camera-timer"

    def __init__(self, item: SnapshotRuntime) -> None:
        self.item = item
        self._attr_name = item.config.name
        self._attr_unique_id = f"schedule:{item.schedule_id}:column_snapshot:{item.config.id}"

    async def async_added_to_hass(self) -> None:
        """Follow new snapshots."""
        await super().async_added_to_hass()
        self.item.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self.item.listeners.discard(self.async_write_ha_state))

    @property
    def native_value(self) -> datetime | None:
        content = self.item.content
        return datetime.fromisoformat(content["created"]) if content else None

    @property
    def extra_state_attributes(self) -> dict:
        content = self.item.content or {}
        return {
            "schedule_id": self.item.schedule_id,
            "snapshot_id": self.item.config.id,
            "reason": content.get("reason"),
            "unit": content.get("unit"),
            "data": content.get("data", []),
        }
