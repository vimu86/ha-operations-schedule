"""Verify the YAML entry lifecycle and confirmed plan reset."""

import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from test_configuration import DOMAIN, schedule
from test_updates import call, patch


@pytest.fixture
async def entry_setup(hass: HomeAssistant, freezer):
    """Create two isolated schedules and their shared entry."""
    freezer.move_to("2026-12-29T12:15:00Z")
    await hass.config.async_set_time_zone("UTC")
    first = schedule()
    second = deepcopy(first)
    second["id"] = "other"
    second["name"] = "Other"
    settings = {"schedules": [first, second]}
    Path(hass.config.path("configuration.yaml")).write_text(
        yaml.safe_dump({DOMAIN: settings}), encoding="utf-8"
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: settings})
    await hass.async_block_till_done()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    return entries[0]


async def reset_flow(hass: HomeAssistant, entry, schedule_id="household", confirm=True):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"schedule_id": schedule_id}
    )
    assert flow["step_id"] == "confirm"
    return await hass.config_entries.options.async_configure(
        flow["flow_id"], {"confirm": confirm}
    )


async def test_yaml_only_upgrade_preserves_registry_identity(hass, freezer):
    """Adopt a previously registered YAML sensor without creating a duplicate."""
    freezer.move_to("2026-12-29T12:15:00Z")
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor", DOMAIN, "schedule:household:snapshot", suggested_object_id="old_schedule_plan"
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    restored = registry.async_get(old.entity_id)
    assert restored.unique_id == old.unique_id
    assert restored.config_entry_id == entry.entry_id
    assert hass.states.get(old.entity_id) is not None


async def test_reload_preserves_plan_and_entity_ids(hass, entry_setup):
    """Reload unchanged YAML without resetting data or duplicating the entry."""
    await call(hass, patch())
    coordinator = entry_setup.runtime_data
    path = Path(coordinator.schedules["household"].storage.path)
    before = path.read_bytes()
    ids = sorted(hass.states.async_entity_ids("sensor"))
    assert await hass.config_entries.async_reload(entry_setup.entry_id)
    await hass.async_block_till_done()
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert sorted(hass.states.async_entity_ids("sensor")) == ids
    assert path.read_bytes() == before
    assert entry_setup.runtime_data.schedules["household"].plan.revision == 1


async def test_reload_applies_changed_yaml(hass, entry_setup):
    """Reconcile a real YAML change while retaining unrelated schedule data."""
    coordinator = entry_setup.runtime_data
    other = Path(coordinator.schedules["other"].storage.path)
    before = other.read_bytes()
    settings = yaml.safe_load(Path(hass.config.path("configuration.yaml")).read_text())
    settings[DOMAIN]["schedules"][0]["days"] = 2
    Path(hass.config.path("configuration.yaml")).write_text(yaml.safe_dump(settings))
    assert await hass.config_entries.async_reload(entry_setup.entry_id)
    assert entry_setup.runtime_data.schedules["household"].config.days == 2
    assert other.read_bytes() == before


async def test_non_admin_cannot_start_or_confirm_reset(
    hass, entry_setup, hass_client, hass_read_only_access_token
):
    """Enforce authorization at both native options-flow HTTP endpoints."""
    assert await async_setup_component(hass, "config", {})
    admin = await hass_client()
    reader = await hass_client(hass_read_only_access_token)
    path = Path(entry_setup.runtime_data.schedules["household"].storage.path)
    before = path.read_bytes()
    url = "/api/config/config_entries/options/flow"
    response = await reader.post(url, json={"handler": entry_setup.entry_id})
    assert response.status == 401
    response = await admin.post(url, json={"handler": entry_setup.entry_id})
    assert response.status == 200
    flow = await response.json()
    flow_url = f"{url}/{flow['flow_id']}"
    response = await reader.post(flow_url, json={"schedule_id": "household"})
    assert response.status == 401
    response = await admin.post(flow_url, json={"schedule_id": "household"})
    assert response.status == 200
    response = await reader.post(flow_url, json={"confirm": True})
    assert response.status == 401
    assert path.read_bytes() == before
    response = await admin.post(flow_url, json={"confirm": True})
    assert response.status == 200
    assert (await response.json())["type"] == "create_entry"
    assert path.read_bytes() != before


async def test_invalid_schedule_is_rejected(hass, entry_setup):
    """Reject an invalid selector value without modifying any stored plan."""
    item = entry_setup.runtime_data.schedules["household"]
    path = Path(item.storage.path)
    before = path.read_bytes()
    flow = await hass.config_entries.options.async_init(entry_setup.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"schedule_id": "not_configured"},
        )
    assert path.read_bytes() == before


async def test_failed_unload_restores_running_coordinator(hass, entry_setup, monkeypatch):
    """Keep the original entry functional if sensor platform unload fails."""
    from custom_components.operations_schedule import async_unload_entry

    coordinator = entry_setup.runtime_data

    async def fail_unload(_entry, _platforms):
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", fail_unload)
    assert not await async_unload_entry(hass, entry_setup)
    assert coordinator is hass.data[DOMAIN]
    assert (await call(hass, patch()))["revision"] == 1


async def test_reset_requires_confirmation_and_preserves_other_schedule(hass, entry_setup):
    """Confirming one reset keeps no copy and rejects pre-reset edits."""
    await call(hass, patch())
    coordinator = entry_setup.runtime_data
    target = Path(coordinator.schedules["household"].storage.path)
    other = Path(coordinator.schedules["other"].storage.path)
    original, untouched = target.read_bytes(), other.read_bytes()
    events = []
    hass.bus.async_listen("operations_schedule_plan_changed", lambda event: events.append(event.data))
    cancelled = await reset_flow(hass, entry_setup, confirm=False)
    assert cancelled["type"] is FlowResultType.ABORT
    assert target.read_bytes() == original
    result = await reset_flow(hass, entry_setup)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert other.read_bytes() == untouched
    assert list(target.parent.glob(target.name + "*")) == [target]
    item = coordinator.schedules["household"]
    assert item.plan.revision == 2 and not item.plan.selections["car"]
    assert events[-1]["source"] == "reset"
    assert events[-1]["generation"] == item.plan.generation
    assert (await item.storage.async_load()).generation == item.plan.generation
    with pytest.raises(HomeAssistantError, match="Revision conflict"):
        await call(hass, patch(revision=2))
    request = patch(revision=2)
    request["expected_generation"] = item.plan.generation
    assert (await call(hass, request))["revision"] == 3


async def test_reset_unreadable_plan_without_reusing_old_requests(hass, entry_setup):
    """Reset a plan with an unknown stored field and reject earlier requests."""
    coordinator = entry_setup.runtime_data
    item = coordinator.schedules["household"]
    path = Path(item.storage.path)
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["config"]["devices"][0]["unknown_field"] = "off"
    path.write_text(json.dumps(stored), encoding="utf-8")
    item.loaded = False
    await coordinator.async_reconcile()
    assert item.state is None
    result = await reset_flow(hass, entry_setup)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert item.plan.revision == 0 and item.plan.generation
    with pytest.raises(HomeAssistantError, match="Revision conflict"):
        await call(hass, patch(revision=0))
    assert (await item.storage.async_load()).generation == item.plan.generation


async def test_reset_malformed_json(hass, entry_setup):
    """Explicitly reset a plan containing malformed JSON."""
    item = entry_setup.runtime_data.schedules["household"]
    path = Path(item.storage.path)
    path.write_bytes(b'{"revision":')
    item.loaded = False
    await entry_setup.runtime_data.async_reconcile()
    assert item.state is None
    assert (await reset_flow(hass, entry_setup))["type"] is FlowResultType.CREATE_ENTRY
    assert item.plan.generation


async def test_failed_write_keeps_original_plan(hass, entry_setup, monkeypatch):
    """Keep the original file when replacement fails."""
    from custom_components.operations_schedule.plan import PlanStorageError

    item = entry_setup.runtime_data.schedules["household"]
    path = Path(item.storage.path)
    before = path.read_bytes()

    async def fail(_plan):
        raise PlanStorageError("write failed")

    monkeypatch.setattr(item.storage, "async_save", fail)
    result = await reset_flow(hass, entry_setup)
    assert result["errors"]["base"] == "reset_failed"
    assert path.read_bytes() == before
    assert item.state is None


async def test_failed_read_does_not_replace_storage(hass, entry_setup, monkeypatch):
    """Keep the original plan if the reset cannot read storage."""
    from custom_components.operations_schedule.plan import PlanStorageError

    item = entry_setup.runtime_data.schedules["household"]
    path = Path(item.storage.path)
    before = path.read_bytes()

    async def fail():
        raise PlanStorageError("read failed")

    monkeypatch.setattr(item.storage, "async_load", fail)
    result = await reset_flow(hass, entry_setup)
    assert result["errors"]["base"] == "reset_failed"
    assert path.read_bytes() == before


async def test_failed_publication_reports_saved_reset(hass, entry_setup):
    """Suppress reset success and events until failed sensor publication recovers."""
    coordinator = entry_setup.runtime_data
    item = coordinator.schedules["household"]
    events = []
    hass.bus.async_listen("operations_schedule_plan_changed", lambda event: events.append(event.data))

    def fail():
        raise ValueError("publication failed")

    unsubscribe = coordinator.async_subscribe("household", fail)
    result = await reset_flow(hass, entry_setup)
    assert result["errors"]["base"] == "reset_failed"
    assert item.state is None
    assert (await item.storage.async_load()).generation
    await hass.async_block_till_done()
    assert not events
    unsubscribe()
    await coordinator.async_reconcile()
    assert item.state is not None


async def test_reload_waits_for_inflight_reset(hass, entry_setup, monkeypatch):
    """Wait for a reset write before reloading its persisted generation."""
    coordinator = entry_setup.runtime_data
    item = coordinator.schedules["household"]
    save = item.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_save(plan):
        started.set()
        await release.wait()
        await save(plan)

    monkeypatch.setattr(item.storage, "async_save", slow_save)
    reset = asyncio.create_task(coordinator.async_reset("household"))
    await started.wait()
    reload = asyncio.create_task(hass.config_entries.async_reload(entry_setup.entry_id))
    for _ in range(50):
        if coordinator._stopped:
            break
        await asyncio.sleep(0)
    assert coordinator._stopped and not reload.done()
    release.set()
    with pytest.raises(HomeAssistantError, match="Stopped during reset"):
        await reset
    assert await reload
    saved = await entry_setup.runtime_data.schedules["household"].storage.async_load()
    assert saved.generation == entry_setup.runtime_data.schedules["household"].plan.generation


async def test_cancelled_reset_waits_for_write_and_rejects_stale_action(
    hass, entry_setup, monkeypatch
):
    """Serialize a cancelled in-flight reset with edits and retain its generation."""
    item = entry_setup.runtime_data.schedules["household"]
    coordinator = entry_setup.runtime_data
    save = item.storage.async_save
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_save(plan):
        started.set()
        await release.wait()
        await save(plan)

    monkeypatch.setattr(item.storage, "async_save", slow_save)
    reset = asyncio.create_task(coordinator.async_reset("household"))
    await started.wait()
    edit = asyncio.create_task(call(hass, patch()))
    reset.cancel()
    await asyncio.sleep(0)
    assert not reset.done() and not edit.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await reset
    with pytest.raises(HomeAssistantError, match="Revision conflict"):
        await edit
    generation = item.plan.generation
    assert generation and (await item.storage.async_load()).generation == generation
    assert await hass.config_entries.async_reload(entry_setup.entry_id)
    assert entry_setup.runtime_data.schedules["household"].plan.generation == generation


@pytest.mark.parametrize("contents", ["operations_schedule: [", "other: {}"])
async def test_reload_bad_or_missing_yaml_keeps_storage(hass, entry_setup, contents):
    """Leave plans intact and report failure when reload YAML cannot be used."""
    path = Path(entry_setup.runtime_data.schedules["household"].storage.path)
    before = path.read_bytes()
    Path(hass.config.path("configuration.yaml")).write_text(contents, encoding="utf-8")
    assert not await hass.config_entries.async_reload(entry_setup.entry_id)
    assert path.read_bytes() == before
