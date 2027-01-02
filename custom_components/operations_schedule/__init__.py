"""Isolated Operations Schedule development integration."""

import probatio
from homeassistant import config as config_util
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_when_setup

from .card import async_register_card
from .config import normalize_schedules, normalize_snapshots, validate_domain
from .coordinator import ScheduleCoordinator
from .snapshots import SNAPSHOTS, SnapshotManager

DOMAIN = "operations_schedule"
NO_SCHEDULES_ISSUE = "no_schedules"
LEGACY_DEMO_IDS = ("operations_schedule_demo_car", "operations_schedule_demo_plan")
STARTUP_CONFIG = f"{DOMAIN}_startup_config"
PLATFORMS = [Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]

CONFIG_SCHEMA = probatio.Schema(
    {probatio.Optional(DOMAIN): validate_domain}, extra=probatio.ALLOW_EXTRA
)


def _revision(value: object) -> int:
    if type(value) is not int or value < 0:
        raise probatio.Invalid("expected_revision must be a non-negative integer")
    return value


def _changes(value: object) -> list:
    if not isinstance(value, list):
        raise probatio.Invalid("changes must be a list")
    return value


UPDATE_SCHEMA = probatio.Schema(
    {
        probatio.Required("schedule_id"): cv.string,
        probatio.Required("source"): probatio.In(("manual", "algorithm")),
        probatio.Required("expected_revision"): _revision,
        probatio.Optional("expected_generation"): cv.string,
        probatio.Required("changes"): _changes,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Import YAML configuration into a single UI entry."""
    hass.data[STARTUP_CONFIG] = config.get(DOMAIN, {})
    async_when_setup(hass, "frontend", async_register_card)
    if not hass.config_entries.async_entries(DOMAIN):
        hass.async_create_task(
            hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_IMPORT}, data={})
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Load schedules and expose their entities and update action."""
    if STARTUP_CONFIG in hass.data:
        settings = hass.data.pop(STARTUP_CONFIG)
    else:
        try:
            config = await config_util.async_hass_config_yaml(hass)
            if DOMAIN not in config:
                raise ConfigEntryNotReady(
                    "Operations Schedule YAML is missing; existing plans were not changed"
                )
            settings = validate_domain(config[DOMAIN])
        except (probatio.Invalid, config_util.HomeAssistantError) as err:
            raise ConfigEntryNotReady(f"Cannot reload Operations Schedule YAML: {err}") from err
    schedules = normalize_schedules(settings)
    coordinator = ScheduleCoordinator(hass, schedules)
    await coordinator.async_start()
    snapshots = SnapshotManager(hass, coordinator, normalize_snapshots(settings))
    await snapshots.async_load()
    hass.data[DOMAIN] = coordinator
    hass.data[SNAPSHOTS] = snapshots
    entry.runtime_data = coordinator

    registry = er.async_get(hass)
    for unique_id in LEGACY_DEMO_IDS:
        entity_id = registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        if entity_id is not None:
            registry.async_remove(entity_id)

    if schedules:
        ir.async_delete_issue(hass, DOMAIN, NO_SCHEDULES_ISSUE)
    else:
        ir.async_create_issue(
            hass, DOMAIN, NO_SCHEDULES_ISSUE,
            is_fixable=False, severity=ir.IssueSeverity.WARNING,
            translation_key=NO_SCHEDULES_ISSUE,
        )

    async def async_update_slots(call: ServiceCall) -> dict:
        return await coordinator.async_update(
            call.data["schedule_id"], call.data["source"], call.data["expected_revision"],
            call.data["changes"], call.context, call.data.get("expected_generation"),
        )

    hass.services.async_register(
        DOMAIN, "update_slots", async_update_slots, schema=UPDATE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    forwarded = False
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        forwarded = True
        entry.async_on_unload(snapshots.async_start())
    finally:
        if not forwarded:
            await coordinator.async_stop()
            hass.services.async_remove(DOMAIN, "update_slots")
            hass.data.pop(DOMAIN, None)
            hass.data.pop(SNAPSHOTS, None)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop the coordinator and unload entry entities."""
    coordinator: ScheduleCoordinator = entry.runtime_data
    await coordinator.async_stop()
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await coordinator.async_start()
        return False
    hass.services.async_remove(DOMAIN, "update_slots")
    hass.data.pop(DOMAIN, None)
    hass.data.pop(SNAPSHOTS, None)
    return True
