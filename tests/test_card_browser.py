"""Exercise the schedule card in Chromium against an isolated real backend."""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web
from homeassistant.setup import async_setup_component
from playwright.async_api import async_playwright
from pytest_homeassistant.common import async_fire_time_changed
from test_configuration import DOMAIN, schedule
from test_plan import SNAPSHOT

ROOT = Path(__file__).parents[1]


async def test_card_template_tracks_time(
    hass, freezer, hass_ws_client, aiohttp_server, socket_enabled
):
    """Track minute changes through the card-generated template subscription."""
    client = await hass_ws_client(hass)
    freezer.move_to("2026-12-29T12:15:00Z")
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    config["days"] = 1
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    snapshot = hass.states.get(SNAPSHOT)
    app = web.Application()
    app.router.add_static("/", ROOT)
    server = await aiohttp_server(app)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            page = await browser.new_page()
            await page.goto(str(server.make_url("/tests/card-browser.html")))
            await page.wait_for_function("document.body.dataset.failures !== undefined")
            request = await page.evaluate("""snapshot => {
              const card = document.createElement('operations-schedule-card');
              card.setConfig({schedule_id:'household', snapshot_entity:snapshot.entity_id,
                columns:[{type:'data', template:"{{ now().minute ~ ':' ~ slot.start }}"}]});
              document.body.append(card);
              let request;
              card.hass = {states:{[snapshot.entity_id]:snapshot},
                connection:{subscribeMessage(callback, message) {
                  request = message; return Promise.resolve(() => {});
                }}};
              card.remove();
              return request;
            }""", {"entity_id": snapshot.entity_id, "state": snapshot.state,
                   "attributes": dict(snapshot.attributes)})
        finally:
            await browser.close()
    await client.send_json({"id": 1, **request})
    assert (await client.receive_json())["success"] is True
    event = await client.receive_json()
    assert event["event"]["result"][0] == "15:2026-12-29T00:00:00Z"
    freezer.move_to("2026-12-29T12:16:00Z")
    async_fire_time_changed(hass, datetime(2026, 12, 29, 12, 16, tzinfo=UTC))
    await hass.async_block_till_done()
    event = await client.receive_json()
    assert event["event"]["result"][0] == "16:2026-12-29T00:00:00Z"


async def test_card_browser_harness(aiohttp_server, socket_enabled):
    """Exercise rendering, DST, interaction, conflicts and validation in a browser."""
    app = web.Application()
    app.router.add_static("/", ROOT)
    server = await aiohttp_server(app)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            page = await browser.new_page()
            await page.goto(str(server.make_url("/tests/card-browser.html")))
            await page.wait_for_function("document.body.dataset.failures !== undefined")
            results = await page.locator("#results").inner_text()
            assert await page.locator("body").get_attribute("data-failures") == "0", results
        finally:
            await browser.close()


async def test_card_edits_real_websocket_backend(
    hass, hass_ws_client, aiohttp_server, socket_enabled
):
    """Submit browser edits and a stale conflict through the real Home Assistant WebSocket."""
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    config["days"] = 1
    config["devices"][0]["modes"].reverse()
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [config]}})
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    lock = asyncio.Lock()
    requests = []

    async def websocket_call(request):
        message = await request.json()
        requests.append(message)
        async with lock:
            await client.send_json({**message, "id": len(requests)})
            result = await client.receive_json()
        return web.json_response(result)

    async def page_handler(request):
        return web.Response(
            text='<html><body><script type="module" src="/card.js"></script></body></html>',
            content_type="text/html",
        )

    async def card_handler(request):
        return web.FileResponse(ROOT / "custom_components/operations_schedule/frontend/operations-schedule-card.js")

    app = web.Application()
    app.router.add_get("/", page_handler)
    app.router.add_get("/card.js", card_handler)
    app.router.add_post("/ws", websocket_call)
    server = await aiohttp_server(app)
    initial = hass.states.get(SNAPSHOT)
    initial_state = {
        "entity_id": initial.entity_id, "state": initial.state,
        "attributes": dict(initial.attributes),
    }
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            page = await browser.new_page(viewport={"width": 500, "height": 700})
            await page.goto(str(server.make_url("/")))
            await page.evaluate("""async initial => {
              await customElements.whenDefined("operations-schedule-card");
              const call = async message => {
                const raw = await fetch("/ws", {method:"POST",
                  headers:{"Content-Type":"application/json"}, body:JSON.stringify(message)});
                const result = await raw.json();
                if (!result.success) throw new Error(result.error.message);
                return result.result;
              };
              window.cards = [];
              for (let index = 0; index < 2; index++) {
                const card = document.createElement("operations-schedule-card");
                card.setConfig({schedule_id:"household", snapshot_entity:initial.entity_id,
                  days:1, columns:[{type:"device", id:"car"}]});
                const hass = {states:{[initial.entity_id]:initial},
                  callWS:async message => {
                    const result = await call(message);
                    if (message.type === "call_service" && index === 0) {
                      const states = await call({type:"get_states"});
                      hass.states = Object.fromEntries(states.map(state => [state.entity_id, state]));
                      card.hass = {...hass};
                    }
                    return result;
                  }};
                document.body.append(card);
                card.hass = hass;
                window.cards.push(card);
              }
            }""", initial_state)
            first = page.locator("operations-schedule-card").nth(0)
            second = page.locator("operations-schedule-card").nth(1)
            assert await first.locator('tr[aria-current="time"]').count() == 1
            first_button = first.locator('button[data-kind="cycle"]').last
            assert "Unset" in await first_button.inner_text()
            await first_button.focus()
            await first_button.press("Enter")
            await page.wait_for_function(
                "() => window.cards[0].shadowRoot.querySelector('tbody tr:last-child button .origin')?.title === 'Manual'"
            )
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 1
            assert hass.states.get(SNAPSHOT).attributes["devices"][0]["slots"][-1]["mode"] == "charging"
            await hass.async_block_till_done()
            assert "Charging" in await first_button.inner_text()
            await second.locator('button[data-kind="cycle"]').last.click()
            await page.wait_for_function(
                "() => window.cards[1].shadowRoot.textContent.includes('Revision conflict')"
            )
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 1
            assert [r["service_data"]["expected_revision"] for r in requests
                    if r["type"] == "call_service"] == [0, 0]
            assert any(r["type"] == "get_states" for r in requests)
        finally:
            await browser.close()


async def test_maximum_card_interaction_performance_and_accessibility(aiohttp_server, socket_enabled):
    """Measure worst-case rendering and verify accessible controls on a narrow viewport."""
    app = web.Application()
    app.router.add_static("/", ROOT)
    server = await aiohttp_server(app)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            page = await browser.new_page(viewport={"width": 390, "height": 700})
            await page.goto(str(server.make_url("/tests/card-browser.html")))
            await page.wait_for_function("document.body.dataset.failures !== undefined")
            timings = await page.evaluate("""async () => {
              const start = Date.parse("2026-12-29T00:00:00Z");
              Date.now = () => start;
              const slots = Array.from({length:480}, (_, i) => ({
                mode:null, source:"unset"
              }));
              const devices = Array.from({length:9}, (_, i) => ({
                id:`device_${i}`, name:`Device ${i}`,
                modes:[{id:"charging",name:"Charging"},{id:"off",name:"Off"}],
                slots:structuredClone(slots)
              }));
              const state = {state:"0", attributes:{
                schedule_id:"household", revision:0, time_zone:"UTC",
                start:new Date(start).toISOString().replace(".000Z","Z"),
                resolution_minutes:15, devices
              }};
              const card = document.createElement("operations-schedule-card");
              card.setConfig({schedule_id:"household",snapshot_entity:"sensor.plan",
                days:5,layout:"consecutive",
                columns:devices.map(device=>({type:"device",id:device.id}))});
              document.querySelector("#fixture").append(card);
              let resolveAction;
              const callWS = () => new Promise(resolve => { resolveAction = resolve; });
              let time = performance.now();
              card.hass = {states:{"sensor.plan":state}, callWS};
              const initial = performance.now()-time;
              const button = card.shadowRoot.querySelector("button[data-kind=cycle]");
              button.focus({preventScroll:true});
              time = performance.now();
              button.click();
              const click = performance.now()-time;
              // Let the edit settle so the card submits it.
              await new Promise(resolve => setTimeout(resolve, 1100));
              const updated = structuredClone(state);
              updated.state = "1"; updated.attributes.revision = 1;
              updated.attributes.devices[0].slots[0].mode = "charging";
              updated.attributes.devices[0].slots[0].source = "manual";
              time = performance.now();
              card.hass = {states:{"sensor.plan":updated}, callWS};
              const update = performance.now()-time;
              resolveAction({response:{revision:1,applied:1,skipped:[]}});
              await new Promise(resolve => setTimeout(resolve, 0));
              return {initial,click,update,buttons:card.shadowRoot.querySelectorAll("button[data-kind=cycle]").length};
            }""")
            print(f"Maximum card timings (ms): initial={timings['initial']:.1f}, "
                  f"click={timings['click']:.1f}, snapshot update={timings['update']:.1f}")
            assert timings["buttons"] == 4320
            assert timings["click"] < 250 and timings["update"] < 250, timings
            button = page.get_by_role("button", name="Device 0, 2026-12-29 00:00, Charging, Manual, no display data. Cycle mode")
            assert await button.count() == 1
            assert await page.get_by_role("combobox").count() == 0
            assert await button.evaluate("(node) => node === node.getRootNode().activeElement")
            await button.press("Space")
            pending = page.get_by_role("button", name="Device 0, 2026-12-29 00:00, Off, Pending, no display data. Cycle mode")
            assert await pending.count() == 1
            assert await pending.evaluate("(node) => node === node.getRootNode().activeElement")
            assert "Device 0, 2026-12-29 00:00: Off, Pending" in await page.locator(
                "[data-schedule-status]"
            ).inner_text()
            assert await page.locator("[data-schedule-status]").get_attribute("aria-live") == "polite"
            region = page.get_by_role("region", name="Schedule days")
            await region.focus()
            await region.evaluate("(node) => { node.scrollLeft = 0; }")
            await region.press("ArrowRight")
            await page.wait_for_function(
                "() => document.querySelector('operations-schedule-card').shadowRoot.querySelector('.days').scrollLeft > 0"
            )
        finally:
            await browser.close()
