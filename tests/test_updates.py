"""Verify real revision-checked schedule update actions."""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from importlib import import_module
import logging
from pathlib import Path

import probatio
import pytest

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_fire_time_changed

from test_configuration import DOMAIN, schedule
from test_plan import MODE, SNAPSHOT, snapshot_entries

UTC = timezone.utc
EVENT = "operations_schedule_plan_changed"


@pytest.fixture
async def configured(hass: HomeAssistant, freezer):
    """Create an isolated two-device schedule at a fixed instant."""
    freezer.move_to("2026-12-29T12:15:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    config["days"] = 1
    config["devices"].append({**deepcopy(config["devices"][0]), "id": "battery", "name": "Battery"})
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    return hass.data[DOMAIN]


def patch(start="2026-12-29T12:00:00Z", mode="charging", device="car", revision=0):
    return {
        "schedule_id": "household", "source": "manual", "expected_revision": revision,
        "changes": [{"id": device, "slots": [{"start": start, "mode": mode}]}],
    }


async def call(hass, data):
    return await hass.services.async_call(
        DOMAIN, "update_slots", data, blocking=True, return_response=True
    )


def complete(hass, revision, default=None):
    snapshot = hass.states.get(SNAPSHOT)
    start = datetime.fromisoformat(snapshot.attributes["start"].replace("Z", "+00:00"))
    step = timedelta(minutes=snapshot.attributes["resolution_minutes"])
    return {
        "schedule_id": "household", "source": "algorithm", "expected_revision": revision,
        "changes": [
            {"id": device["id"], "slots": [
                {"start": (start + index * step).isoformat().replace("+00:00", "Z"), "mode": default}
                for index in range(len(device["slots"]))
            ]}
            for device in snapshot.attributes["devices"]
        ],
    }


async def test_manual_update_persists_publishes_and_notifies(hass, configured):
    """Persist manual edits and publish sensors before a compact change event."""
    events = []

    @callback
    def observe(event):
        events.append((dict(event.data), hass.states.get(SNAPSHOT).attributes["revision"],
                       hass.states.get(MODE).state))

    hass.bus.async_listen(EVENT, observe)
    response = await call(hass, patch())
    await hass.async_block_till_done()
    assert response == {"revision": 1, "applied": 1, "skipped": []}
    assert events == [({
        "schedule_id": "household", "revision": 1, "source": "manual",
        "start": "2026-12-29T12:00:00Z", "end": "2026-12-29T12:30:00Z",
    }, 1, "charging")]
    runtime = configured.schedules["household"]
    stored = await runtime.storage.async_load()
    assert stored.revision == 1
    assert stored.selections["car"]["2026-12-29T12:00:00Z"].source == "manual"
    assert await call(hass, patch(revision=1)) == {"revision": 1, "applied": 0, "skipped": []}
    await hass.async_block_till_done()
    assert len(events) == 1
    assert (await call(hass, patch(mode=None, revision=1)))["revision"] == 2
    assert hass.states.get(MODE).state == "not_selected"


async def test_manual_completed_slot_rejects_entire_patch(hass, configured, freezer):
    """Reject mixed and clearing requests at the exact end of a slot."""
    await call(hass, patch())
    freezer.move_to("2026-12-29T12:30:00Z")
    request = patch("2026-12-29T12:30:00Z", "off", revision=1)
    request["changes"][0]["slots"].append({"start": "2026-12-29T12:00:00Z", "mode": None})
    with pytest.raises(HomeAssistantError, match="completed slots"):
        await call(hass, request)
    stored = await configured.schedules["household"].storage.async_load()
    assert stored.revision == 1
    assert list(stored.selections["car"]) == ["2026-12-29T12:00:00Z"]
    assert (await call(hass, patch("2026-12-29T12:30:00Z", "off", revision=1)))["revision"] == 2


async def test_complete_algorithm_respects_manual_past_and_clear(hass, configured, freezer):
    """Preserve completed and manually chosen cells while applying a complete plan."""
    assert (await call(hass, patch("2026-12-29T12:30:00Z", "off")))["revision"] == 1
    freezer.move_to("2026-12-29T11:45:00Z")
    assert (await call(hass, patch("2026-12-29T11:30:00Z", "charging", revision=1)))["revision"] == 2
    freezer.move_to("2026-12-29T12:15:00Z")
    request = complete(hass, 2)
    by_start = {s["start"]: s for s in request["changes"][0]["slots"]}
    by_start["2026-12-29T12:30:00Z"]["mode"] = "charging"
    by_start["2026-12-29T12:00:00Z"]["mode"] = "charging"
    response = await call(hass, request)
    assert response == {
        "revision": 3, "applied": 1,
        "skipped": [
            {"id": "car", "start": "2026-12-29T11:30:00Z", "reason": "past"},
            {"id": "car", "start": "2026-12-29T12:30:00Z", "reason": "manual"},
        ],
    }
    plan = configured.schedules["household"].plan
    assert plan.selections["car"]["2026-12-29T11:30:00Z"].mode == "charging"
    assert plan.selections["car"]["2026-12-29T12:30:00Z"].mode == "off"
    assert plan.selections["car"]["2026-12-29T12:00:00Z"].source == "algorithm"
    cleared = complete(hass, 3)
    response = await call(hass, cleared)
    assert response["revision"] == 4 and response["applied"] == 1
    assert "2026-12-29T12:00:00Z" not in configured.schedules["household"].plan.selections["car"]
    assert (await call(hass, patch("2026-12-29T12:30:00Z", None, revision=4)))["revision"] == 5


async def test_manual_choice_converts_algorithm_origin(hass, configured):
    """Make an existing algorithmic choice manual even when its mode is unchanged."""
    request = complete(hass, 0)
    next(s for s in request["changes"][0]["slots"]
         if s["start"] == "2026-12-29T12:30:00Z")["mode"] = "charging"
    assert (await call(hass, request))["revision"] == 1
    result = await call(hass, patch("2026-12-29T12:30:00Z", revision=1))
    assert result == {"revision": 2, "applied": 1, "skipped": []}
    assert configured.schedules["household"].plan.selections["car"]["2026-12-29T12:30:00Z"].source == "manual"


def invalid_requests():
    base = patch()
    requests = []
    def add(name, mutate):
        value = deepcopy(base)
        mutate(value)
        requests.append(pytest.param(value, id=name))
    add("unknown-schedule", lambda x: x.update(schedule_id="missing"))
    add("bad-source", lambda x: x.update(source="other"))
    add("boolean-revision", lambda x: x.update(expected_revision=True))
    add("stale-revision", lambda x: x.update(expected_revision=99))
    add("empty-changes", lambda x: x.update(changes=[]))
    add("unknown-device", lambda x: x["changes"][0].update(id="missing"))
    add("duplicate-device", lambda x: x["changes"].append(deepcopy(x["changes"][0])))
    add("extra-group-field", lambda x: x["changes"][0].update(extra=True))
    add("empty-slots", lambda x: x["changes"][0].update(slots=[]))
    add("unknown-mode", lambda x: x["changes"][0]["slots"][0].update(mode="missing"))
    add("unhashable-mode", lambda x: x["changes"][0]["slots"][0].update(mode=[]))
    add("invalid-start", lambda x: x["changes"][0]["slots"][0].update(start=True))
    add("misaligned", lambda x: x["changes"][0]["slots"][0].update(start="2026-12-29T12:01:00Z"))
    add("outside-horizon", lambda x: x["changes"][0]["slots"][0].update(start="2026-12-30T00:00:00Z"))
    add("duplicate-instant", lambda x: x["changes"][0]["slots"].append(
        {"start": "2026-12-29T13:00:00+01:00", "mode": "off"}))
    add("extra-slot-field", lambda x: x["changes"][0]["slots"][0].update(extra=True))
    add("partial-algorithm", lambda x: x.update(source="algorithm"))
    return requests


@pytest.mark.parametrize("data", invalid_requests())
async def test_invalid_requests_are_atomic(hass, configured, data):
    """Reject malformed, incomplete or stale requests without changing the plan."""
    runtime = configured.schedules["household"]
    path = Path(runtime.storage.path)
    before = await hass.async_add_executor_job(path.read_text)
    events = []
    hass.bus.async_listen(EVENT, events.append)
    with pytest.raises((HomeAssistantError, probatio.Invalid)):
        await call(hass, data)
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "0"
    assert await hass.async_add_executor_job(path.read_text) == before
    assert not events


async def test_algorithm_requires_every_device(hass, configured):
    """Reject an otherwise complete algorithm submission with a missing device."""
    data = complete(hass, 0)
    data["changes"].pop()
    with pytest.raises(HomeAssistantError, match="every device"):
        await call(hass, data)
    assert configured.schedules["household"].plan.revision == 0


async def test_dst_update_requires_unambiguous_slot(hass, freezer):
    """Reject a repeated local time and address both occurrences by offset."""
    freezer.move_to("2026-10-25T00:00:00Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = schedule()
    config["days"] = 1
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="ambiguous"):
        await call(hass, patch("2026-10-25 02:30"))
    assert (await call(hass, patch("2026-10-25T02:30:00+02:00")))["revision"] == 1
    assert (await call(hass, patch("2026-10-25T02:30:00+01:00", revision=1)))["revision"] == 2
    plan = hass.data[DOMAIN].schedules["household"].plan
    assert set(plan.selections["car"]) == {"2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z"}
    snapshot = hass.states.get(SNAPSHOT).attributes
    assert snapshot["start"] == "2026-10-24T22:00:00Z"
    assert len(snapshot["devices"][0]["slots"]) == 50
    assert snapshot_entries(hass)["2026-10-25T00:30:00Z"]["mode"] == "charging"
    assert snapshot_entries(hass)["2026-10-25T01:30:00Z"]["mode"] == "charging"


async def test_concurrent_updates_only_one_revision_wins(hass, configured):
    """Serialize competing writes and reject the stale revision."""
    results = await asyncio.gather(
        call(hass, patch()), call(hass, patch("2026-12-29T13:00:00Z")),
        return_exceptions=True,
    )
    assert sum(isinstance(result, dict) for result in results) == 1
    failures = [result for result in results if isinstance(result, Exception)]
    assert len(failures) == 1 and "Revision conflict" in str(failures[0])
    assert configured.schedules["household"].plan.revision == 1
    assert len(configured.schedules["household"].plan.selections["car"]) == 1


async def test_algorithm_uses_commit_time_at_slot_boundary(hass, configured):
    """Protect a slot that ends after validation but before the commit instant."""
    request = complete(hass, 0)
    slot = next(s for s in request["changes"][0]["slots"] if s["start"] == "2026-12-29T12:00:00Z")
    slot["mode"] = "charging"
    moments = iter([datetime(2026, 12, 29, 12, 29, 59, tzinfo=UTC),
                    datetime(2026, 12, 29, 12, 30, tzinfo=UTC)])
    configured.clock = lambda: next(moments)
    result = await call(hass, request)
    assert result == {
        "revision": 0, "applied": 0,
        "skipped": [{"id": "car", "start": "2026-12-29T12:00:00Z", "reason": "past"}],
    }


async def test_midnight_reconciliation_rejects_stale_request(hass, configured):
    """Rebase at commit time and reject a request based on the previous horizon."""
    midnight = datetime(2026, 12, 30, 0, 0, tzinfo=UTC)
    moments = iter([datetime(2026, 12, 29, 23, 59, 59, tzinfo=UTC),
                    midnight])
    configured.clock = lambda: next(moments, midnight)
    with pytest.raises(HomeAssistantError, match="Revision conflict"):
        await call(hass, patch())
    assert configured.schedules["household"].plan.revision == 1
    assert not configured.schedules["household"].plan.selections["car"]


async def test_rollover_event_follows_snapshot_update(hass, configured, freezer):
    """Publish the new horizon before notifying consumers of rollover."""
    events = []

    @callback
    def observe(event):
        events.append((dict(event.data), hass.states.get(SNAPSHOT).attributes["revision"]))

    hass.bus.async_listen(EVENT, observe)
    freezer.move_to("2026-12-30T00:00:00Z")
    await configured.async_reconcile()
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0][0]["source"] == "reconcile"
    assert events[0][0]["revision"] == events[0][1] == 1


@pytest.mark.parametrize(
    ("before", "after", "start", "expected_revision", "expected_mode", "expected_first",
     "expected_start", "expected_end"),
    [
        ("2026-12-29T12:29:59Z", "2026-12-29T12:30:00Z",
         "2026-12-29T12:30:00Z", 1, "charging", "2026-12-29T00:00:00Z",
         "2026-12-29T12:30:00Z", "2026-12-29T13:00:00Z"),
        ("2026-12-29T23:59:59Z", "2026-12-30T00:00:00Z",
         "2026-12-29T23:30:00Z", 2, "not_selected", "2026-12-30T00:00:00Z",
         "2026-12-29T00:00:00Z", "2026-12-31T00:00:00Z"),
    ],
    ids=["slot-boundary", "midnight"],
)
async def test_boundary_during_action_write_publishes_current_state(
    hass, configured, freezer, monkeypatch, before, after, start,
    expected_revision, expected_mode, expected_first, expected_start, expected_end,
):
    """Reconcile a boundary crossed during persistence before publishing the action."""
    freezer.move_to(before)
    runtime = configured.schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()
    events = []

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    @callback
    def observe(event):
        snapshot = hass.states.get(SNAPSHOT)
        events.append((
            event.data["revision"], snapshot.attributes["revision"],
            hass.states.get(MODE).state, snapshot.attributes["start"],
            event.data["start"], event.data["end"],
        ))

    monkeypatch.setattr(runtime.storage, "async_save", delayed)
    hass.bus.async_listen(EVENT, observe)
    task = asyncio.create_task(call(hass, patch(start)))
    await started.wait()
    freezer.move_to(after)
    async_fire_time_changed(hass, datetime.fromisoformat(after.replace("Z", "+00:00")))
    await asyncio.sleep(0)
    release.set()
    result = await task
    await hass.async_block_till_done()
    assert result["revision"] == expected_revision
    assert events == [(
        expected_revision, expected_revision, expected_mode, expected_first,
        expected_start, expected_end,
    )]
    assert hass.states.get(MODE).state == expected_mode
    assert (await runtime.storage.async_load()).revision == expected_revision


async def test_dst_boundary_during_write_uses_new_absolute_slot(hass, freezer, monkeypatch):
    """Publish the second repeated local hour when a write crosses the DST boundary."""
    freezer.move_to("2026-10-25T00:59:59Z")
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = schedule()
    config["days"] = 1
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()
    events = []

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    @callback
    def observe(event):
        events.append((event.data["revision"], hass.states.get(MODE).state))

    monkeypatch.setattr(runtime.storage, "async_save", delayed)
    hass.bus.async_listen(EVENT, observe)
    task = asyncio.create_task(call(hass, patch("2026-10-25T02:00:00+01:00")))
    await started.wait()
    freezer.move_to("2026-10-25T01:00:00Z")
    release.set()
    assert (await task)["revision"] == 1
    await hass.async_block_till_done()
    assert events == [(1, "charging")]
    assert runtime.state.current_slot.start == datetime(2026, 10, 25, 1, tzinfo=UTC)


async def test_time_zone_change_during_write_reports_reset(hass, configured, monkeypatch):
    """Report a reset rather than claiming an overwritten action remains applied."""
    runtime = configured.schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()
    events = []

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    @callback
    def observe(event):
        snapshot = hass.states.get(SNAPSHOT)
        events.append((event.data["source"], event.data["revision"], snapshot.state))

    monkeypatch.setattr(runtime.storage, "async_save", delayed)
    hass.bus.async_listen(EVENT, observe)
    task = asyncio.create_task(call(hass, patch()))
    await started.wait()
    await hass.config.async_set_time_zone("Europe/Berlin")
    release.set()
    with pytest.raises(HomeAssistantError, match="saved but reset"):
        await task
    await hass.async_block_till_done()
    assert runtime.plan.time_zone == "Europe/Berlin"
    assert runtime.plan.revision == 2 and not runtime.plan.selections["car"]
    assert events == [("reconcile", 2, "2")]


async def test_rollover_write_crossing_slot_boundary_refreshes_before_event(
    hass, configured, freezer, monkeypatch
):
    """Recheck the current slot after a delayed rollover write."""
    freezer.move_to("2026-12-30T00:29:59Z")
    runtime = configured.schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()
    events = []

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    @callback
    def observe(event):
        events.append((event.data["revision"], runtime.state.current_slot.start))

    monkeypatch.setattr(runtime.storage, "async_save", delayed)
    hass.bus.async_listen(EVENT, observe)
    task = asyncio.create_task(configured.async_reconcile())
    await started.wait()
    freezer.move_to("2026-12-30T00:30:00Z")
    release.set()
    await task
    await hass.async_block_till_done()
    assert events == [(1, datetime(2026, 12, 30, 0, 30, tzinfo=UTC))]


async def test_later_schedule_uses_fresh_clock_after_slow_reconciliation(
    hass, freezer, monkeypatch
):
    """Reconcile a second schedule against the time after the first write."""
    freezer.move_to("2026-12-29T12:15:00Z")
    await hass.config.async_set_time_zone("UTC")
    first, second = schedule(), schedule("garage")
    first["days"] = second["days"] = 1
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [first, second]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    original = coordinator.schedules["household"].storage.async_save
    started, release = asyncio.Event(), asyncio.Event()
    events = []

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    @callback
    def observe(event):
        if event.data["schedule_id"] == "garage":
            events.append(coordinator.schedules["garage"].state.current_slot.start)

    monkeypatch.setattr(coordinator.schedules["household"].storage, "async_save", delayed)
    hass.bus.async_listen(EVENT, observe)
    freezer.move_to("2026-12-30T00:29:59Z")
    task = asyncio.create_task(coordinator.async_reconcile())
    await started.wait()
    freezer.move_to("2026-12-30T00:30:00Z")
    release.set()
    await task
    await hass.async_block_till_done()
    assert events == [datetime(2026, 12, 30, 0, 30, tzinfo=UTC)]


async def test_failed_post_write_rollover_stays_unavailable_until_recovery(
    hass, configured, freezer, monkeypatch
):
    """Do not publish an action if its required post-write rollover fails."""
    freezer.move_to("2026-12-29T23:59:59Z")
    runtime = configured.schedules["household"]
    module = import_module("custom_components.operations_schedule.plan")
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()
    writes = 0
    events = []
    hass.bus.async_listen(EVENT, events.append)

    async def fail_second(plan):
        nonlocal writes
        writes += 1
        if writes == 1:
            started.set()
            await release.wait()
            await original(plan)
        else:
            raise module.PlanStorageError("injected rollover failure")

    with monkeypatch.context() as context:
        context.setattr(runtime.storage, "async_save", fail_second)
        task = asyncio.create_task(call(hass, patch("2026-12-29T23:30:00Z")))
        await started.wait()
        freezer.move_to("2026-12-30T00:00:00Z")
        release.set()
        with pytest.raises(HomeAssistantError, match="saved but could not be refreshed"):
            await task
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert (await runtime.storage.async_load()).revision == 1
        assert not events
    await configured.async_reconcile()
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "2"
    assert [event.data["revision"] for event in events] == [2]


@pytest.mark.parametrize(
    ("sensor_class", "failures"), [("PlanSensor", 1), ("ModeSensor", 2)],
    ids=["snapshot", "mode"],
)
async def test_failed_sensor_notification_is_unavailable_until_recovered(
    hass, configured, monkeypatch, caplog, sensor_class, failures
):
    """Keep sensors unavailable and suppress events until all notifications recover."""
    sensor_module = import_module("custom_components.operations_schedule.sensor")
    runtime = configured.schedules["household"]
    events = []

    @callback
    def observe(event):
        snapshot = hass.states.get(SNAPSHOT)
        events.append((event.data["revision"], snapshot.attributes["revision"]))

    def fail(_self):
        raise RuntimeError("injected sensor failure")

    caplog.set_level(logging.INFO, logger="custom_components.operations_schedule.coordinator")
    hass.bus.async_listen(EVENT, observe)
    with monkeypatch.context() as context:
        context.setattr(getattr(sensor_module, sensor_class), "async_write_ha_state", fail)
        with pytest.raises(HomeAssistantError, match="saved.*publication failed"):
            await call(hass, patch())
        await hass.async_block_till_done()
        assert (await runtime.storage.async_load()).revision == 1
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert "devices" not in hass.states.get(SNAPSHOT).attributes
        assert hass.states.get(MODE).state == "unavailable"
        assert not events
        await configured.async_reconcile()
        await hass.async_block_till_done()
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert not events
        assert caplog.text.count("injected sensor failure") == failures
        assert caplog.text.count("Schedule household unavailable: Sensor notification failed") == 1
        assert "Schedule household recovered" not in caplog.text

    await configured.async_reconcile()
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "1"
    assert hass.states.get(MODE).state == "charging"
    assert events == [(1, 1)]
    assert "injected sensor failure" in caplog.text
    assert caplog.text.count("Schedule household recovered") == 1


async def test_failed_listener_isolated_and_retried(hass, configured, caplog):
    """Keep the saved plan unavailable until a failing subscriber is removed."""
    events = []
    hass.bus.async_listen(EVENT, events.append)

    @callback
    def fail():
        raise RuntimeError("injected subscriber failure")

    unsubscribe = configured.async_subscribe("household", fail)
    with pytest.raises(HomeAssistantError, match="saved.*publication failed"):
        await call(hass, patch())
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "unavailable"
    assert hass.states.get(MODE).state == "unavailable"
    assert not events
    unsubscribe()
    await configured.async_reconcile()
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "1"
    assert [event.data["revision"] for event in events] == [1]
    assert "injected subscriber failure" in caplog.text


async def test_reconcile_notification_failure_does_not_block_other_schedule(
    hass, freezer, monkeypatch
):
    """Continue other schedules and announce the failed schedule only after recovery."""
    freezer.move_to("2026-12-29T12:15:00Z")
    await hass.config.async_set_time_zone("UTC")
    first, second = schedule(), schedule("garage")
    first["days"] = second["days"] = 1
    second["name"] = "Garage"
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [first, second]}})
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    sensor_module = import_module("custom_components.operations_schedule.sensor")
    original = sensor_module.PlanSensor.async_write_ha_state
    events = []
    hass.bus.async_listen(EVENT, events.append)

    def fail_one(sensor):
        if sensor.runtime.config.id == "household":
            raise RuntimeError("injected snapshot failure")
        original(sensor)

    freezer.move_to("2026-12-30T00:00:00Z")
    with monkeypatch.context() as context:
        context.setattr(sensor_module.PlanSensor, "async_write_ha_state", fail_one)
        await coordinator.async_reconcile()
        await hass.async_block_till_done()
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert hass.states.get("sensor.operations_schedule_garage_plan").state == "1"
        assert [event.data["schedule_id"] for event in events] == ["garage"]
    await coordinator.async_reconcile()
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == "1"
    assert [event.data["schedule_id"] for event in events] == ["garage", "household"]


@pytest.mark.parametrize("after_replace", [False, True], ids=["before-replace", "after-replace"])
async def test_failed_action_recovers_without_claiming_rollback(
    hass, configured, monkeypatch, after_replace
):
    """Expose uncertain failures and publish only the successfully recovered file."""
    events = []
    hass.bus.async_listen(EVENT, events.append)
    module = import_module("custom_components.operations_schedule.plan")
    def fail(*_args):
        raise OSError("injected write failure")
    with monkeypatch.context() as context:
        if after_replace:
            context.setattr("atomicwrites._sync_directory", fail)
        else:
            def fail_before(*_args):
                raise module.PlanStorageError("injected write failure")
            context.setattr(module, "_write", fail_before)
        with pytest.raises(HomeAssistantError, match="outcome uncertain"):
            await call(hass, patch())
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        with pytest.raises(HomeAssistantError, match="unavailable"):
            await call(hass, patch())
    await configured.async_reconcile()
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT).state == ("1" if after_replace else "0")
    assert hass.states.get(MODE).state == ("charging" if after_replace else "not_selected")
    assert [event.data["revision"] for event in events] == ([1] if after_replace else [])


async def test_websocket_returns_response_and_conflict(hass, configured, hass_ws_client):
    """Return real action success and revision conflict through WebSocket."""
    client = await hass_ws_client(hass)
    request = {
        "id": 1, "type": "call_service", "domain": DOMAIN, "service": "update_slots",
        "service_data": patch(), "return_response": True,
    }
    await client.send_json(request)
    result = await client.receive_json()
    assert result["success"]
    assert result["result"]["response"] == {"revision": 1, "applied": 1, "skipped": []}
    await client.send_json({**request, "id": 2})
    result = await client.receive_json()
    assert not result["success"] and "Revision conflict" in result["error"]["message"]


async def test_nonblocking_conflict_is_logged(hass, configured, caplog):
    """Log a queued update failure rather than treating it as a synchronous response."""
    assert await hass.services.async_call(DOMAIN, "update_slots", patch(revision=99)) is None
    await hass.async_block_till_done()
    assert "Revision conflict" in caplog.text
    assert hass.states.get(SNAPSHOT).state == "0"


async def test_action_metadata_and_debug_logging(hass, configured, caplog):
    """Expose action fields and log a commit without recording its payload."""
    from homeassistant.helpers import service

    descriptions = await service.async_get_all_descriptions(hass)
    assert set(descriptions[DOMAIN]["update_slots"]["fields"]) == {
        "schedule_id", "source", "expected_revision", "expected_generation", "changes"
    }
    caplog.set_level(logging.DEBUG, logger="custom_components.operations_schedule.coordinator")
    await call(hass, patch())
    assert "Schedule household committed revision 1" in caplog.text
    assert '"changes"' not in caplog.text


async def test_cancelled_write_waits_and_recovers(hass, configured, monkeypatch):
    """Wait for an interrupted write to finish, then recover without publishing stale data."""
    runtime = configured.schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    with monkeypatch.context() as context:
        context.setattr(runtime.storage, "async_save", delayed)
        task = asyncio.create_task(configured.async_update(
            "household", "manual", 0, patch()["changes"], Context()
        ))
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert hass.states.get(SNAPSHOT).state == "unavailable"
        assert runtime.plan is None and runtime.needs_resync
    await configured.async_reconcile()
    assert hass.states.get(SNAPSHOT).state == "1"
    assert hass.states.get(MODE).state == "charging"


async def test_stopping_during_reconciliation_prevents_update(hass, configured, freezer, monkeypatch):
    """Do not perform an action after shutdown interrupts its preliminary rollover."""
    runtime = configured.schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    freezer.move_to("2026-12-30T00:00:00Z")
    monkeypatch.setattr(runtime.storage, "async_save", delayed)
    task = asyncio.create_task(call(hass, patch()))
    await started.wait()
    configured._stop(Event(EVENT_HOMEASSISTANT_STOP))
    release.set()
    with pytest.raises(HomeAssistantError, match="stopped"):
        await task
    saved = await runtime.storage.async_load()
    assert saved.revision == 1 and not saved.selections["car"]


async def test_snapshot_removed_during_write_recovers(hass, configured, monkeypatch):
    """Report an uncertain outcome if the snapshot disappears while writing."""
    runtime = configured.schedules["household"]
    original = runtime.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(plan):
        started.set()
        await release.wait()
        await original(plan)

    with monkeypatch.context() as context:
        context.setattr(runtime.storage, "async_save", delayed)
        task = asyncio.create_task(call(hass, patch()))
        await started.wait()
        runtime.snapshot_ready = False
        release.set()
        with pytest.raises(HomeAssistantError, match="snapshot removed.*uncertain"):
            await task
        assert runtime.plan is None and runtime.needs_resync
    runtime.snapshot_ready = True
    await configured.async_reconcile()
    assert hass.states.get(SNAPSHOT).state == "1"
    assert hass.states.get(MODE).state == "charging"


async def test_automation_receives_response_and_stops_on_conflict(hass, configured, caplog):
    """Use a real update response in an automation and stop it on a stale revision."""
    automation = {"automation": [{
        "alias": "Schedule update",
        "triggers": [{"trigger": "event", "event_type": "test_update"}],
        "actions": [
            {"action": f"{DOMAIN}.update_slots", "data": patch(), "response_variable": "result"},
            {"event": "test_update_result", "event_data": {"revision": "{{ result.revision }}"}},
        ],
    }]}
    assert await async_setup_component(hass, "automation", automation)
    await hass.async_block_till_done()
    results = []
    hass.bus.async_listen("test_update_result", results.append)
    hass.bus.async_fire("test_update")
    await hass.async_block_till_done()
    assert len(results) == 1 and results[0].data["revision"] == 1
    hass.bus.async_fire("test_update")
    await hass.async_block_till_done()
    assert len(results) == 1 and "Revision conflict" in caplog.text


@pytest.mark.parametrize(
    ("now", "expected"), [("2026-12-28T23:00:00Z", 4320), ("2026-10-24T22:00:00Z", 4356)],
    ids=["ordinary", "fall-dst"],
)
async def test_complete_maximum_plan(hass: HomeAssistant, freezer, hass_ws_client, now, expected):
    """Apply every entry of a maximum-size ordinary or fall-DST plan."""
    client = await hass_ws_client(hass) if expected == 4320 else None
    freezer.move_to(now)
    await hass.config.async_set_time_zone("Europe/Berlin")
    config = schedule()
    config.update(days=5, resolution_minutes=15)
    config["devices"] = [
        {**deepcopy(config["devices"][0]), "id": f"device_{i}", "name": f"Device {i}"}
        for i in range(9)
    ]
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    request = complete(hass, 0, "charging")
    assert sum(len(group["slots"]) for group in request["changes"]) == expected
    if expected == 4320:
        assert client is not None
        await client.send_json({
            "id": 1, "type": "call_service", "domain": DOMAIN, "service": "update_slots",
            "service_data": request, "return_response": True,
        })
        response = await client.receive_json()
        assert response["success"]
        result = response["result"]["response"]
    else:
        result = await call(hass, request)
    assert result == {"revision": 1, "applied": expected, "skipped": []}
    stored = await hass.data[DOMAIN].schedules["household"].storage.async_load()
    assert sum(len(selections) for selections in stored.selections.values()) == expected
