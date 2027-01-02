"""Test the numeric snapshots of schedule columns."""

import logging
from datetime import timedelta

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed
from test_configuration import DOMAIN, schedule
from test_updates import call, patch

SENSOR = "sensor.osp_snapshot_car"
SOLAR = "sensor.osp_snapshot_solar"
BUTTON = "button.operations_schedule_household_take_snapshot"


def _config():
    config = schedule()
    config["snapshots"] = [
        {"id": "car", "name": "OSP Snapshot Car", "device": "car",
         "template": "{{ state_attr('sensor.car_source', 'data') }}"},
        {"id": "solar", "name": "OSP Snapshot Solar",
         "template": "{{ state_attr('sensor.solar_source', 'data') | to_json }}"},
    ]
    return config


def _source(hass, name, start, values, minutes=30, **extra):
    data = {"start": start, "resolution_minutes": minutes, "values": values, **extra}
    hass.states.async_set(f"sensor.{name}_source", "ok", {"data": data})


async def _tick(hass, freezer, when):
    freezer.move_to(when)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(milliseconds=600))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
async def entry(hass, freezer):
    """Create a schedule with two snapshots at 23:00 in Berlin."""
    freezer.move_to("2026-12-29T22:00:00Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [_config()]}})
    await hass.async_block_till_done()
    return hass.config_entries.async_entries(DOMAIN)[0]


async def _press(hass):
    await hass.services.async_call("button", "press", {"entity_id": BUTTON}, blocking=True)


async def test_button_takes_snapshots(hass, entry) -> None:
    """Store times, numbers, unit and planned modes of the days of the plan."""
    assert hass.states.get(SENSOR).state == "unknown"
    await call(hass, patch("2026-12-29T22:30:00Z"))
    _source(hass, "car", "2026-12-29T00:00:00+01:00",
            [1, "2.5", {"value": "3", "style": "x"}, None] * 40, unit="%")
    _source(hass, "solar", "2026-12-28T23:00:00Z", [0.5] * 500, minutes=15)
    await _press(hass)
    state = hass.states.get(SENSOR)
    assert state.state == "2026-12-29T22:00:00+00:00"
    assert (state.attributes["unit"], state.attributes["reason"]) == ("%", "manual")
    data = state.attributes["data"]
    assert len(data) == 144
    assert [row["value"] for row in data[:4]] == [1, 2.5, 3, None]
    assert data[0] == {"timestamp": "2026-12-29T00:00:00+01:00", "value": 1, "mode": None}
    assert [row["timestamp"] for row in data if row["mode"]] == ["2026-12-29T23:30:00+01:00"]
    solar = hass.states.get(SOLAR).attributes
    assert len(solar["data"]) == 288
    assert solar["data"][-1] == {"timestamp": "2026-12-31T23:45:00+01:00", "value": 0.5}
    assert solar["unit"] is None


async def test_failed_column_keeps_its_snapshot(hass, entry) -> None:
    """Report unusable data and still update the other column."""
    _source(hass, "car", "2026-12-28T23:00:00Z", [1] * 144)
    _source(hass, "solar", "2026-12-28T23:00:00Z", [1] * 144)
    await _press(hass)
    for source, message in (
        (("2026-12-28T23:00:00Z", ["82 %"] * 144), "'82 %' is not a number"),
        (("2026-12-27T23:00:00Z", [2] * 144), "does not start with the first day"),
        (("2026-12-28T23:00:00Z", [None] * 144), "contains no values"),
        (("2026-12-28T23:00:00Z", []), "start and values"),
    ):
        _source(hass, "car", *source)
        _source(hass, "solar", "2026-12-28T23:00:00Z", [2] * 144)
        with pytest.raises(HomeAssistantError, match=message) as error:
            await _press(hass)
        assert "solar" not in str(error.value)
    assert hass.states.get(SENSOR).attributes["data"][0]["value"] == 1
    assert hass.states.get(SOLAR).attributes["data"][0]["value"] == 2


async def test_daily_snapshot_waits_for_the_new_day(hass, entry, freezer, caplog) -> None:
    """Take one daily snapshot after midnight, as soon as the data belongs to the new day."""
    old = "2026-12-28T23:00:00Z"
    _source(hass, "car", old, [1] * 144)
    _source(hass, "solar", old, [1] * 144)
    await _tick(hass, freezer, "2026-12-29T22:10:30Z")
    # Nothing was taken today, for example because the integration is new.
    assert hass.states.get(SENSOR).attributes["reason"] == "daily"
    first = hass.states.get(SENSOR).state

    _source(hass, "solar", "2026-12-29T23:00:00Z", [2] * 144)
    await _tick(hass, freezer, "2026-12-29T23:05:30Z")
    assert hass.states.get(SOLAR).state == first
    await _tick(hass, freezer, "2026-12-29T23:06:30Z")
    assert hass.states.get(SOLAR).state == "2026-12-29T23:06:30+00:00"
    assert hass.states.get(SENSOR).state == first

    caplog.set_level(logging.WARNING)
    for minute in range(7, 20):
        await _tick(hass, freezer, f"2026-12-29T23:{minute:02}:30Z")
    assert caplog.text.count("Daily snapshot car of schedule household") == 1
    _source(hass, "car", "2026-12-29T23:00:00Z", [3] * 144)
    await _tick(hass, freezer, "2026-12-29T23:20:30Z")
    assert hass.states.get(SENSOR).state == "2026-12-29T23:20:30+00:00"
    _source(hass, "car", "2026-12-29T23:00:00Z", [4] * 144)
    await _tick(hass, freezer, "2026-12-29T23:21:30Z")
    assert hass.states.get(SENSOR).attributes["data"][0]["value"] == 3


async def test_snapshot_survives_a_reload(hass, entry, freezer) -> None:
    """Restore the snapshot and do not repeat the daily one."""
    _source(hass, "car", "2026-12-28T23:00:00Z", [1] * 144)
    _source(hass, "solar", "2026-12-28T23:00:00Z", [1] * 144)
    await _tick(hass, freezer, "2026-12-29T22:10:30Z")
    before = hass.states.get(SENSOR)
    assert await hass.config_entries.async_unload(entry.entry_id)
    from custom_components.operations_schedule.config import validate_domain

    hass.data[f"{DOMAIN}_startup_config"] = validate_domain({"schedules": [_config()]})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _tick(hass, freezer, "2026-12-29T22:11:30Z")
    assert hass.states.get(SENSOR).state == before.state
    assert hass.states.get(SENSOR).attributes == before.attributes


async def test_configuration(hass, hass_storage) -> None:
    """Create nothing without snapshots and reject unknown devices."""
    from custom_components.operations_schedule.config import validate_domain

    config = _config()
    config["snapshots"][0]["device"] = "boat"
    with pytest.raises(Exception, match="Unknown snapshot device: boat"):
        validate_domain({"schedules": [config]})
    config["snapshots"][0] = config["snapshots"][1]
    with pytest.raises(Exception, match="Duplicate snapshot ID"):
        validate_domain({"schedules": [config]})
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert hass.states.get(BUTTON) is None


async def test_timer_stops_with_home_assistant(hass, entry, freezer) -> None:
    """Take no snapshot while Home Assistant is stopping, and still unload cleanly."""
    _source(hass, "car", "2026-12-28T23:00:00Z", [1] * 144)
    _source(hass, "solar", "2026-12-28T23:00:00Z", [1] * 144)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    await _tick(hass, freezer, "2026-12-29T22:10:30Z")
    assert hass.states.get(SENSOR).state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_configured_snapshot_time(hass, freezer) -> None:
    """Take the daily snapshot at the configured local time."""
    freezer.move_to("2026-12-29T10:00:00Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = {**_config(), "snapshot_time": "18:30"}
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    _source(hass, "car", "2026-12-28T23:00:00Z", [1] * 144)
    _source(hass, "solar", "2026-12-28T23:00:00Z", [1] * 144)
    await _tick(hass, freezer, "2026-12-29T17:29:30Z")
    assert hass.states.get(SENSOR).state == "unknown"
    await _tick(hass, freezer, "2026-12-29T17:30:30Z")
    assert hass.states.get(SENSOR).state == "2026-12-29T17:30:30+00:00"
