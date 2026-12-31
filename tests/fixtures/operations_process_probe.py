"""Start and stop a separate isolated Home Assistant process for restart tests."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from unittest.mock import patch

from freezegun import freeze_time
from homeassistant import bootstrap, config, loader
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def main() -> None:
    """Bootstrap a real Home Assistant instance and report its sensor states."""
    hass = HomeAssistant(sys.argv[1])
    hass.config.skip_pip = True
    loader.async_setup(hass)
    if len(sys.argv) > 2 and sys.argv[2] == "fail-directory-sync":
        sys.path.insert(0, sys.argv[1])
        from custom_components.operations_schedule import plan

        original_write = plan._write

        def fail_write(path, data):
            with patch("atomicwrites._sync_directory", side_effect=OSError("injected sync failure")):
                original_write(path, data)

        plan._write = fail_write
    configuration = await config.async_hass_config_yaml(hass)
    if await bootstrap.async_from_config_dict(configuration, hass) is None:
        raise RuntimeError("Home Assistant bootstrap failed")
    await hass.async_start()
    await hass.async_block_till_done()
    if len(sys.argv) > 2 and sys.argv[2] == "update":
        await hass.services.async_call(
            "operations_schedule", "update_slots",
            {"schedule_id": "household", "source": "manual", "expected_revision": 8,
             "changes": [{"id": "car", "slots": [
                 {"start": "2026-12-29T12:00:00Z", "mode": "off"}
             ]}]},
            blocking=True,
        )
    if len(sys.argv) > 2 and sys.argv[2] == "reset":
        await hass.data["operations_schedule"].async_reset("household")
    mode = hass.states.get("sensor.operations_schedule_household_car")
    snapshot = hass.states.get("sensor.operations_schedule_household_plan")
    if mode is None or snapshot is None:
        raise RuntimeError("Schedule sensors were not created")
    result = {
        "mode": mode.state,
        "snapshot": snapshot.state,
        "revision": snapshot.attributes.get("revision"),
        "slots": len(snapshot.attributes["devices"][0]["slots"])
        if "devices" in snapshot.attributes else 0,
    }
    if len(sys.argv) > 2 and sys.argv[2] in {"reset", "inspect-generation"}:
        result["generation"] = snapshot.attributes.get("generation")
    print("SCHEDULE_PROBE=" + json.dumps(result), flush=True)
    await hass.async_stop()


with freeze_time("2026-12-29T12:15:00Z", tick=True, real_asyncio=True):
    dt_util.utcnow = lambda: datetime(2026, 12, 29, 12, 15, tzinfo=UTC)
    asyncio.run(main())
