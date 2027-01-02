"""Test the buttons that save, load and reset the selections of a schedule."""

import sys
from copy import deepcopy
from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from test_configuration import DOMAIN, schedule
from test_updates import call, complete, patch

PREFIX = "button.operations_schedule_household_"
SNAPSHOT = "sensor.operations_schedule_household_plan"
EVENT = "operations_schedule_plan_changed"


async def _setup(hass, *schedules):
    settings = {"schedules": list(schedules) or [schedule()]}
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: settings})
    await hass.async_block_till_done()
    return hass.config_entries.async_entries(DOMAIN)[0]


@pytest.fixture
async def entry(hass, freezer):
    """Create one schedule at 12:15 UTC."""
    freezer.move_to("2026-12-29T12:15:00Z")
    await hass.config.async_set_time_zone("UTC")
    return await _setup(hass)


async def _reload(hass, entry, config):
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.data[f"{DOMAIN}_startup_config"] = {"schedules": [config]}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _press(hass, action, prefix=PREFIX):
    await hass.services.async_call(
        "button", "press", {"entity_id": prefix + action}, blocking=True
    )
    await hass.async_block_till_done()


async def _select(hass, *slots, mode="charging"):
    for start in slots:
        data = patch(start, mode)
        snapshot = hass.states.get(SNAPSHOT)
        data["expected_revision"] = int(snapshot.state)
        if "generation" in snapshot.attributes:
            data["expected_generation"] = snapshot.attributes["generation"]
        await call(hass, data)


def _selected(entry, schedule_id="household", device="car"):
    plan = entry.runtime_data.schedules[schedule_id].plan
    return {start: item.mode for start, item in plan.selections[device].items()}


async def test_every_schedule_has_its_own_buttons(hass, freezer) -> None:
    """Create nine identifiable buttons for each schedule."""
    other = schedule("other")
    other["name"] = "Other"
    await _setup(hass, schedule(), other)
    actions = [f"{a}{n}" for a in ("save_to_slot", "load_from_slot") for n in range(1, 5)]
    actions.append("reset")
    registry = er.async_get(hass)
    assert len(hass.states.async_entity_ids("button")) == 18
    for schedule_id in ("household", "other"):
        for action in actions:
            entity_id = f"button.operations_schedule_{schedule_id}_{action}"
            assert registry.async_get(entity_id).unique_id == f"schedule:{schedule_id}:{action}"
            state = hass.states.get(entity_id)
            assert state.attributes["schedule_id"] == schedule_id
            assert state.attributes.get("saved_at") is None


async def test_save_reset_and_load_restore_the_plan(hass, entry) -> None:
    """Restore a saved plan after a reset and announce both changes."""
    events = []
    hass.bus.async_listen(EVENT, events.append)
    slots = ("2026-12-29T12:00:00Z", "2026-12-29T18:00:00Z", "2026-12-31T23:30:00Z")
    await _select(hass, *slots)
    saved = _selected(entry)
    assert len(saved) == 3
    await _press(hass, "save_to_slot1")
    assert hass.states.get(SNAPSHOT).state == "3"
    for action in ("save_to_slot1", "load_from_slot1"):
        assert hass.states.get(PREFIX + action).attributes["saved_at"] == "2026-12-29T12:15:00Z"
    assert hass.states.get(PREFIX + "load_from_slot2").attributes["saved_at"] is None

    events.clear()
    await _press(hass, "reset")
    assert _selected(entry) == {}
    assert hass.states.get("sensor.operations_schedule_household_car").state == "not_selected"
    assert "generation" not in hass.states.get(SNAPSHOT).attributes
    await _press(hass, "load_from_slot1")
    assert _selected(entry) == saved
    assert hass.states.get("sensor.operations_schedule_household_car").state == "charging"
    assert [(e.data["source"], e.data["revision"]) for e in events] == [
        ("manual", 4), ("manual", 5)
    ]
    for event in events:
        assert (event.data["start"], event.data["end"]) == (slots[0], "2027-01-01T00:00:00Z")
    # Nothing changes any more, so nothing is announced.
    await _press(hass, "load_from_slot1")
    assert len(events) == 2


async def test_slots_are_independent_and_overwritten(hass, entry) -> None:
    """Keep the slots apart and replace the content when saving again."""
    await _press(hass, "save_to_slot2")
    await _select(hass, "2026-12-29T18:00:00Z")
    await _press(hass, "save_to_slot1")
    await _press(hass, "load_from_slot2")
    assert _selected(entry) == {}
    await _press(hass, "save_to_slot1")
    await _select(hass, "2026-12-29T19:00:00Z")
    await _press(hass, "load_from_slot1")
    assert _selected(entry) == {}


async def test_loading_another_day_keeps_completed_slots(hass, entry, freezer) -> None:
    """Apply day positions and times to today without changing the past."""
    await _select(
        hass, "2026-12-29T12:30:00Z", "2026-12-29T20:00:00Z", "2026-12-30T08:00:00Z"
    )
    await _press(hass, "save_to_slot3")
    await _press(hass, "reset")
    freezer.move_to("2027-01-02T15:10:00Z")
    await entry.runtime_data.async_reconcile()
    await _select(hass, "2027-01-02T15:00:00Z", "2027-01-04T10:00:00Z")
    await _press(hass, "load_from_slot3")
    assert set(_selected(entry)) == {"2027-01-02T20:00:00Z", "2027-01-03T08:00:00Z"}

    freezer.move_to("2027-01-02T20:30:00Z")
    await entry.runtime_data.async_reconcile()
    await _press(hass, "save_to_slot4")
    await _press(hass, "load_from_slot4")
    assert "2027-01-02T20:00:00Z" in _selected(entry)
    await _press(hass, "load_from_slot3")
    assert "2027-01-02T20:00:00Z" in _selected(entry)
    await _press(hass, "reset")
    assert _selected(entry) == {}


async def test_origin_is_kept(hass, entry) -> None:
    """Leave algorithm choices replaceable by the algorithm after loading."""
    snapshot = hass.states.get(SNAPSHOT)
    await call(hass, complete(hass, int(snapshot.state), "charging"))
    await _press(hass, "save_to_slot1")
    await _press(hass, "reset")
    await _press(hass, "load_from_slot1")
    plan = entry.runtime_data.schedules["household"].plan
    assert {item.source for item in plan.selections["car"].values()} == {"algorithm"}


async def test_empty_slot_reports_an_error(hass, entry) -> None:
    """Keep the plan if nothing was saved."""
    await _select(hass, "2026-12-29T18:00:00Z")
    with pytest.raises(ServiceValidationError, match="Slot 4 of schedule household is empty"):
        await _press(hass, "load_from_slot4")
    assert len(_selected(entry)) == 1


async def test_saved_slots_survive_reload_and_changed_devices(hass, entry) -> None:
    """Load what still exists after a changed configuration."""
    await _select(hass, "2026-12-29T18:00:00Z", "2026-12-31T18:00:00Z")
    await _select(hass, "2026-12-29T19:00:00Z", mode="off")
    await _press(hass, "save_to_slot1")
    config = schedule()
    config["days"] = 2
    config["devices"][0]["modes"].pop(0)
    heater = deepcopy(config["devices"][0])
    heater["id"], heater["name"] = "heater", "Heater"
    config["devices"].append(heater)
    await _reload(hass, entry, config)
    assert hass.states.get(PREFIX + "load_from_slot1").attributes["saved_at"] is not None
    await _press(hass, "reset")
    await _press(hass, "load_from_slot1")
    assert _selected(entry) == {"2026-12-29T18:00:00Z": "charging"}
    assert _selected(entry, device="heater") == {}


async def test_changed_resolution_is_rejected(hass, entry) -> None:
    """Explain why a slot with other slot lengths cannot be loaded."""
    await _press(hass, "save_to_slot1")
    config = schedule()
    config["resolution_minutes"] = 60
    await _reload(hass, entry, config)
    with pytest.raises(ServiceValidationError, match="30-minute slots"):
        await _press(hass, "load_from_slot1")


async def test_works_with_a_generation(hass, entry) -> None:
    """Keep the generation of a plan that was reset under Configure."""
    await _select(hass, "2026-12-29T18:00:00Z")
    await _press(hass, "save_to_slot1")
    await entry.runtime_data.async_reset("household")
    generation = hass.states.get(SNAPSHOT).attributes["generation"]
    await _press(hass, "load_from_slot1")
    assert len(_selected(entry)) == 1
    await _press(hass, "reset")
    assert hass.states.get(SNAPSHOT).attributes["generation"] == generation


@pytest.mark.parametrize("content", ["{", '{"version": 2, "slots": {}}',
                                     '{"version": 1, "slots": {"1": 5}}'])
async def test_invalid_file_is_not_replaced(hass, entry, content) -> None:
    """Refuse to save or load while the file is invalid, and recover afterwards."""
    await _select(hass, "2026-12-29T18:00:00Z")
    path = Path(entry.runtime_data.schedules["household"].saved_storage.path)
    path.write_text(content, encoding="utf-8")
    await _reload(hass, entry, schedule())
    for action in ("save_to_slot1", "load_from_slot1"):
        with pytest.raises(HomeAssistantError, match="cannot be read"):
            await _press(hass, action)
    assert path.read_text(encoding="utf-8") == content
    assert len(_selected(entry)) == 1
    path.unlink()
    await _press(hass, "save_to_slot1")
    assert hass.states.get(PREFIX + "load_from_slot1").attributes["saved_at"] is not None


async def test_failed_write_is_reported(hass, entry, monkeypatch) -> None:
    """Do not pretend that a slot was saved, and keep the schedule available."""
    module = sys.modules[type(
        entry.runtime_data.schedules["household"].saved_storage
    ).__module__]

    def fail(*_):
        raise module.InvalidPlanStorageError("disk full")

    with monkeypatch.context() as context:
        context.setattr(module, "_write", fail)
        with pytest.raises(HomeAssistantError, match="disk full"):
            await _press(hass, "save_to_slot1")
    assert hass.states.get(SNAPSHOT).state == "0"
    with pytest.raises(ServiceValidationError, match="empty"):
        await _press(hass, "load_from_slot1")
    await _press(hass, "save_to_slot1")


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        # 02:30 is skipped in March and happens twice in October.
        ("2027-03-28", ["2027-03-28T01:30:00Z"]),
        ("2027-10-31", ["2027-10-31T00:30:00Z", "2027-10-31T01:30:00Z", "2027-10-31T02:30:00Z"]),
    ],
)
async def test_local_times_on_dst_days(hass, freezer, day, expected) -> None:
    """Keep local times on days with a clock change."""
    freezer.move_to("2026-12-28T23:10:00Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    entry = await _setup(hass)
    await _select(hass, "2026-12-29T01:30:00Z", "2026-12-29T02:30:00Z")
    await _press(hass, "save_to_slot1")
    freezer.move_to(f"{day}T00:05:00+01:00" if "03" in day else f"{day}T00:05:00+02:00")
    await entry.runtime_data.async_reconcile()
    await _press(hass, "load_from_slot1")
    assert sorted(_selected(entry)) == expected
    if len(expected) == 3:
        await _press(hass, "save_to_slot2")
        await _press(hass, "load_from_slot2")
        assert sorted(_selected(entry)) == expected
