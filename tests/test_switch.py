"""Test the switches for the behavior of the card."""

import pytest
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import mock_restore_cache
from test_configuration import DOMAIN, schedule

SWITCH = "switch.operations_schedule_household_first_tap_needs_long"


async def _setup(hass):
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()


async def test_switch_is_on_by_default_and_can_be_changed(hass) -> None:
    """Expose one switch for each schedule that the card can identify."""
    await _setup(hass)
    state = hass.states.get(SWITCH)
    assert state is not None, hass.states.async_entity_ids()
    assert state.state == "on"
    assert state.attributes["schedule_id"] == "household"
    assert state.attributes["card_setting"] == "first_tap_needs_long"
    assert er.async_get(hass).async_get(SWITCH).unique_id == "schedule:household:first_tap_needs_long"
    for action in ("off", "on"):
        await hass.services.async_call(
            "switch", f"turn_{action}", {"entity_id": SWITCH}, blocking=True
        )
        assert hass.states.get(SWITCH).state == action


@pytest.mark.parametrize(
    ("stored", "expected"), [("off", "off"), ("on", "on"), ("unavailable", "on")]
)
async def test_switch_restores_its_position(hass, stored, expected) -> None:
    """Keep the position across restarts and stay locked if it is unknown."""
    mock_restore_cache(hass, [State(SWITCH, stored)])
    await _setup(hass)
    assert hass.states.get(SWITCH).state == expected


async def test_switch_survives_a_reload(hass) -> None:
    """Unload and reload the switch together with the integration."""
    await _setup(hass)
    await hass.services.async_call("switch", "turn_off", {"entity_id": SWITCH}, blocking=True)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "unavailable"
    hass.data[f"{DOMAIN}_startup_config"] = {"schedules": [schedule()]}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "off"
