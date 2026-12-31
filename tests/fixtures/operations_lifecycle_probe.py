"""Probe installation and removal in a separate Home Assistant process."""

import asyncio
from datetime import datetime, timezone
import json
import sys

from freezegun import freeze_time
from homeassistant import bootstrap, config, loader
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def main() -> None:
    hass = HomeAssistant(sys.argv[1])
    hass.config.skip_pip = True
    loader.async_setup(hass)
    configuration = await config.async_hass_config_yaml(hass)
    if await bootstrap.async_from_config_dict(configuration, hass) is None:
        raise RuntimeError("Home Assistant bootstrap failed")
    await hass.async_start()
    await hass.async_block_till_done()
    try:
        domain = "operations_schedule"
        snapshot_id = "sensor.operations_schedule_household_plan"
        mode_id = "sensor.operations_schedule_household_car"
        action = sys.argv[2]
        snapshot = hass.states.get(snapshot_id)
        if action == "boundary":
            before = hass.states.get(mode_id)
            if dt_util.utcnow() >= datetime(2026, 12, 29, 12, 30, tzinfo=timezone.utc) or (
                before is None or before.state != "charging"
            ):
                raise RuntimeError("Boundary probe did not start in the charging slot")
        if action in ("charge", "disable", "boundary"):
            if snapshot is None or "revision" not in snapshot.attributes:
                raise RuntimeError("Schedule snapshot unavailable")
            await hass.services.async_call(
                domain, "update_slots",
                {"schedule_id": "household", "source": "manual",
                 "expected_revision": snapshot.attributes["revision"],
                 "changes": [{"id": "car", "slots": [{
                     "start": (
                         "2026-12-29T12:30:00Z" if action == "boundary"
                         else "2026-12-29T12:00:00Z"
                     ),
                     "mode": "charging" if action == "charge" else "off",
                 }]}]},
                blocking=True,
            )
            await hass.async_block_till_done()
            snapshot = hass.states.get(snapshot_id)
        if action == "boundary":
            boundary = datetime(2026, 12, 29, 12, 30, tzinfo=timezone.utc)
            if dt_util.utcnow() >= boundary or hass.states.get(mode_id).state != "charging":
                raise RuntimeError("Boundary occurred before the future slot was saved")
            await asyncio.sleep(max(0, (boundary - dt_util.utcnow()).total_seconds()) + 1)
            await hass.async_block_till_done()
            snapshot = hass.states.get(snapshot_id)
        mode = hass.states.get(mode_id)
        print("LIFECYCLE_PROBE=" + json.dumps({
            "service": hass.services.has_service(domain, "update_slots"),
            "snapshot": snapshot.state if snapshot else None,
            "revision": snapshot.attributes.get("revision") if snapshot else None,
            "mode": mode.state if mode else None,
        }), flush=True)
    finally:
        await hass.async_stop()


start = "2026-12-29T12:29:40Z" if sys.argv[2] == "boundary" else "2026-12-29T12:15:00Z"
with freeze_time(start, tick=True, real_asyncio=True):
    dt_util.utcnow = lambda: datetime.now(timezone.utc)
    asyncio.run(main())
