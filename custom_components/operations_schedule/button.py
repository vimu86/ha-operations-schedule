"""Buttons to save, load and reset the selections of a schedule."""

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import ScheduleCoordinator, ScheduleRuntime
from .saved import SAVE_SLOTS
from .snapshots import SNAPSHOTS, SnapshotManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the buttons of each configured schedule."""
    coordinator: ScheduleCoordinator = entry.runtime_data
    snapshots: SnapshotManager = hass.data[SNAPSHOTS]
    entities: list[ButtonEntity] = []
    for runtime in coordinator.schedules.values():
        entities.extend(SaveButton(coordinator, runtime, slot) for slot in SAVE_SLOTS)
        entities.extend(LoadButton(coordinator, runtime, slot) for slot in SAVE_SLOTS)
        entities.append(ResetButton(coordinator, runtime))
        if runtime.config.id in snapshots.items:
            entities.append(SnapshotButton(coordinator, runtime, snapshots))
    async_add_entities(entities)


class ScheduleButton(ButtonEntity):
    """A button bound to one schedule."""

    _attr_should_poll = False

    def __init__(
        self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime, action: str
    ) -> None:
        self.coordinator = coordinator
        self.runtime = runtime
        self._attr_name = f"Operations Schedule {runtime.config.name} {action}"
        self._attr_unique_id = f"schedule:{runtime.config.id}:{action}"

    async def async_added_to_hass(self) -> None:
        """Follow the availability and the saved slots of the schedule."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_subscribe(self.runtime.config.id, self.async_write_ha_state)
        )

    @property
    def available(self) -> bool:
        """Offer the button only while the schedule has a usable plan."""
        return self.runtime.state is not None and self.runtime.plan is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Identify the schedule, also after the entity was renamed."""
        return {"schedule_id": self.runtime.config.id}


class SlotButton(ScheduleButton):
    """A button for one of the numbered slots."""

    def __init__(
        self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime, action: str, slot: int
    ) -> None:
        super().__init__(coordinator, runtime, f"{action}{slot}")
        self.slot = slot

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show when the slot was last saved; an empty slot has no time."""
        saved = (self.runtime.saved or {}).get(self.slot)
        return {
            **super().extra_state_attributes,
            "slot": self.slot,
            "saved_at": saved.saved_at if saved else None,
        }


class SaveButton(SlotButton):
    """Save all selections, replacing the previous content of the slot."""

    _attr_icon = "mdi:content-save"

    def __init__(
        self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime, slot: int
    ) -> None:
        super().__init__(coordinator, runtime, "save_to_slot", slot)

    async def async_press(self) -> None:
        """Save the selections."""
        await self.coordinator.async_save_slot(self.runtime.config.id, self.slot)


class LoadButton(SlotButton):
    """Replace the selections from now on by the saved ones."""

    _attr_icon = "mdi:folder-open"

    def __init__(
        self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime, slot: int
    ) -> None:
        super().__init__(coordinator, runtime, "load_from_slot", slot)

    async def async_press(self) -> None:
        """Load the selections."""
        await self.coordinator.async_load_slot(self.runtime.config.id, self.slot, self._context)


class ResetButton(ScheduleButton):
    """Remove all selections; the saved slots stay."""

    _attr_icon = "mdi:eraser"

    def __init__(self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime) -> None:
        super().__init__(coordinator, runtime, "reset")

    async def async_press(self) -> None:
        """Clear the schedule."""
        await self.coordinator.async_clear(self.runtime.config.id, self._context)


class SnapshotButton(ScheduleButton):
    """Take the configured column snapshots now."""

    _attr_icon = "mdi:camera"

    def __init__(
        self, coordinator: ScheduleCoordinator, runtime: ScheduleRuntime, snapshots: SnapshotManager
    ) -> None:
        super().__init__(coordinator, runtime, "take_snapshot")
        self.snapshots = snapshots

    async def async_press(self) -> None:
        """Replace the snapshots by new ones."""
        await self.snapshots.async_take(self.runtime.config.id)
