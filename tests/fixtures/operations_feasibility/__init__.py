"""Test-only YAML setup spike, not the Operations Schedule integration."""

import probatio

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.discovery import async_load_platform

DOMAIN = "operations_feasibility"

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required("schedules"): [
                    {
                        probatio.Required("id"): cv.slug,
                        probatio.Required("device"): cv.slug,
                    }
                ],
                probatio.Optional("snapshot", default=False): bool,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Discover the test sensor platform with the configured schedules."""
    hass.async_create_task(
        async_load_platform(
            hass, Platform.SENSOR, DOMAIN, config[DOMAIN], config
        )
    )
    return True
