"""Explore Home Assistant APIs without implementing the scheduler."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from homeassistant.components.recorder.db_schema import StateAttributes
from homeassistant.core import Event, HomeAssistant, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.event import TrackTemplate, async_track_template_result
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component

DOMAIN = "operations_feasibility"


async def test_yaml_multiple_schedules(hass: HomeAssistant) -> None:
    """Create independent sensors for multiple schedules from YAML-style config."""
    config = {
        DOMAIN: {
            "schedules": [
                {"id": "home", "device": "battery"},
                {"id": "garage", "device": "car"},
            ]
        }
    }
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    home = hass.states.get("sensor.feasibility_home_battery")
    garage = hass.states.get("sensor.feasibility_garage_car")
    assert home is not None and home.attributes["schedule_id"] == "home"
    assert garage is not None and garage.attributes["schedule_id"] == "garage"
    assert home.state == garage.state == "not_selected"


async def test_snapshot_attributes_excluded_from_recorder(hass: HomeAssistant) -> None:
    """Exclude snapshot attributes from Recorder without affecting live or mode data."""
    config = {
        DOMAIN: {
            "schedules": [{"id": "home", "device": "battery"}],
            "snapshot": True,
        }
    }
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    snapshot = hass.states.get("sensor.feasibility_snapshot")
    mode = hass.states.get("sensor.feasibility_home_battery")
    assert snapshot is not None and mode is not None
    assert snapshot.state == "ready"
    assert snapshot.attributes["revision"] == 7
    assert snapshot.attributes["devices"][0]["slots"][0]["mode"] == "charging"
    assert len(json.dumps(dict(snapshot.attributes)).encode()) < 1000

    def recorder_attributes(state):
        event = Event(
            "state_changed",
            {"entity_id": state.entity_id, "old_state": None, "new_state": state},
        )
        return json.loads(StateAttributes.shared_attrs_bytes_from_event(event, None))

    recorded_snapshot = recorder_attributes(snapshot)
    assert "revision" not in recorded_snapshot
    assert "devices" not in recorded_snapshot
    assert recorded_snapshot["friendly_name"] == "Feasibility snapshot"
    assert mode.state == "not_selected"
    assert recorder_attributes(mode)["schedule_id"] == "home"


def make_plan(start_date: datetime) -> dict:
    """Build a nine-device, five-local-day plan with absolute slot instants."""
    local_end = start_date + timedelta(days=5)
    current = start_date.astimezone(timezone.utc)
    end = local_end.astimezone(timezone.utc)
    slots = []
    while current < end:
        slots.append(
            {
                "start": current.isoformat(),
                "mode": "charging",
                "origin": "manual",
            }
        )
        current += timedelta(minutes=15)
    return {
        "revision": 7,
        "devices": [
            {"device": f"device_{i}", "slots": slots}
            for i in range(1, 10)
        ],
    }


@pytest.mark.parametrize(
    ("start_date", "expected_count"),
    [
        (datetime(2026, 12, 29, tzinfo=ZoneInfo("Europe/Berlin")), 4320),
        (datetime(2026, 10, 25, tzinfo=ZoneInfo("Europe/Berlin")), 4356),
    ],
    ids=["ordinary-five-days", "fall-dst-five-days"],
)
async def test_large_snapshot_and_websocket_action(
    hass: HomeAssistant, hass_ws_client, start_date: datetime, expected_count: int
) -> None:
    """Transport a full-size snapshot and action over Home Assistant WebSocket."""
    plan = make_plan(start_date)
    count = sum(len(device["slots"]) for device in plan["devices"])
    assert count == expected_count
    hass.states.async_set("sensor.feasibility_snapshot", "7", plan)
    state = hass.states.get("sensor.feasibility_snapshot")
    assert state is not None and state.attributes["devices"] == plan["devices"]

    async def accept_plan(call):
        return {
            "revision": call.data["revision"],
            "slots": sum(len(device["slots"]) for device in call.data["devices"]),
        }

    hass.services.async_register(
        DOMAIN, "accept_plan", accept_plan, supports_response=SupportsResponse.ONLY
    )
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "get_states"})
    states_result = await client.receive_json()
    assert states_result["success"] is True
    snapshot = next(
        item
        for item in states_result["result"]
        if item["entity_id"] == "sensor.feasibility_snapshot"
    )
    assert snapshot["attributes"] == plan

    await client.send_json(
        {
            "id": 2,
            "type": "call_service",
            "domain": DOMAIN,
            "service": "accept_plan",
            "service_data": plan,
            "return_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is True
    assert response["result"]["response"] == {
        "revision": 7,
        "slots": expected_count,
    }

    event = Event(
        "state_changed",
        {"entity_id": state.entity_id, "old_state": None, "new_state": state},
    )
    assert StateAttributes.shared_attrs_bytes_from_event(event, None) == b"{}"
    compact_size = len(json.dumps(plan, separators=(",", ":")).encode())
    print(f"\n{expected_count} slots: compact JSON plan = {compact_size} bytes")


async def test_blocking_and_nonblocking_action(hass: HomeAssistant, caplog) -> None:
    """Distinguish synchronous action responses from queued failures."""
    gate = asyncio.Event()
    handler_started = asyncio.Event()

    async def update(call):
        if call.data.get("wait"):
            handler_started.set()
            await gate.wait()
        if call.data.get("conflict"):
            raise HomeAssistantError("revision conflict")
        return {"revision": 8, "skipped": ["manual_slot"]}

    hass.services.async_register(
        DOMAIN, "update", update, supports_response=SupportsResponse.OPTIONAL
    )
    response = await hass.services.async_call(
        DOMAIN, "update", blocking=True, return_response=True
    )
    assert response == {"revision": 8, "skipped": ["manual_slot"]}
    with pytest.raises(HomeAssistantError, match="revision conflict"):
        await hass.services.async_call(
            DOMAIN, "update", {"conflict": True}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "update", blocking=False, return_response=True
        )

    result = await hass.services.async_call(
        DOMAIN, "update", {"wait": True, "conflict": True}, blocking=False
    )
    assert result is None and handler_started.is_set()
    assert "revision conflict" not in caplog.text
    gate.set()
    await hass.async_block_till_done()
    assert "revision conflict" in caplog.text


async def test_websocket_action_and_snapshot_event_order(
    hass: HomeAssistant, hass_ws_client
) -> None:
    """Return action results and errors to WebSocket after publishing the snapshot."""
    seen = []

    @callback
    def observe_event(event):
        state = hass.states.get("sensor.feasibility_snapshot")
        seen.append((event.data["revision"], state.attributes["revision"]))

    hass.bus.async_listen("feasibility_plan_changed", observe_event)

    async def update(call):
        if call.data.get("conflict"):
            raise HomeAssistantError("revision conflict")
        hass.states.async_set("sensor.feasibility_snapshot", "8", {"revision": 8})
        hass.bus.async_fire("feasibility_plan_changed", {"revision": 8})
        return {"revision": 8, "skipped": ["manual_slot"]}

    hass.services.async_register(
        DOMAIN, "update", update, supports_response=SupportsResponse.OPTIONAL
    )
    client = await hass_ws_client(hass)
    request = {
        "id": 1,
        "type": "call_service",
        "domain": DOMAIN,
        "service": "update",
        "return_response": True,
    }
    await client.send_json(request)
    response = await client.receive_json()
    await hass.async_block_till_done()
    assert response["success"] is True
    assert response["result"]["response"] == {
        "revision": 8,
        "skipped": ["manual_slot"],
    }
    assert seen == [(8, 8)]

    await client.send_json({**request, "id": 2, "service_data": {"conflict": True}})
    failure = await client.receive_json()
    assert failure["success"] is False
    assert "revision conflict" in failure["error"]["message"]
    assert seen == [(8, 8)]


async def test_automation_action_response_and_error(hass: HomeAssistant, caplog) -> None:
    """Make an automation consume an action response and stop on a conflict."""
    async def update(call):
        if call.data.get("conflict"):
            raise HomeAssistantError("automation revision conflict")
        return {"revision": 8, "skipped": ["manual_slot"]}

    hass.services.async_register(
        DOMAIN, "update", update, supports_response=SupportsResponse.OPTIONAL
    )
    config = {
        "automation": [
            {
                "alias": "Feasibility success",
                "triggers": [{"trigger": "event", "event_type": "feasibility_success"}],
                "actions": [
                    {
                        "action": f"{DOMAIN}.update",
                        "response_variable": "result",
                    },
                    {
                        "event": "feasibility_result",
                        "event_data": {"revision": "{{ result.revision }}"},
                    },
                ],
            },
            {
                "alias": "Feasibility conflict",
                "triggers": [{"trigger": "event", "event_type": "feasibility_conflict"}],
                "actions": [
                    {"action": f"{DOMAIN}.update", "data": {"conflict": True}},
                    {"event": "feasibility_unexpected"},
                ],
            },
        ]
    }
    assert await async_setup_component(hass, "automation", config)
    await hass.async_block_till_done()
    results = []
    unexpected = []
    hass.bus.async_listen("feasibility_result", results.append)
    hass.bus.async_listen("feasibility_unexpected", unexpected.append)
    hass.bus.async_fire("feasibility_success")
    await hass.async_block_till_done()
    assert len(results) == 1 and results[0].data["revision"] == 8
    hass.bus.async_fire("feasibility_conflict")
    await hass.async_block_till_done()
    assert not unexpected
    assert "automation revision conflict" in caplog.text


async def test_template_tracking_and_websocket(
    hass: HomeAssistant, hass_ws_client
) -> None:
    """Render the same timestamped series through tracking and Template WebSocket."""
    template_text = (
        "{% set ns = namespace(series=[]) %}"
        "{% for item in state_attr('sensor.feasibility_prices', 'data') %}"
        "{% set ns.series = ns.series + [{'start': item.start, "
        "'text': item.price | round(2) | string}] %}"
        "{% endfor %}{{ ns.series | to_json }}"
    )
    first = [{"start": "2026-12-29T12:00:00Z", "price": 24.126}]
    second = [{"start": "2026-12-29T12:00:00Z", "price": 22.234}]
    hass.states.async_set("sensor.feasibility_prices", "ready", {"data": first})
    updates = []

    @callback
    def on_update(event, results):
        updates.extend(result.result for result in results)

    tracker = async_track_template_result(
        hass, [TrackTemplate(Template(template_text, hass), None)], on_update
    )
    tracker.async_refresh()
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "render_template", "template": template_text})
    assert (await client.receive_json())["success"] is True
    initial = await client.receive_json()
    assert initial["event"]["result"] == updates[-1]
    assert updates[-1][0]["text"] == "24.13"

    hass.states.async_set("sensor.feasibility_prices", "ready", {"data": second})
    await hass.async_block_till_done()
    changed = await client.receive_json()
    assert changed["event"]["result"] == updates[-1]
    assert updates[-1][0]["text"] == "22.23"
    tracker.async_remove()
