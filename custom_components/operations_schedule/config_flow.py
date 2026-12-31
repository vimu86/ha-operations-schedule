"""Configuration flow for the YAML-backed integration."""

import logging
from typing import Any

import probatio
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from . import DOMAIN
from .coordinator import ScheduleCoordinator

_LOGGER = logging.getLogger(__name__)


class OperationsScheduleConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create one entry for the YAML-configured schedules."""

    VERSION = 1

    async def async_step_import(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Create the entry for YAML configuration."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="Operations Schedule", data={})

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Create the entry from the integrations page."""
        return await self.async_step_import({})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        """Offer the administrator-only reset workflow."""
        return OperationsScheduleOptionsFlow()


class OperationsScheduleOptionsFlow(config_entries.OptionsFlow):
    """Select and explicitly confirm a single schedule reset."""

    _schedule_id: str | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        coordinator: ScheduleCoordinator = self.config_entry.runtime_data
        schedules = {key: item.config.name for key, item in coordinator.schedules.items()}
        if not schedules:
            return self.async_abort(reason="no_schedules")
        if user_input is not None:
            schedule_id = user_input["schedule_id"]
            if schedule_id not in schedules:
                return self.async_abort(reason="invalid_schedule")
            self._schedule_id = schedule_id
            return await self.async_step_confirm()
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema({probatio.Required("schedule_id"): probatio.In(schedules)}),
        )

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        coordinator: ScheduleCoordinator = self.config_entry.runtime_data
        item = coordinator.schedules.get(self._schedule_id or "")
        if item is None:
            return self.async_abort(reason="invalid_schedule")
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input["confirm"]:
                return self.async_abort(reason="cancelled")
            try:
                await coordinator.async_reset(item.config.id)
            except HomeAssistantError as err:
                _LOGGER.error("Reset of schedule %s failed: %s", item.config.id, err)
                errors["base"] = "reset_failed"
            else:
                return self.async_create_entry(title="", data={})
        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({probatio.Required("confirm", default=False): bool}),
            description_placeholders={"schedule": item.config.name, "schedule_id": item.config.id},
            errors=errors,
        )
