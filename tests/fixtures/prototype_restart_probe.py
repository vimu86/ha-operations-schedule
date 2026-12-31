"""Exercise both synthetic plans across separate Home Assistant processes."""

import asyncio
from datetime import datetime, timezone
import json
import sys

from freezegun import freeze_time
from homeassistant import bootstrap, config, loader
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def main():
    hass = HomeAssistant(sys.argv[1])
    hass.config.skip_pip = True
    loader.async_setup(hass)
    configuration = await config.async_hass_config_yaml(hass)
    if await bootstrap.async_from_config_dict(configuration, hass) is None:
        raise RuntimeError("Home Assistant bootstrap failed")
    await hass.async_start()
    await hass.async_block_till_done()
    try:
        snapshot = hass.states.get("sensor.operations_schedule_household_plan")
        if snapshot is None or "devices" not in snapshot.attributes:
            raise RuntimeError("Schedule snapshot unavailable")
        if sys.argv[2] == "write":
            start = datetime.fromisoformat(snapshot.attributes["start"].replace("Z", "+00:00"))
            current = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
            index = int((current - start).total_seconds() // 3600)
            count = len(snapshot.attributes["devices"][0]["slots"])
            bits = ["0"] * count
            bits[index] = "1"
            await hass.services.async_call(
                "input_text", "set_value",
                {"entity_id": "input_text.charging_schedule_plan",
                 "value": json.dumps({"timestamp": int(start.timestamp()),
                                      "home_battery_charging": "".join(bits),
                                      "car_battery_charging": "".join(bits)}, separators=(",", ":"))},
                blocking=True,
            )
            await hass.services.async_call(
                "operations_schedule", "update_slots",
                {"schedule_id": "household", "source": "manual",
                 "expected_revision": snapshot.attributes["revision"],
                 "changes": [{"id": device, "slots": [
                     {"start": "2026-12-29T12:00:00Z", "mode": "charging"}
                 ]} for device in ("sbh", "car")]},
                blocking=True,
            )
        await hass.async_block_till_done()
        names = (
            "input_text.charging_schedule_plan",
            "binary_sensor.charging_schedule_plan_home",
            "binary_sensor.charging_schedule_plan_car",
            "sensor.operations_schedule_household_home_battery",
            "sensor.operations_schedule_household_car_battery",
        )
        states = {name: hass.states.get(name).state for name in names}
        print("PARITY_RESTART=" + json.dumps(states), flush=True)
    finally:
        await hass.async_stop()


with freeze_time("2026-12-29T12:15:00Z", tick=True, real_asyncio=True):
    dt_util.utcnow = lambda: datetime(2026, 12, 29, 12, 15, tzinfo=timezone.utc)
    asyncio.run(main())
