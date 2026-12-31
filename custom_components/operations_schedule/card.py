"""Serve the bundled dashboard card and load it in the frontend."""

import hashlib
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

CARD_URL = "/operations_schedule/operations-schedule-card.js"
CARD_PATH = Path(__file__).parent / "frontend" / "operations-schedule-card.js"


def _digest() -> str:
    return hashlib.sha256(CARD_PATH.read_bytes()).hexdigest()[:12]


async def async_register_card(hass: HomeAssistant, _component: str) -> None:
    """Register the card under a URL that changes with its content."""
    digest = await hass.async_add_executor_job(_digest)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_PATH), cache_headers=True)]
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={digest}")
