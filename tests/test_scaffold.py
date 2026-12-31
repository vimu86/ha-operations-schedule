"""Exercise the Operations Schedule development scaffold in Home Assistant."""

import probatio
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from test_configuration import schedule

DOMAIN = "operations_schedule"


async def test_empty_configuration_warns_without_demo_entities(hass: HomeAssistant) -> None:
    """Expose a translated Repairs warning, without creating dummy entities."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids("sensor")
    assert not hass.states.async_entity_ids("switch")
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "no_schedules")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.translation_key == "no_schedules"
    translations = await async_get_translations(hass, "en", "issues", {DOMAIN})
    assert translations["component.operations_schedule.issues.no_schedules.title"]
    assert "configuration.yaml" in translations[
        "component.operations_schedule.issues.no_schedules.description"
    ]


@pytest.mark.parametrize("configured", [False, True])
async def test_remove_legacy_demo_entities(
    hass: HomeAssistant, configured: bool
) -> None:
    """Remove only the legacy demo registry entries, even if renamed or disabled."""
    registry = er.async_get(hass)
    car = registry.async_get_or_create(
        "sensor", DOMAIN, "operations_schedule_demo_car", suggested_object_id="renamed_demo"
    )
    plan = registry.async_get_or_create(
        "sensor", DOMAIN, "operations_schedule_demo_plan",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    other = registry.async_get_or_create("sensor", DOMAIN, "schedule:demo:snapshot")
    other_platform = registry.async_get_or_create(
        "sensor", "other_integration", "operations_schedule_demo_car"
    )
    ir.async_create_issue(
        hass, DOMAIN, "no_schedules", is_fixable=False,
        severity=ir.IssueSeverity.WARNING, translation_key="no_schedules",
    )
    settings = {"schedules": [schedule()]} if configured else {}
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: settings})
    await hass.async_block_till_done()

    assert registry.async_get(car.entity_id) is None
    assert registry.async_get(plan.entity_id) is None
    assert registry.async_get(other.entity_id) is not None
    assert registry.async_get(other_platform.entity_id) is not None
    assert (ir.async_get(hass).async_get_issue(DOMAIN, "no_schedules") is None) == configured
    assert (hass.states.get("sensor.operations_schedule_household_plan") is not None) == configured


async def test_real_schedule_can_reuse_demo_entity_names(hass: HomeAssistant) -> None:
    """Replace legacy demo IDs without removing a real schedule named Demo."""
    registry = er.async_get(hass)
    for suffix in ("car", "plan"):
        registry.async_get_or_create(
            "sensor", DOMAIN, f"operations_schedule_demo_{suffix}",
            suggested_object_id=f"operations_schedule_demo_{suffix}",
        )
    real_schedule = schedule("demo")
    real_schedule["name"] = "Demo"
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [real_schedule]}})
    await hass.async_block_till_done()

    for entity_id, unique_id in (
        ("sensor.operations_schedule_demo_car", "schedule:demo:device:car"),
        ("sensor.operations_schedule_demo_plan", "schedule:demo:snapshot"),
    ):
        entry = registry.async_get(entity_id)
        assert entry is not None and entry.unique_id == unique_id
        assert hass.states.get(entity_id) is not None
    assert ir.async_get(hass).async_get_issue(DOMAIN, "no_schedules") is None


async def test_removed_display_registry_entry_is_preserved(hass: HomeAssistant) -> None:
    """Do not delete an existing display registry entry or create its sensor."""
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        "sensor", DOMAIN, "schedule:household:display:forecast",
        suggested_object_id="old_forecast",
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert registry.async_get(entry.entity_id) is not None
    assert hass.states.get(entry.entity_id) is None


async def test_update_action_rejects_changes(hass: HomeAssistant) -> None:
    """Reject updates when no schedule exists."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="Unknown schedule"):
        await hass.services.async_call(
            DOMAIN, "update_slots",
            {"schedule_id": "demo", "source": "manual", "expected_revision": 0,
             "changes": [{"id": "car", "slots": [{"start": "2026-12-29T14:00:00Z", "mode": "charging"}]}]},
            blocking=True,
        )

    assert not hass.states.async_entity_ids("sensor")


async def test_update_action_requires_schedule_id(hass: HomeAssistant) -> None:
    """Reject update requests without a schedule ID."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN, "update_slots",
            {"source": "manual", "expected_revision": 0, "changes": []},
            blocking=True,
        )


@pytest.mark.parametrize(
    "data",
    [
        {"schedule_id": [], "source": "manual", "expected_revision": 0, "changes": []},
        {"schedule_id": "demo", "source": "manual", "expected_revision": 0,
         "changes": [], "unexpected": True},
    ],
    ids=["invalid-id-type", "unexpected-field"],
)
async def test_update_action_rejects_malformed_data(
    hass: HomeAssistant, data: dict
) -> None:
    """Reject malformed update fields when no schedule exists."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(DOMAIN, "update_slots", data, blocking=True)

    assert not hass.states.async_entity_ids("sensor")


async def test_configuration_rejects_unknown_option(hass: HomeAssistant) -> None:
    """Reject invalid configuration without creating entities or an action."""
    assert not await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"unexpected": True}}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.operations_schedule_demo_plan") is None
    assert not hass.services.has_service(DOMAIN, "update_slots")
