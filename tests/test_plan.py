"""Verify persistent plans and real schedule sensors in an isolated instance."""

from datetime import date, datetime, time, timedelta, timezone
from copy import deepcopy
from importlib import import_module
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from homeassistant.const import EVENT_CORE_CONFIG_UPDATE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from test_configuration import DOMAIN, schedule

UTC = timezone.utc
MODE = "sensor.operations_schedule_household_car"
SNAPSHOT = "sensor.operations_schedule_household_plan"
BUTTONS = (
    *(f"{action}{slot}" for action in ("save_to_slot", "load_from_slot") for slot in range(1, 5)),
    "reset",
)


def stored_plan(config, first_day, zone_name, selections=None, revision=7):
    """Create a synthetic valid stored plan without using the implementation."""
    zone = ZoneInfo(zone_name)
    start = datetime.combine(first_day, time.min, tzinfo=zone).astimezone(UTC)
    end = datetime.combine(
        first_day + timedelta(days=config["days"]), time.min, tzinfo=zone
    ).astimezone(UTC)
    slots = []
    while start < end:
        slots.append(start.isoformat().replace("+00:00", "Z"))
        start += timedelta(minutes=config["resolution_minutes"])
    return {
        "version": 1,
        "config": config,
        "time_zone": zone_name,
        "revision": revision,
        "slots": slots,
        "selections": selections or {device["id"]: {} for device in config["devices"]},
    }


async def write_storage(hass, schedule_id, text):
    """Write a test fixture into this test's isolated configuration."""
    path = Path(hass.config.path(".storage", f"operations_schedule.{schedule_id}"))

    def write():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    await hass.async_add_executor_job(write)
    return path


def choice(mode, source):
    return {"mode": mode, "source": source}


def snapshot_entries(hass, device_index=0):
    attributes = hass.states.get(SNAPSHOT).attributes
    start = datetime.fromisoformat(attributes["start"].replace("Z", "+00:00"))
    step = timedelta(minutes=attributes["resolution_minutes"])
    return {
        (start + index * step).isoformat().replace("+00:00", "Z"): {
            "start": (start + index * step).isoformat().replace("+00:00", "Z"), **entry
        }
        for index, entry in enumerate(attributes["devices"][device_index]["slots"])
    }


async def test_snapshot_contains_card_metadata(hass: HomeAssistant, freezer) -> None:
    """Expose the time zone and configured display metadata with the coherent plan."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = schedule()
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    attributes = hass.states.get(SNAPSHOT).attributes
    device = attributes["devices"][0]
    assert attributes["name"] == config["name"]
    assert attributes["time_zone"] == "Europe/Berlin"
    assert attributes["start"] == "2026-12-28T23:00:00Z"
    assert all("start" not in slot for slot in device["slots"])
    assert device["name"] == config["devices"][0]["name"]
    assert "disabled_mode" not in device
    assert device["modes"] == config["devices"][0]["modes"]
    assert device["slots"] and attributes["revision"] == 0


async def test_removing_display_configuration_preserves_stored_plan(
    hass: HomeAssistant, freezer
) -> None:
    """Restore a pre-migration plan without changing its revision or selections."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    selections = {"car": {"2026-12-29T12:00:00Z": choice("charging", "manual")}}
    data = stored_plan(config, date(2026, 12, 29), "UTC", selections)
    await write_storage(hass, "household", json.dumps(data))
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).attributes["revision"] == 7
    assert hass.states.get(MODE).state == "charging"
    assert snapshot_entries(hass)["2026-12-29T12:00:00Z"]["source"] == "manual"


async def test_legacy_disabled_mode_in_storage_is_rejected_without_overwrite(
    hass: HomeAssistant, freezer
) -> None:
    """An obsolete stored config is reported instead of silently migrated or overwritten."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    old_config = deepcopy(config)
    old_config["devices"][0]["disabled_mode"] = "off"
    selections = {"car": {"2026-12-29T12:00:00Z": choice("charging", "manual")}}
    data = json.dumps(stored_plan(old_config, date(2026, 12, 29), "UTC", selections))
    path = await write_storage(hass, "household", data)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "unavailable"
    assert await hass.async_add_executor_job(path.read_text) == data


async def test_restored_plan_rollover_preserves_only_overlapping_selections(
    hass: HomeAssistant, freezer
) -> None:
    """Restore selected modes, preserve overlap at rollover and persist one coherent revision."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    selections = {"car": {
        "2026-12-28T15:00:00Z": choice("off", "manual"),
        "2026-12-29T09:00:00Z": choice("off", "manual"),
        "2026-12-29T12:00:00Z": choice("charging", "manual"),
        "2026-12-30T01:00:00Z": choice("off", "algorithm"),
    }}
    path = await write_storage(
        hass, "household", json.dumps(stored_plan(config, date(2026, 12, 28), "UTC", selections))
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "charging"
    assert hass.states.get(SNAPSHOT).state == "8"
    entries = snapshot_entries(hass)
    assert "2026-12-28T15:00:00Z" not in entries
    assert entries["2026-12-29T09:00:00Z"] == {
        "start": "2026-12-29T09:00:00Z", "mode": "off", "source": "manual"
    }
    assert entries["2026-12-31T00:00:00Z"]["source"] == "unset"

    freezer.move_to("2026-12-30T01:00:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 30, 1, tzinfo=UTC))
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "off"
    assert hass.states.get(SNAPSHOT).state == "9"
    assert "2026-12-29T09:00:00Z" not in snapshot_entries(hass)
    stored = json.loads(await hass.async_add_executor_job(path.read_text))
    assert stored["revision"] == 9
    assert stored["selections"] == {"car": {"2026-12-30T01:00:00Z": choice("off", "algorithm")}}


async def test_changed_configuration_and_time_zone_reset_and_report(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Reset and report changed resolution and time zone without reusing selections."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    old = schedule()
    selections = {"car": {"2026-12-29T12:00:00Z": choice("charging", "manual")}}
    path = await write_storage(
        hass, "household", json.dumps(stored_plan(old, date(2026, 12, 29), "UTC", selections))
    )
    new = schedule()
    new["resolution_minutes"] = 60
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [new]}})
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    assert runtime.plan.revision == 8 and runtime.plan.selections == {"car": {}}
    assert "Schedule household reset" in caplog.text
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {"time_zone": "Europe/Berlin"})
    await hass.async_block_till_done()
    assert runtime.plan.revision == 9 and runtime.plan.selections == {"car": {}}
    stored = json.loads(await hass.async_add_executor_job(path.read_text))
    assert stored["time_zone"] == "Europe/Berlin"


@pytest.mark.parametrize("change", ["names", "days", "device", "mode-order"])
async def test_compatible_configuration_change_keeps_selections(
    hass: HomeAssistant, freezer, caplog, change
) -> None:
    """Keep selections when a change leaves their device, mode and slot intact."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    kept = {"2026-12-29T12:00:00Z": choice("charging", "manual")}
    path = await write_storage(hass, "household", json.dumps(
        stored_plan(schedule(), date(2026, 12, 29), "UTC", {"car": kept})
    ))
    new = schedule()
    device = new["devices"][0]
    if change == "names":
        new["name"] = device["name"] = device["modes"][1]["name"] = "Renamed"
    elif change == "days":
        new["days"] = 5
    elif change == "device":
        new["devices"].insert(0, {**deepcopy(device), "id": "battery"})
    else:
        device["modes"].reverse()
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [new]}})
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    assert runtime.plan.revision == 8
    stored = json.loads(await hass.async_add_executor_job(path.read_text))
    assert stored["config"] == new
    assert stored["selections"]["car"] == kept
    assert all(not value for key, value in stored["selections"].items() if key != "car")
    assert "Schedule household reset" not in caplog.text


async def test_configuration_change_drops_only_removed_choices(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Drop and report selections of removed devices, modes and days, keeping the rest."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    old = schedule()
    old["devices"].append({**deepcopy(old["devices"][0]), "id": "battery"})
    first, second, late = "2026-12-29T12:00:00Z", "2026-12-29T13:00:00Z", "2026-12-31T12:00:00Z"
    selections = {
        "car": {first: choice("charging", "manual"), second: choice("off", "manual"),
                late: choice("charging", "algorithm")},
        "battery": {first: choice("charging", "manual")},
    }
    await write_storage(hass, "household", json.dumps(
        stored_plan(old, date(2026, 12, 29), "UTC", selections)
    ))
    new = schedule()
    new["days"] = 1
    del new["devices"][0]["modes"][0]
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [new]}})
    await hass.async_block_till_done()
    plan = hass.data[DOMAIN].schedules["household"].plan
    assert plan.serialize()["selections"] == {"car": {first: choice("charging", "manual")}}
    assert "kept 1 of 4 selections" in caplog.text


async def test_unsupported_zone_change_durably_clears_the_old_plan(
    hass: HomeAssistant, freezer
) -> None:
    """Persist a pending reset even when a changed time zone has no valid horizon."""
    freezer.move_to("2026-10-04T01:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    config.update(days=1, resolution_minutes=60)
    selections = {"car": {"2026-10-04T01:00:00Z": choice("charging", "manual")}}
    await write_storage(
        hass, "household", json.dumps(stored_plan(config, date(2026, 10, 4), "UTC", selections))
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "charging"
    await hass.config.async_set_time_zone("Australia/Lord_Howe")
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {})
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    assert hass.states.get(MODE).state == "unavailable"
    stored = await runtime.storage.async_load()
    assert stored.reset_pending and stored.selections == {"car": {}}
    assert stored.revision == 8
    await hass.config.async_set_time_zone("UTC")
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "not_selected"
    assert runtime.plan.revision == 9
    assert not runtime.plan.reset_pending


@pytest.mark.parametrize(
    "content", ["{bad json", "null", "{}", '{"version": 2}', '{"version": 1, "version": 1}'],
    ids=["invalid-json", "null", "empty-object", "unsupported-version", "duplicate-keys"],
)
async def test_corrupt_storage_is_preserved_and_entities_unavailable(
    hass: HomeAssistant, freezer, caplog, content
) -> None:
    """Report malformed storage without overwriting it or presenting a usable plan."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    path = await write_storage(hass, "household", content)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "unavailable"
    assert hass.states.get(SNAPSHOT).state == "unavailable"
    assert "devices" not in hass.states.get(SNAPSHOT).attributes
    assert await hass.async_add_executor_job(path.read_text) == content
    assert "Schedule household unavailable" in caplog.text


async def test_out_of_range_stored_horizon_is_reported(
    hass: HomeAssistant, freezer
) -> None:
    """Keep an out-of-range stored horizon unavailable without overwriting it."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    data = stored_plan(config, date(2026, 12, 29), "UTC")
    data["slots"] = ["9999-12-31T00:00:00Z"]
    content = json.dumps(data)
    path = await write_storage(hass, "household", content)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "unavailable"
    assert await hass.async_add_executor_job(path.read_text) == content


async def test_invalid_selection_does_not_block_an_independent_schedule(
    hass: HomeAssistant, freezer
) -> None:
    """Reject malformed stored selections while another schedule remains available."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    bad = schedule()
    selections = {"car": {"2026-12-29T12:00:00Z": choice("charging", "unknown")}}
    content = json.dumps(stored_plan(bad, date(2026, 12, 29), "UTC", selections))
    path = await write_storage(hass, "household", content)
    good = schedule("garage")
    good["name"] = "Garage"
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [bad, good]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "unavailable"
    assert hass.states.get("sensor.operations_schedule_garage_car").state == "not_selected"
    assert await hass.async_add_executor_job(path.read_text) == content


@pytest.mark.parametrize("old_mode", ["unknown", "x" * 256], ids=["reserved", "too-long"])
async def test_legacy_invalid_mode_storage_is_not_overwritten(
    hass: HomeAssistant, freezer, old_mode
) -> None:
    """Preserve old stored plans whose mode IDs no longer pass validation."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    old = schedule()
    old["devices"][0]["modes"].append({"id": old_mode, "name": "Old mode"})
    content = json.dumps(stored_plan(old, date(2026, 12, 29), "UTC"))
    path = await write_storage(hass, "household", content)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "unavailable"
    assert await hass.async_add_executor_job(path.read_text) == content


async def test_schedule_and_device_identifiers_do_not_collide(hass: HomeAssistant) -> None:
    """Keep distinct registry identities when schedule and device IDs contain underscores."""
    first, second = schedule("a_b"), schedule("a")
    first["devices"][0]["id"] = "c"
    second["devices"][0]["id"] = "b_c"
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [first, second]}})
    await hass.async_block_till_done()
    from homeassistant.helpers import entity_registry

    registry = entity_registry.async_get(hass)
    unique_ids = {
        entry.unique_id for entry in registry.entities.values() if entry.platform == DOMAIN
    }
    assert unique_ids == {
        "schedule:a_b:device:c", "schedule:a_b:snapshot",
        "schedule:a:device:b_c", "schedule:a:snapshot",
        "schedule:a_b:first_tap_needs_long", "schedule:a:first_tap_needs_long",
    } | {
        f"schedule:{schedule_id}:{action}"
        for schedule_id in ("a", "a_b")
        for action in BUTTONS
    }


async def test_longest_mode_id_is_published(hass: HomeAssistant, freezer) -> None:
    """Accept and publish a 255-character selected mode."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    mode_id = "x" * 255
    config["devices"][0]["modes"].append({"id": mode_id, "name": "Long mode"})
    selections = {"car": {"2026-12-29T12:00:00Z": choice(mode_id, "manual")}}
    await write_storage(
        hass, "household", json.dumps(stored_plan(config, date(2026, 12, 29), "UTC", selections))
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == mode_id


@pytest.mark.parametrize(
    ("now", "expected_entries"),
    [("2026-12-29T12:00:00Z", 4320), ("2026-10-25T00:00:00Z", 4356)],
    ids=["ordinary", "fall-dst"],
)
async def test_maximum_snapshot_contains_every_device_slot(
    hass: HomeAssistant, freezer, now, expected_entries
) -> None:
    """Expose every slot for nine devices over the maximum five-day horizon."""
    freezer.move_to(now)
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = schedule()
    config.update(days=5, resolution_minutes=15)
    device = config["devices"][0]
    config["devices"] = [
        {**deepcopy(device), "id": f"device_{i}", "name": f"Device {i}"}
        for i in range(9)
    ]
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    snapshot = hass.states.get(SNAPSHOT)
    assert snapshot.state == "0" and snapshot.attributes["revision"] == 0
    assert len(snapshot.attributes["devices"]) == 9
    assert sum(len(device["slots"]) for device in snapshot.attributes["devices"]) == expected_entries
    compact = deepcopy(dict(snapshot.attributes))
    expanded = deepcopy(compact)
    start = datetime.fromisoformat(expanded.pop("start").replace("Z", "+00:00"))
    step = timedelta(minutes=expanded["resolution_minutes"])
    for device in expanded["devices"]:
        for index, slot in enumerate(device["slots"]):
            slot["start"] = (start + index * step).isoformat().replace("+00:00", "Z")
    compact_bytes = len(json.dumps(compact, separators=(",", ":")).encode())
    expanded_bytes = len(json.dumps(expanded, separators=(",", ":")).encode())
    print(f"Snapshot bytes ({expected_entries} slots): compact={compact_bytes}, expanded={expanded_bytes}")
    assert compact_bytes < expanded_bytes * 0.65


async def test_failed_rollover_write_keeps_previous_file_and_recovers(
    hass: HomeAssistant, freezer, monkeypatch, caplog
) -> None:
    """Preserve storage on repeated write failures without log spam and report recovery."""
    caplog.set_level(logging.INFO, logger="custom_components.operations_schedule.coordinator")
    freezer.move_to("2026-12-29T23:59:30Z")
    await hass.config.async_set_time_zone("UTC")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    path = Path(runtime.storage.path)
    before = await hass.async_add_executor_job(path.read_text)
    plan_module = import_module("custom_components.operations_schedule.plan")
    original = plan_module._write

    def fail_write(path, data):
        raise plan_module.PlanStorageError("simulated write failure")

    monkeypatch.setattr(plan_module, "_write", fail_write)
    freezer.move_to("2026-12-30T00:00:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 30, tzinfo=UTC))
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "unavailable"
    assert hass.states.get(SNAPSHOT).state == "unavailable"
    assert await hass.async_add_executor_job(path.read_text) == before
    assert runtime.plan is None and not runtime.loaded and runtime.needs_resync
    await hass.data[DOMAIN].async_reconcile()
    await hass.data[DOMAIN].async_reconcile()
    assert caplog.text.count("Schedule household unavailable: simulated write failure") == 1
    monkeypatch.setattr(plan_module, "_write", original)
    freezer.move_to("2026-12-30T00:01:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 30, 0, 1, tzinfo=UTC))
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "not_selected"
    assert hass.states.get(SNAPSHOT).state == "1"
    assert not runtime.needs_resync
    assert caplog.text.count("Schedule household recovered") == 1


async def test_post_replace_failure_reloads_and_resyncs_before_publishing(
    hass: HomeAssistant, freezer, monkeypatch
) -> None:
    """Recover from an atomic write that replaced the file before directory sync failed."""
    freezer.move_to("2026-12-29T23:59:30Z")
    await hass.config.async_set_time_zone("UTC")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    runtime = coordinator.schedules["household"]
    path = Path(runtime.storage.path)
    freezer.move_to("2026-12-30T00:00:00Z")

    def fail_sync(_path):
        raise OSError("simulated directory sync failure")

    with monkeypatch.context() as patch:
        patch.setattr("atomicwrites._sync_directory", fail_sync)
        await coordinator.async_reconcile()
        assert hass.states.get(MODE).state == "unavailable"
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert runtime.plan is None and not runtime.loaded and runtime.needs_resync
        assert json.loads(await hass.async_add_executor_job(path.read_text))["revision"] == 1

        coordinator_module = import_module("custom_components.operations_schedule.coordinator")
        restarted = coordinator_module.ScheduleCoordinator(
            hass, (runtime.config,), clock=coordinator.clock
        )
        await restarted.async_reconcile()
        assert restarted.schedules["household"].plan.revision == 1

        await coordinator.async_reconcile()
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert runtime.plan is None and not runtime.loaded and runtime.needs_resync

    await coordinator.async_reconcile()
    assert hass.states.get(MODE).state == "not_selected"
    assert hass.states.get(SNAPSHOT).state == "1"
    assert runtime.plan.revision == 1 and not runtime.needs_resync
    assert json.loads(await hass.async_add_executor_job(path.read_text))["revision"] == 1


async def test_failed_write_followed_by_unreadable_storage_stays_unavailable(
    hass: HomeAssistant, freezer, monkeypatch
) -> None:
    """Do not publish or overwrite a plan when recovery cannot read storage."""
    freezer.move_to("2026-12-29T23:59:30Z")
    await hass.config.async_set_time_zone("UTC")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    runtime = coordinator.schedules["household"]
    path = Path(runtime.storage.path)
    original = await hass.async_add_executor_job(path.read_text)
    plan_module = import_module("custom_components.operations_schedule.plan")

    def fail(*_args):
        raise plan_module.PlanStorageError("simulated storage failure")

    freezer.move_to("2026-12-30T00:00:00Z")
    with monkeypatch.context() as patch:
        patch.setattr(plan_module, "_write", fail)
        await coordinator.async_reconcile()
        patch.setattr(plan_module, "_read", fail)
        await coordinator.async_reconcile()
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert runtime.plan is None and runtime.needs_resync
        assert await hass.async_add_executor_job(path.read_text) == original
    await coordinator.async_reconcile()
    assert hass.states.get(SNAPSHOT).state == "1"


async def test_failed_pending_reset_does_not_restore_old_choices(
    hass: HomeAssistant, freezer, monkeypatch
) -> None:
    """Reload a post-replace reset marker before recovering in the original zone."""
    freezer.move_to("2026-10-04T01:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    config.update(days=1, resolution_minutes=60)
    selections = {"car": {"2026-10-04T01:00:00Z": choice("charging", "manual")}}
    await write_storage(
        hass, "household", json.dumps(stored_plan(config, date(2026, 10, 4), "UTC", selections))
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    runtime = coordinator.schedules["household"]
    await hass.config.async_set_time_zone("Australia/Lord_Howe")

    def fail_sync(_path):
        raise OSError("simulated directory sync failure")

    with monkeypatch.context() as patch:
        patch.setattr("atomicwrites._sync_directory", fail_sync)
        await coordinator.async_reconcile()
        stored = await runtime.storage.async_load()
        assert stored.reset_pending and stored.selections == {"car": {}}
        assert hass.states.get(MODE).state == "unavailable"

    await hass.config.async_set_time_zone("UTC")
    await coordinator.async_reconcile()
    assert hass.states.get(MODE).state == "not_selected"
    assert runtime.plan.revision == 9
    assert runtime.plan.selections == {"car": {}}


async def test_all_unavailable_schedules_recover_without_a_boundary_timer(
    hass: HomeAssistant, freezer
) -> None:
    """Retry an entirely unavailable schedule set and publish recovered sensor states."""
    freezer.move_to("2026-10-04T01:00:00Z")
    await hass.config.async_set_time_zone("Australia/Lord_Howe")
    config = schedule()
    config.update(days=1, resolution_minutes=60)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    assert coordinator._point_unsub is None
    assert hass.states.get(MODE).state == "unavailable"
    freezer.move_to("2026-10-04T13:00:00Z")
    async_fire_time_changed(hass, datetime(2026, 10, 4, 13, tzinfo=UTC))
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == "not_selected"
    assert hass.states.get(SNAPSHOT).state == "0"
    assert coordinator._point_unsub is not None


@pytest.mark.parametrize("resolution", [15, 30, 60])
@pytest.mark.parametrize(
    ("day", "boundary", "expected_before", "expected_after"),
    [
        (date(2026, 3, 29), datetime(2026, 3, 29, 1, tzinfo=UTC), "off", "charging"),
        (date(2026, 10, 25), datetime(2026, 10, 25, 1, tzinfo=UTC), "off", "charging"),
    ],
    ids=["spring", "fall"],
)
async def test_coordinator_updates_sensors_across_dst(
    hass: HomeAssistant, freezer, resolution, day, boundary, expected_before, expected_after
) -> None:
    """Publish the correct selected sensor mode across each DST boundary."""
    freezer.move_to(boundary - timedelta(seconds=30))
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = schedule()
    config.update(days=1, resolution_minutes=resolution)
    before_key = (boundary - timedelta(minutes=resolution)).isoformat().replace("+00:00", "Z")
    after_key = boundary.isoformat().replace("+00:00", "Z")
    selections = {"car": {before_key: choice("off", "manual"), after_key: choice("charging", "algorithm")}}
    await write_storage(hass, "household", json.dumps(stored_plan(config, day, "Europe/Berlin", selections)))
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == expected_before
    freezer.move_to(boundary)
    async_fire_time_changed(hass, boundary)
    await hass.async_block_till_done()
    assert hass.states.get(MODE).state == expected_after
    assert snapshot_entries(hass)[after_key]["source"] == "algorithm"


async def test_stop_event_does_not_remove_its_listener_twice(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Stop on the real Home Assistant event without logging a listener error."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert coordinator._stopped and coordinator._stop_unsub is None
    assert "Unable to remove unknown job listener" not in caplog.text


async def test_shutdown_unsubscribes_and_suppresses_late_callbacks(
    hass: HomeAssistant, freezer
) -> None:
    """Unsubscribe schedule timers and ignore callbacks after shutdown."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    before = coordinator.schedules["household"].state
    coordinator._stop(Event(EVENT_HOMEASSISTANT_STOP))
    assert coordinator._point_unsub is coordinator._interval_unsub is coordinator._config_unsub is None
    freezer.move_to("2026-12-29T13:00:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 29, 13, tzinfo=UTC))
    hass.bus.async_fire(EVENT_CORE_CONFIG_UPDATE, {})
    await hass.async_block_till_done()
    assert coordinator.schedules["household"].state == before


async def test_debug_logging_is_opt_in_and_does_not_log_plan(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Log useful slot transitions at debug level without logging plan contents."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    logger = "custom_components.operations_schedule.coordinator"
    caplog.set_level(logging.INFO, logger=logger)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert "entered slot" not in caplog.text
    caplog.set_level(logging.DEBUG, logger=logger)
    freezer.move_to("2026-12-29T12:30:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 29, 12, 30, tzinfo=UTC))
    await hass.async_block_till_done()
    assert "Schedule household entered slot" in caplog.text
    assert '"selections"' not in caplog.text


@pytest.mark.parametrize("persistent_database", [True])
async def test_real_recorder_excludes_snapshot_attributes_but_records_mode(
    recorder_mock, hass: HomeAssistant
) -> None:
    """Keep live snapshots intact while excluding their plan attributes from Recorder."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).attributes["devices"]
    await async_wait_recording_done(hass)

    def read_rows():
        with recorder_mock.engine.connect() as connection:
            return connection.execute(text(
                "SELECT m.entity_id, s.state, a.shared_attrs FROM states s "
                "JOIN states_meta m ON m.metadata_id = s.metadata_id "
                "LEFT JOIN state_attributes a ON a.attributes_id = s.attributes_id "
                "WHERE m.entity_id IN (:mode, :snapshot)"
            ), {"mode": MODE, "snapshot": SNAPSHOT}).all()

    rows = await hass.async_add_executor_job(read_rows)
    modes = [row for row in rows if row.entity_id == MODE]
    snapshots = [row for row in rows if row.entity_id == SNAPSHOT]
    assert any(row.state == "not_selected" for row in modes)
    assert any(json.loads(row.shared_attrs or "{}").get("schedule_id") == "household" for row in modes)
    assert any(row.state == "0" for row in snapshots)
    assert all("devices" not in json.loads(row.shared_attrs or "{}") for row in snapshots)
    assert all("revision" not in json.loads(row.shared_attrs or "{}") for row in snapshots)


@pytest.mark.parametrize("persistent_database", [True])
@pytest.mark.parametrize("recorder_config", [{"exclude": {"entities": [SNAPSHOT]}}])
async def test_optional_recorder_exclusion_keeps_live_and_durable_plan(
    recorder_mock, hass: HomeAssistant
) -> None:
    """Exclude the whole snapshot from Recorder without losing live or stored plans."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    snapshot = hass.states.get(SNAPSHOT)
    assert snapshot is not None and snapshot.attributes["devices"]
    path = Path(hass.config.path(".storage", "operations_schedule.household"))
    assert json.loads(await hass.async_add_executor_job(path.read_text))["revision"] == 0

    def recorded_entities():
        with recorder_mock.engine.connect() as connection:
            return connection.execute(text(
                "SELECT DISTINCT m.entity_id FROM states s "
                "JOIN states_meta m ON m.metadata_id = s.metadata_id "
                "WHERE m.entity_id IN (:mode, :snapshot)"
            ), {"mode": MODE, "snapshot": SNAPSHOT}).scalars().all()

    assert await hass.async_add_executor_job(recorded_entities) == [MODE]


@pytest.mark.parametrize("persistent_database", [True])
async def test_real_recorder_stores_current_mode_transitions(
    recorder_mock, hass: HomeAssistant, freezer
) -> None:
    """Record actual selected-mode changes at a slot boundary."""
    freezer.move_to("2026-12-29T12:00:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    selections = {"car": {
        "2026-12-29T12:00:00Z": choice("off", "manual"),
        "2026-12-29T12:30:00Z": choice("charging", "manual"),
    }}
    await write_storage(
        hass, "household", json.dumps(stored_plan(config, date(2026, 12, 29), "UTC", selections))
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    freezer.move_to("2026-12-29T12:30:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 29, 12, 30, tzinfo=UTC))
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    def read_modes():
        with recorder_mock.engine.connect() as connection:
            return connection.execute(text(
                "SELECT s.state FROM states s "
                "JOIN states_meta m ON m.metadata_id = s.metadata_id "
                "WHERE m.entity_id = :mode ORDER BY s.state_id"
            ), {"mode": MODE}).scalars().all()

    assert await hass.async_add_executor_job(read_modes) == ["off", "charging"]
