"""Verify scaffold behavior across isolated Home Assistant restarts."""

import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from homeassistant import bootstrap, loader
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    area_registry,
    category_registry,
    device_registry,
    entity_registry,
    floor_registry,
    frame,
    issue_registry,
    label_registry,
    restore_state,
)
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_test_home_assistant
from test_configuration import schedule
from test_plan import BUTTONS, choice, stored_plan

DOMAIN = "operations_schedule"
async def setup_instance(hass: HomeAssistant, settings: dict | None = None) -> None:
    """Load registries from shared test storage and start the scaffold."""
    hass.data.pop(loader.DATA_CUSTOM_COMPONENTS, None)
    frame.async_setup(hass)
    device_registry.async_setup(hass)
    await area_registry.async_load(hass)
    await category_registry.async_load(hass)
    await device_registry.async_load(hass)
    await entity_registry.async_load(hass)
    await floor_registry.async_load(hass)
    await issue_registry.async_load(hass)
    await label_registry.async_load(hass)
    await restore_state.async_load(hass)
    hass.data[bootstrap.DATA_REGISTRIES_LOADED] = None
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: settings or {}})
    await hass.async_block_till_done()


async def test_restart_removes_legacy_demo_and_clears_warning(
    hass_config_dir: str, hass_storage: dict[str, Any]
) -> None:
    """Remove persisted old demo entries and clear the warning after configuration."""
    async with async_test_home_assistant(
        config_dir=hass_config_dir, load_registries=False, initial_state=CoreState.not_running
    ) as first:
        try:
            await setup_instance(first)
            await first.async_start()
            assert not first.states.async_entity_ids("sensor")
            assert issue_registry.async_get(first).async_get_issue(DOMAIN, "no_schedules")
            registry = entity_registry.async_get(first)
            for unique_id in ("operations_schedule_demo_car", "operations_schedule_demo_plan"):
                registry.async_get_or_create("sensor", DOMAIN, unique_id)
            await first.async_block_till_done()
        finally:
            await first.async_stop(force=True)

    assert "core.entity_registry" in hass_storage

    async with async_test_home_assistant(
        config_dir=hass_config_dir, load_registries=False, initial_state=CoreState.not_running
    ) as restarted:
        try:
            await setup_instance(restarted, {"schedules": [schedule()]})
            await restarted.async_start()
            registry = entity_registry.async_get(restarted)
            for unique_id in ("operations_schedule_demo_car", "operations_schedule_demo_plan"):
                assert registry.async_get_entity_id("sensor", DOMAIN, unique_id) is None
            assert restarted.states.get("sensor.operations_schedule_household_plan") is not None
            assert issue_registry.async_get(restarted).async_get_issue(DOMAIN, "no_schedules") is None
        finally:
            await restarted.async_stop(force=True)


def test_reset_generation_survives_full_process_restart(tmp_path: Path) -> None:
    """Keep the reset generation and empty selections across separate HA processes."""
    shutil.copytree(Path(__file__).parents[1] / "custom_components", tmp_path / "custom_components")
    config = schedule()
    config["days"] = 1
    configuration = {
        "homeassistant": {
            "name": "Reset restart test", "latitude": 0, "longitude": 0, "elevation": 0,
            "unit_system": "metric", "time_zone": "UTC",
        },
        DOMAIN: {"schedules": [config]},
    }
    (tmp_path / "configuration.yaml").write_text(yaml.safe_dump(configuration))
    storage = tmp_path / ".storage"
    storage.mkdir()
    plan = stored_plan(config, date(2026, 12, 29), "UTC")
    plan["selections"]["car"][plan["slots"][24]] = choice("charging", "manual")
    path = storage / "operations_schedule.household"
    path.write_text(json.dumps(plan))
    probe = Path(__file__).parent / "fixtures" / "operations_process_probe.py"
    results = []
    for action in ("reset", "inspect-generation"):
        process = subprocess.run(
            [sys.executable, str(probe), str(tmp_path), action],
            capture_output=True, text=True, timeout=120, check=False,
        )
        assert process.returncode == 0, process.stdout + process.stderr
        line = next(line for line in process.stdout.splitlines() if line.startswith("SCHEDULE_PROBE="))
        results.append(json.loads(line.removeprefix("SCHEDULE_PROBE=")))
    assert results[0] == results[1]
    assert results[0]["generation"] and results[0]["mode"] == "not_selected"
    assert json.loads(path.read_text())["selections"]["car"] == {}
    assert list(storage.glob(path.name + "*")) == [path]


@pytest.mark.parametrize("scenario", ["normal", "uncertain-commit", "action"])
def test_full_process_restart_restores_plan_and_entity_registry(
    tmp_path: Path, scenario: str
) -> None:
    """Reload rollover and action writes, including an uncertain commit, across processes."""
    source = Path(__file__).parents[1] / "custom_components"
    shutil.copytree(source, tmp_path / "custom_components")
    config = schedule()
    config.update(days=2, resolution_minutes=30)
    configuration = {
        "homeassistant": {
            "name": "Isolated restart test",
            "latitude": 0,
            "longitude": 0,
            "elevation": 0,
            "unit_system": "metric",
            "time_zone": "UTC",
        },
        DOMAIN: {"schedules": [config]},
    }
    config_path = tmp_path / "configuration.yaml"
    config_path.write_text(yaml.safe_dump(configuration), encoding="utf-8")
    plan = stored_plan(config, date(2026, 12, 28), "UTC")
    plan["selections"]["car"] = {
        start: choice("charging", "manual") for start in plan["slots"]
    }
    storage = tmp_path / ".storage"
    storage.mkdir()
    plan_path = storage / "operations_schedule.household"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    probe = Path(__file__).parent / "fixtures" / "operations_process_probe.py"
    results = []
    registries = []
    for process_index in range(2):
        args = [sys.executable, str(probe), str(tmp_path)]
        if process_index == 0 and scenario == "uncertain-commit":
            args.append("fail-directory-sync")
        if process_index == 0 and scenario == "action":
            args.append("update")
        process = subprocess.run(
            args, capture_output=True, text=True, timeout=120, check=False,
        )
        assert process.returncode == 0, process.stdout + process.stderr
        line = next(line for line in process.stdout.splitlines() if line.startswith("SCHEDULE_PROBE="))
        results.append(json.loads(line.removeprefix("SCHEDULE_PROBE=")))
        registry = json.loads((storage / "core.entity_registry").read_text(encoding="utf-8"))
        registries.append([
            (entry["unique_id"], entry["entity_id"])
            for entry in registry["data"]["entities"]
            if entry["platform"] == DOMAIN
        ])
    expected = ({"mode": "off", "snapshot": "9", "revision": 9, "slots": 96}
                if scenario == "action" else
                {"mode": "charging", "snapshot": "8", "revision": 8, "slots": 96})
    if scenario == "uncertain-commit":
        assert results[0] == {
            "mode": "unavailable", "snapshot": "unavailable", "revision": None, "slots": 0
        }
        assert results[1] == expected
    else:
        assert results[0] == expected
        assert results[1] == expected
    assert {unique_id for unique_id, _ in registries[0]} == {
        "schedule:household:snapshot", "schedule:household:device:car",
        "schedule:household:first_tap_needs_long",
    } | {f"schedule:household:{action}" for action in BUTTONS}
    assert len(registries[0]) == 12
    assert registries[0] == registries[1]
    saved = json.loads(plan_path.read_text(encoding="utf-8"))
    assert saved["revision"] == (9 if scenario == "action" else 8)
    assert set(saved["selections"]["car"]) == {
        start for start in plan["slots"] if start.startswith("2026-12-29")
    }


def test_isolated_install_remove_reinstall_and_restore(tmp_path: Path) -> None:
    """Install, remove, reinstall and roll back a plan across separate HA processes."""
    root = Path(__file__).parents[1]
    source = root / "custom_components/operations_schedule"
    component = tmp_path / "custom_components/operations_schedule"
    configuration = {
        "homeassistant": {
            "name": "Isolated lifecycle test", "latitude": 0, "longitude": 0,
            "elevation": 0, "unit_system": "metric", "time_zone": "UTC",
        }
    }
    config_path = tmp_path / "configuration.yaml"
    storage_path = tmp_path / ".storage/operations_schedule.household"
    probe = Path(__file__).parent / "fixtures/operations_lifecycle_probe.py"

    def run(action: str) -> dict:
        config_path.write_text(yaml.safe_dump(configuration), encoding="utf-8")
        process = subprocess.run(
            [sys.executable, str(probe), str(tmp_path), action],
            capture_output=True, text=True, timeout=120, check=False,
        )
        assert process.returncode == 0, process.stdout + process.stderr
        line = next(line for line in process.stdout.splitlines() if line.startswith("LIFECYCLE_PROBE="))
        return json.loads(line.removeprefix("LIFECYCLE_PROBE="))

    assert run("inspect") == {"service": False, "snapshot": None, "revision": None, "mode": None}
    component.parent.mkdir(exist_ok=True)
    shutil.copytree(source, component, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    configuration[DOMAIN] = {"schedules": [schedule()]}
    expected = {"service": True, "snapshot": "1", "revision": 1, "mode": "charging"}
    assert run("charge") == expected
    backup = storage_path.read_bytes()
    registry = json.loads((tmp_path / ".storage/core.entity_registry").read_text(encoding="utf-8"))
    ids = sorted(
        (entry["unique_id"], entry["entity_id"]) for entry in registry["data"]["entities"]
        if entry["platform"] == DOMAIN
    )
    assert run("inspect") == expected
    assert run("boundary") == {"service": True, "snapshot": "2", "revision": 2, "mode": "off"}
    storage_path.write_bytes(backup)
    assert run("inspect") == expected

    del configuration[DOMAIN]
    shutil.rmtree(component)
    assert run("inspect") == {
        "service": False, "snapshot": "unavailable", "revision": None, "mode": "unavailable"
    }
    assert storage_path.read_bytes() == backup

    shutil.copytree(source, component, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    configuration[DOMAIN] = {"schedules": [schedule()]}
    assert run("inspect") == expected
    registry = json.loads((tmp_path / ".storage/core.entity_registry").read_text(encoding="utf-8"))
    assert sorted(
        (entry["unique_id"], entry["entity_id"]) for entry in registry["data"]["entities"]
        if entry["platform"] == DOMAIN
    ) == ids
    assert run("disable") == {"service": True, "snapshot": "2", "revision": 2, "mode": "off"}
    storage_path.write_bytes(backup)
    assert run("inspect") == expected
