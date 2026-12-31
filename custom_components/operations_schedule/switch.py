"""Switches for the behavior of the schedule card."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .config import ScheduleConfig
from .coordinator import ScheduleCoordinator

FIRST_TAP_NEEDS_LONG = "first_tap_needs_long"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the card switches of each configured schedule."""
    coordinator: ScheduleCoordinator = entry.runtime_data
    async_add_entities(
        FirstTapNeedsLongSwitch(runtime.config) for runtime in coordinator.schedules.values()
    )


class FirstTapNeedsLongSwitch(SwitchEntity, RestoreEntity):
    """Lock the card on touch screens until a cell is held."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:gesture-tap-hold"
    _attr_is_on = True

    def __init__(self, config: ScheduleConfig) -> None:
        self._attr_name = f"Operations Schedule {config.name} First tap needs long"
        self._attr_unique_id = f"schedule:{config.id}:{FIRST_TAP_NEEDS_LONG}"
        # The card finds the switch by these attributes, so it may be renamed.
        self._attr_extra_state_attributes = {
            "schedule_id": config.id,
            "card_setting": FIRST_TAP_NEEDS_LONG,
        }

    async def async_added_to_hass(self) -> None:
        """Restore the last position; a new switch is on."""
        await super().async_added_to_hass()
        state = await self.async_get_last_state()
        self._attr_is_on = state is None or state.state != STATE_OFF

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Require a long press before taps change modes."""
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Let every tap change a mode."""
        self._attr_is_on = False
        self.async_write_ha_state()
