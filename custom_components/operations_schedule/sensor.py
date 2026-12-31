"""Schedule snapshot and current-mode sensors."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .config import NOT_SELECTED, DeviceConfig
from .coordinator import ScheduleCoordinator, ScheduleRuntime
from .plan import slot_key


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
