"""Exercise local-day slots and timestamp matching."""

from datetime import date, datetime, timedelta, timezone
from importlib import import_module
from zoneinfo import ZoneInfo

import pytest

from homeassistant.const import EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_fire_time_changed

from test_configuration import DOMAIN, schedule

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
async def modules(hass: HomeAssistant):
    """Load the time model from the isolated custom integration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()
    return (
        import_module("custom_components.operations_schedule.config"),
        import_module("custom_components.operations_schedule.time_model"),
    )


@pytest.mark.parametrize(
    ("day", "resolution", "count"),
    [
        (date(2026, 12, 29), 60, 24),
        (date(2026, 12, 29), 30, 48),
        (date(2026, 12, 29), 15, 96),
        (date(2026, 3, 29), 60, 23),
        (date(2026, 3, 29), 30, 46),
        (date(2026, 3, 29), 15, 92),
        (date(2026, 10, 25), 60, 25),
        (date(2026, 10, 25), 30, 50),
        (date(2026, 10, 25), 15, 100),
    ],
)
async def test_local_day_slots(modules, day, resolution, count) -> None:
    """Generate contiguous real-duration slots across normal and DST days."""
    _, time_model = modules
    (result,) = time_model.generate_days(day, 1, resolution, BERLIN)
    assert result.date == day
    assert len(result.slots) == count
    assert all(slot.end - slot.start == timedelta(minutes=resolution) for slot in result.slots)
    assert all(a.end == b.start for a, b in zip(result.slots, result.slots[1:]))
    assert all(slot.start.astimezone(BERLIN).date() == day for slot in result.slots)
    labels = [slot.label for slot in result.slots]
    if day.month == 3:
        assert not any(label.startswith("02:") for label in labels)
    elif day.month == 10:
        assert any(label.startswith("02:00 +02:00") for label in labels)
        assert any(label.startswith("02:00 +01:00") for label in labels)


async def test_unusual_transitions_are_handled_or_rejected(modules) -> None:
    """Handle a half-hour DST change and midnight gap without partial slots."""
    _, time_model = modules
    lord_howe = ZoneInfo("Australia/Lord_Howe")
    (day,) = time_model.generate_days(date(2026, 10, 4), 1, 15, lord_howe)
    assert len(day.slots) == 94
    with pytest.raises(ValueError, match="cannot be divided"):
        time_model.generate_days(date(2026, 10, 4), 1, 60, lord_howe)
    (midnight_gap,) = time_model.generate_days(
        date(2018, 11, 4), 1, 60, ZoneInfo("America/Sao_Paulo")
    )
    assert len(midnight_gap.slots) == 23
    assert midnight_gap.slots[0].label == "01:00"
    with pytest.raises(ValueError, match="no supported start"):
        time_model.generate_days(date(2011, 12, 30), 1, 60, ZoneInfo("Pacific/Apia"))


@pytest.mark.parametrize(
    ("first_day", "expected_slots"),
    [(date(2026, 12, 29), 480), (date(2026, 10, 25), 484)],
    ids=["ordinary", "fall-dst"],
)
async def test_five_day_horizon_has_distinct_slots(modules, first_day, expected_slots) -> None:
    """Keep every 15-minute slot distinct across a maximum five-day horizon."""
    _, time_model = modules
    days = time_model.generate_days(first_day, 5, 15, BERLIN)
    slots = [slot for day in days for slot in day.slots]
    assert len(slots) == expected_slots
    assert len({slot.start for slot in slots}) == expected_slots
    assert all(a.end == b.start for a, b in zip(slots, slots[1:]))


async def test_timestamp_formats_match_same_slot(modules) -> None:
    """Match Unix seconds, offset ISO and local timestamps to one exact slot."""
    config, time_model = modules
    (settings,) = config.normalize_schedules(
        config.validate_domain({"schedules": [schedule()]})
    )
    state = time_model.TimeModel(settings).reconcile(
        datetime(2026, 12, 29, 14, 30, tzinfo=UTC), BERLIN
    )
    instant = datetime(2026, 12, 29, 14, 0, tzinfo=UTC)
    slot = state.match(int(instant.timestamp()))
    assert state.match(instant.timestamp()) == slot
    assert state.match("2026-12-29T15:00:00+01:00") == slot
    assert state.match("2026-12-29T15:00:00+01") == slot
    assert state.match("20261229T150000+0100") == slot
    assert state.match("2026-W53-2T15:00+01") == slot
    assert state.match("2026-12-29 15:00") == slot
    assert state.match("2026-12-29T14:00:00Z") == slot
    assert state.match("2026-12-29T14:00:00.000000000Z") == slot
    assert state.match("2026-12-29T15:59:00+01:59") == slot
    assert state.match("2026-12-29T12:01:00-01:59") == slot
    assert time_model.parse_timestamp(instant.timestamp() + 0.25, BERLIN) == (
        instant + timedelta(milliseconds=250)
    )
    assert time_model.parse_timestamp("2026-12-29T14:00:00.000001000Z", BERLIN) == (
        instant + timedelta(microseconds=1)
    )
    assert slot.start == instant


async def test_repeated_local_time_requires_offset(modules) -> None:
    """Reject ambiguous local times but distinguish the two offset-bearing instants."""
    config, time_model = modules
    (settings,) = config.normalize_schedules(
        config.validate_domain({"schedules": [schedule()]})
    )
    state = time_model.TimeModel(settings).reconcile(
        datetime(2026, 10, 25, 0, 0, tzinfo=UTC), BERLIN
    )
    with pytest.raises(ValueError, match="ambiguous"):
        state.match("2026-10-25 02:30")
    early = state.match("2026-10-25T02:30:00+02:00")
    late = state.match("2026-10-25T02:30:00+01:00")
    assert early.start + timedelta(hours=1) == late.start
    assert early.label != late.label


@pytest.mark.parametrize(
    ("value", "message"),
    [
        pytest.param("2026-03-29 02:30", "does not exist", id="nonexistent-local"),
        pytest.param("2026-03-29T02:30:00", "offset", id="offset-missing"),
        pytest.param("2026-13-01 12:00", "Invalid local", id="invalid-local"),
        pytest.param("2026-03-29T12:00:00+99:00", "Invalid offset", id="invalid-offset"),
        pytest.param("2026-12-29T15:00:00+00:60", "Invalid offset", id="offset-minute-extended"),
        pytest.param("2026-12-29T13:00:00-0060", "Invalid offset", id="offset-minute-basic"),
        pytest.param("0001-01-01T00:00:00+14:00", "Invalid offset", id="iso-out-of-range"),
        pytest.param("0001-01-01 00:00", "out of range", id="local-out-of-range"),
        pytest.param(True, "boolean", id="boolean"),
        pytest.param(float("inf"), "finite", id="infinite-unix"),
        pytest.param(10**1000, "out of range", id="out-of-range-unix"),
    ],
)
async def test_invalid_timestamps_are_rejected(modules, value, message) -> None:
    """Reject malformed or nonexistent timestamps explicitly."""
    _, time_model = modules
    with pytest.raises(ValueError, match=message):
        time_model.parse_timestamp(value, BERLIN)


async def test_misaligned_or_out_of_range_slot_is_rejected(modules) -> None:
    """Reject valid instants that do not exactly match a slot in the horizon."""
    config, time_model = modules
    (settings,) = config.normalize_schedules(
        config.validate_domain({"schedules": [schedule()]})
    )
    state = time_model.TimeModel(settings).reconcile(
        datetime(2026, 12, 29, 12, 0, tzinfo=UTC), BERLIN
    )
    with pytest.raises(ValueError, match="not a slot start"):
        state.match("2026-12-29T12:01:00Z")
    with pytest.raises(ValueError, match="not a slot start"):
        state.match("2026-12-29T12:00:00.000001Z")
    with pytest.raises(ValueError, match="not a slot start"):
        state.match("2027-01-03T12:00:00Z")


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(1798552800.0000002, id="unix-after-boundary"),
        pytest.param(1798552799.9999998, id="unix-before-boundary"),
        pytest.param("2026-12-29T14:00:00.0000001Z", id="iso-dot"),
        pytest.param("2026-12-29T15:00:00,00000001+01:00", id="iso-comma"),
    ],
)
async def test_submicrosecond_slot_mismatch_is_rejected(modules, value) -> None:
    """Reject timestamps that would round or truncate onto a slot boundary."""
    config, time_model = modules
    (settings,) = config.normalize_schedules(
        config.validate_domain({"schedules": [schedule()]})
    )
    state = time_model.TimeModel(settings).reconcile(
        datetime(2026, 12, 29, 14, 30, tzinfo=UTC), BERLIN
    )
    with pytest.raises(ValueError, match="precision"):
        state.match(value)


async def test_reconcile_boundary_rollover_and_time_zone(modules) -> None:
    """Reconcile current slots after boundaries, missed days and time-zone changes."""
    config, time_model = modules
    (settings,) = config.normalize_schedules(
        config.validate_domain({"schedules": [schedule()]})
    )
    model = time_model.TimeModel(settings)
    before = model.reconcile(datetime(2026, 12, 29, 22, 59, tzinfo=UTC), BERLIN)
    after = model.reconcile(datetime(2026, 12, 29, 23, 0, tzinfo=UTC), BERLIN)
    assert before.days[0].date == date(2026, 12, 29)
    assert after.days[0].date == date(2026, 12, 30)
    assert before.days[1].slots == after.days[0].slots
    assert after.current_slot.start == datetime(2026, 12, 29, 23, 0, tzinfo=UTC)
    missed = model.reconcile(datetime(2027, 1, 2, 12, 0, tzinfo=UTC), BERLIN)
    assert missed.days[0].date == date(2027, 1, 2)
    changed = model.reconcile(datetime(2027, 1, 2, 12, 0, tzinfo=UTC), ZoneInfo("UTC"))
    assert changed.time_zone == "UTC"
    assert changed.days[0].slots[0].start != missed.days[0].slots[0].start
    rewound = model.reconcile(datetime(2026, 12, 29, 22, 59, tzinfo=UTC), BERLIN)
    assert rewound.days[0].date == date(2026, 12, 29)
    assert rewound.current_slot == before.current_slot


async def test_home_assistant_boundary_and_time_zone(
    hass: HomeAssistant, freezer
) -> None:
    """Refresh configured time models at a slot boundary and a time-zone change."""
    freezer.move_to("2026-12-29T11:29:30Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}}
    )
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    assert runtime.state.current_slot.start == datetime(2026, 12, 29, 11, 0, tzinfo=UTC)
    freezer.move_to("2026-12-29T11:30:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 29, 11, 30, tzinfo=UTC))
    await hass.async_block_till_done()
    assert runtime.state.current_slot.start == datetime(2026, 12, 29, 11, 30, tzinfo=UTC)
    await hass.config.async_set_time_zone("UTC")
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {"time_zone": "UTC"})
    await hass.async_block_till_done()
    assert runtime.state.time_zone == "UTC"


async def test_coordinator_uses_injected_clock(modules, hass: HomeAssistant) -> None:
    """Reconcile against an injected clock independently of the system time."""
    config, _ = modules
    coordinator_module = import_module("custom_components.operations_schedule.coordinator")
    (settings,) = config.normalize_schedules(
        config.validate_domain({"schedules": [schedule()]})
    )
    now = [datetime(2026, 12, 29, 11, 29, tzinfo=UTC)]
    coordinator = coordinator_module.ScheduleCoordinator(hass, (settings,), lambda: now[0])
    await coordinator.async_reconcile()
    runtime = coordinator.schedules["household"]
    assert runtime.state.current_slot.start == datetime(2026, 12, 29, 11, 0, tzinfo=UTC)
    now[0] = datetime(2026, 12, 29, 11, 30, tzinfo=UTC)
    await coordinator.async_reconcile()
    assert runtime.state.current_slot.start == now[0]


async def test_home_assistant_recovers_after_missed_midnight(
    hass: HomeAssistant, freezer
) -> None:
    """Rebuild the live horizon from the actual clock after a missed rollover."""
    freezer.move_to("2026-12-29T22:59:30Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}}
    )
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    assert runtime.state.days[0].date == date(2026, 12, 29)
    freezer.move_to("2027-01-02T12:05:00Z")
    async_fire_time_changed(hass, datetime(2027, 1, 2, 12, 5, tzinfo=UTC))
    await hass.async_block_till_done()
    assert runtime.state.days[0].date == date(2027, 1, 2)
    assert runtime.state.current_slot.start == datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


async def test_unsupported_time_zone_change_reports_and_recovers(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Keep schedules independent and report an unsupported day until it recovers."""
    freezer.move_to("2026-10-04T01:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    half_hour = schedule()
    half_hour.update(days=1, resolution_minutes=30)
    hourly = schedule("hourly")
    hourly.update(days=1, resolution_minutes=60)
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"schedules": [half_hour, hourly]}}
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    await hass.config.async_set_time_zone("Australia/Lord_Howe")
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {"time_zone": "Australia/Lord_Howe"})
    await hass.async_block_till_done()
    assert coordinator.schedules["household"].state is not None
    assert coordinator.schedules["hourly"].state is None
    assert "cannot be divided" in coordinator.schedules["hourly"].error
    assert "Schedule hourly unavailable" in caplog.text
    await hass.config.async_set_time_zone("UTC")
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {"time_zone": "UTC"})
    await hass.async_block_till_done()
    assert coordinator.schedules["hourly"].state is not None
    assert coordinator.schedules["hourly"].error is None


async def test_unsupported_startup_keeps_other_schedules_available(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Report an unsupported initial day, then recover without blocking other schedules."""
    freezer.move_to("2026-10-04T01:00:00Z")
    await hass.config.async_set_time_zone("Australia/Lord_Howe")
    supported = schedule()
    supported.update(days=1, resolution_minutes=30)
    unsupported = schedule("hourly")
    unsupported.update(days=1, resolution_minutes=60)
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"schedules": [supported, unsupported]}}
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    assert coordinator.schedules["household"].state is not None
    assert coordinator.schedules["hourly"].state is None
    assert "cannot be divided" in coordinator.schedules["hourly"].error
    assert "Schedule hourly unavailable" in caplog.text
    freezer.move_to("2026-10-04T13:00:00Z")
    async_fire_time_changed(hass, datetime(2026, 10, 4, 13, 0, tzinfo=UTC))
    await hass.async_block_till_done()
    assert coordinator.schedules["hourly"].state is not None
    assert coordinator.schedules["hourly"].state.days[0].date == date(2026, 10, 5)
    assert coordinator.schedules["hourly"].error is None
