"""Exercise schedule configuration in the isolated integration."""

from copy import deepcopy
from importlib import import_module

import probatio
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import parse_yaml

DOMAIN = "operations_schedule"


def schedule(schedule_id: str = "household") -> dict:
    """Create one valid synthetic schedule."""
    return {
        "id": schedule_id,
        "name": "Household",
        "resolution_minutes": 30,
        "days": 3,
        "devices": [
            {
                "id": "car",
                "name": "Car",
                "modes": [
                    {"id": "off", "name": "Disabled"},
                    {"id": "charging", "name": "Charging"},
                ],
            }
        ],
    }


@pytest.fixture
async def config_module(hass: HomeAssistant):
    """Load the integration in its isolated test configuration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()
    return import_module("custom_components.operations_schedule.config")


async def test_multiple_schedules_are_normalized(config_module) -> None:
    """Normalize independent schedules with stable IDs and configured modes."""
    second = schedule("garage")
    second["devices"][0]["name"] = "Second car"
    data = {"schedules": [schedule(), second]}
    configs = config_module.normalize_schedules(config_module.validate_domain(data))
    assert [item.id for item in configs] == ["household", "garage"]
    assert configs[0].devices[0].id == configs[1].devices[0].id == "car"
    assert configs[0].devices[0].modes[1].id == "charging"
    assert config_module.NOT_SELECTED not in {
        mode.id for mode in configs[0].devices[0].modes
    }
    reordered_keys = {"schedules": [dict(reversed(list(schedule().items()))), second]}
    assert configs == config_module.normalize_schedules(
        config_module.validate_domain(reordered_keys)
    )


async def test_configuration_supports_maximum_limits(config_module) -> None:
    """Accept nine devices, nine modes, five days and 15-minute slots."""
    item = schedule()
    item["days"] = 5
    item["resolution_minutes"] = 15
    item["devices"] = [
        {
            "id": f"device_{i}",
            "name": f"Device {i}",
            "modes": [
                {"id": "off" if j == 0 else f"mode_{j}", "name": f"Mode {j}"}
                for j in range(9)
            ],
        }
        for i in range(9)
    ]
    (result,) = config_module.normalize_schedules(
        config_module.validate_domain({"schedules": [item]})
    )
    assert len(result.devices) == 9
    assert all(len(device.modes) == 9 for device in result.devices)
    assert result.days == 5 and result.resolution_minutes == 15


async def test_device_does_not_need_an_off_mode(config_module) -> None:
    """A device can have only a charging mode, besides the implicit unset state."""
    item = schedule()
    item["devices"][0]["modes"] = [{"id": "charging", "name": "Charging"}]
    (result,) = config_module.normalize_schedules(
        config_module.validate_domain({"schedules": [item]})
    )
    assert [mode.id for mode in result.devices[0].modes] == ["charging"]


def invalid_configurations():
    """Describe independent invalid schedule configurations."""
    base = schedule()
    cases = []

    def add(name, mutation, message):
        item = deepcopy(base)
        mutation(item)
        cases.append(pytest.param({"schedules": [item]}, message, id=name))

    add("invalid-resolution", lambda x: x.update(resolution_minutes=20), "resolution")
    add("float-resolution", lambda x: x.update(resolution_minutes=30.0), "resolution")
    add("zero-days", lambda x: x.update(days=0), "days")
    add("six-days", lambda x: x.update(days=6), "days")
    add("boolean-days", lambda x: x.update(days=True), "days")
    add("invalid-id", lambda x: x.update(id="Bad ID"), "slug")
    add("empty-name", lambda x: x.update(name=" "), "Name")
    add("missing-devices", lambda x: x.pop("devices"), "devices")
    add("unknown-field", lambda x: x.update(extra=True), "extra")
    add(
        "removed-display-templates",
        lambda x: x.update(display_templates=[]),
        "display_templates were removed; move templates to card columns",
    )
    add("no-devices", lambda x: x.update(devices=[]), "1 to 9 devices")
    add(
        "ten-devices",
        lambda x: x.update(
            devices=[{**deepcopy(x["devices"][0]), "id": f"device_{i}"} for i in range(10)]
        ),
        "1 to 9 devices",
    )
    add(
        "duplicate-device",
        lambda x: x["devices"].append(deepcopy(x["devices"][0])),
        "Duplicate device",
    )
    add("no-modes", lambda x: x["devices"][0].update(modes=[]), "1 to 9 modes")
    add(
        "ten-modes",
        lambda x: x["devices"][0].update(
            modes=[{"id": f"mode_{i}", "name": str(i)} for i in range(10)]
        ),
        "1 to 9 modes",
    )
    add(
        "duplicate-mode",
        lambda x: x["devices"][0]["modes"].append(
            deepcopy(x["devices"][0]["modes"][0])
        ),
        "Duplicate mode",
    )
    add(
        "removed-disabled-mode",
        lambda x: x["devices"][0].update(disabled_mode="off"),
        "disabled_mode",
    )
    add(
        "reserved-mode",
        lambda x: x["devices"][0]["modes"].append(
            {"id": "not_selected", "name": "Not selected"}
        ),
        "reserved",
    )
    for mode_id in ("unknown", "unavailable"):
        add(
            f"reserved-{mode_id}",
            lambda x, mode_id=mode_id: x["devices"][0]["modes"].append(
                {"id": mode_id, "name": "Reserved"}
            ),
            "reserved",
        )
    add(
        "mode-too-long",
        lambda x: x["devices"][0]["modes"].append(
            {"id": "x" * 256, "name": "Too long"}
        ),
        "255 characters",
    )
    add(
        "yaml-boolean-id",
        lambda x: x["devices"][0]["modes"][0].update(id=False),
        "ID",
    )
    cases.extend(
        [
            pytest.param({"schedules": []}, "at least one", id="no-schedules"),
            pytest.param(
                {"schedules": [base, deepcopy(base)]},
                "Duplicate schedule",
                id="duplicate-schedule",
            ),
        ]
    )
    return cases


@pytest.mark.parametrize(("data", "message"), invalid_configurations())
async def test_invalid_configuration_reports_errors(config_module, data, message) -> None:
    """Reject invalid configuration with a useful validation error."""
    with pytest.raises(probatio.Invalid, match=message):
        config_module.validate_domain(data)


async def test_yaml_setup_creates_independent_time_models(hass: HomeAssistant) -> None:
    """Load multiple configured schedules into independent live time models."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"schedules": [schedule(), schedule("garage")]}}
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN]
    assert set(coordinator.schedules) == {"household", "garage"}
    for runtime in coordinator.schedules.values():
        assert runtime.state is not None
        assert len(runtime.state.days) == 3
        assert runtime.state.time_zone == hass.config.time_zone
        assert runtime.error is None
    snapshots = [
        state for state in hass.states.async_all("sensor")
        if "devices" in state.attributes
    ]
    assert {state.attributes["schedule_id"] for state in snapshots} == {"household", "garage"}
    assert hass.states.get("sensor.operations_schedule_demo_plan") is None


async def test_real_yaml_loads_configured_schedule(hass: HomeAssistant) -> None:
    """Load a schedule parsed by Home Assistant's actual YAML loader."""
    data = parse_yaml(
        """
operations_schedule:
  schedules:
    - id: household
      name: Household
      resolution_minutes: 30
      days: 3
      devices:
        - id: car
          name: Car
          modes:
            - id: "off"
              name: Disabled
            - id: charging
              name: Charging
"""
    )
    assert isinstance(data, dict)
    assert await async_setup_component(hass, DOMAIN, data)
    await hass.async_block_till_done()
    runtime = hass.data[DOMAIN].schedules["household"]
    assert runtime.config.devices[0].modes[0].id == "off"
    assert runtime.state is not None


async def test_yaml_setup_rejects_bad_schedule(hass: HomeAssistant) -> None:
    """Reject invalid schedules before exposing entities or actions."""
    bad = schedule()
    bad["devices"][0]["modes"] = []
    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [bad]}})
    await hass.async_block_till_done()
    assert DOMAIN not in hass.data
    assert not hass.services.has_service(DOMAIN, "update_slots")
    assert hass.states.get("sensor.operations_schedule_demo_plan") is None
