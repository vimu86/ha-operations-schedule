"""Synthetic, test-only display provider matching the charging prototype."""

from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import math
import logging

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_UNAVAILABLE
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_utc_time_change
from homeassistant.util import dt as dt_util

SNAPSHOT = "sensor.operations_schedule_household_plan"
DAY_AHEAD = "sensor.epex_spot_data_final_price"
FORECAST = "sensor.epex_price_prediction_hourly_endprice"
HISTORY = "sensor.parity_history"
HOME_SOC = "sensor.parity_home_soc"
CAR_SOC = "sensor.parity_car_soc"
HOME_POWER = "number.parity_home_power"
CAR_POWER = "sensor.parity_car_power"
OUTPUTS = ("sensor.parity_price", "sensor.parity_home", "sensor.parity_car")
_LOGGER = logging.getLogger(__name__)


def _fixed(value, digits):
    """Match JavaScript's fixed-decimal formatting of a binary float."""
    quantum = Decimal(1).scaleb(-digits)
    return format(Decimal.from_float(float(value)).quantize(quantum, rounding=ROUND_HALF_UP), "f")


def _short(value):
    text = _fixed(value, 1)
    return text.removesuffix(".0")


def _prices(state):
    result, duplicate = {}, set()
    for row in state.attributes["hourly"]:
        if not isinstance(row, dict):
            continue
        stamp, price = row.get("s"), row.get("t")
        if type(stamp) is not int or type(price) not in (int, float) or not math.isfinite(price):
            continue
        if stamp in result or stamp in duplicate:
            result.pop(stamp, None)
            duplicate.add(stamp)
        else:
            result[stamp] = price
    return result


def _history(rows, instant):
    latest = None
    for row in rows:
        stamp = row["lc"]
        if stamp <= instant and (latest is None or stamp > latest["lc"]):
            latest = row
    if latest is None:
        return None
    value = float(latest["s"])
    if not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("Historical SOC must be between 0 and 100")
    return value


def _format_soc(percent, capacity, gain=None):
    if percent is None:
        return "—"
    text = f"{_short(percent)}%"
    if gain is not None and capacity is not None:
        text += f" (+{_short(gain / capacity * 100)}%)"
    if capacity is not None:
        text += f" · {_fixed(capacity * percent / 100, 2)} kWh"
        if gain is not None:
            text += f" (+{_fixed(gain, 2)} kWh)"
    return text


def _soc_values(slots, start, current, live, capacity, power, rows):
    if not math.isfinite(live) or not 0 <= live <= 100:
        raise ValueError("SOC must be between 0 and 100")
    if power is not None and (not math.isfinite(power) or power < 0):
        raise ValueError("Charging power must be a nonnegative finite number")
    projected = live
    result = []
    for index, slot in enumerate(slots):
        instant = start + index * 3600
        if instant < current:
            result.append(_format_soc(_history(rows, instant), capacity))
            continue
        gain = None
        if slot["mode"] == "charging" and capacity is not None and power is not None:
            gain = min(power / 1000, max(0, capacity * (100 - projected) / 100))
        result.append(_format_soc(projected, capacity, gain))
        if gain is not None:
            projected = min(100, projected + gain / capacity * 100)
    return result


async def async_setup(hass, config):
    """Publish comparison-only series from real state changes and a synthetic history source."""
    options = config.get("operations_parity", {})
    car_capacity = options.get("car_capacity_kwh", 60)
    car_power_entity = CAR_POWER if car_capacity is not None else None
    dependencies = [SNAPSHOT, DAY_AHEAD, FORECAST, HISTORY, HOME_SOC, CAR_SOC, HOME_POWER]
    if car_power_entity:
        dependencies.append(car_power_entity)

    def publish():
        states = {entity_id: hass.states.get(entity_id) for entity_id in dependencies}
        if any(state is None or state.state in ("unknown", "unavailable") for state in states.values()):
            for entity_id in OUTPUTS:
                hass.states.async_set(entity_id, STATE_UNAVAILABLE)
            return
        snapshot = states[SNAPSHOT].attributes
        start = dt_util.parse_datetime(snapshot["start"])
        if start is None or snapshot["resolution_minutes"] != 60:
            raise ValueError("Parity provider requires an hourly UTC schedule")
        start_timestamp = int(start.timestamp())
        current_timestamp = int(dt_util.utcnow().timestamp())
        current = start_timestamp + ((current_timestamp - start_timestamp) // 3600) * 3600
        devices = {device["id"]: device["slots"] for device in snapshot["devices"]}
        day_ahead = _prices(states[DAY_AHEAD])
        forecast = _prices(states[FORECAST])
        prices = []
        for index in range(len(devices["sbh"])):
            instant = start_timestamp + index * 3600
            if instant in day_ahead:
                prices.append(_fixed(day_ahead[instant], 2))
            elif instant in forecast:
                prices.append(f"{_fixed(forecast[instant], 2)}*")
            else:
                prices.append("—")
        history = states[HISTORY].attributes
        home = _soc_values(devices["sbh"], start_timestamp, current, float(states[HOME_SOC].state),
                           20, float(states[HOME_POWER].state), history["home"])
        car = _soc_values(devices["car"], start_timestamp, current, float(states[CAR_SOC].state),
                          car_capacity, float(states[CAR_POWER].state) if car_power_entity else None,
                          history["car"])
        for entity_id, values in zip(OUTPUTS, (prices, home, car), strict=True):
            hass.states.async_set(entity_id, "ready", {"series": {
                "start": snapshot["start"], "resolution_minutes": 60, "values": values,
            }})

    @callback
    def update(_event=None):
        try:
            publish()
        except (KeyError, TypeError, ValueError, OverflowError):
            _LOGGER.exception("Cannot calculate parity series from invalid inputs")
            for entity_id in OUTPUTS:
                hass.states.async_set(entity_id, STATE_UNAVAILABLE)

    remove_state = async_track_state_change_event(hass, dependencies, update)
    remove_time = async_track_utc_time_change(hass, update, minute=0, second=0)

    @callback
    def stop(_event):
        remove_state()
        remove_time()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop)
    update()
    return True
