"""Exercise the actual isolated Home Assistant frontend with the schedule card."""

import hashlib
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from playwright.async_api import async_playwright
from test_configuration import DOMAIN, schedule
from test_plan import SNAPSHOT

ROOT = Path(__file__).parents[1]
CARD_URL = "/operations_schedule/operations-schedule-card.js"
CARD_PATH = ROOT / "custom_components/operations_schedule/frontend/operations-schedule-card.js"


async def test_readme_card_local_templates(
    hass, hass_storage, hass_access_token, aiohttp_client, socket_enabled
):
    """Render the README card templates in a real Home Assistant frontend."""
    hass_storage["onboarding"] = {
        "version": 4, "minor_version": 1, "key": "onboarding",
        "data": {"done": ["user", "core_config", "analytics", "integration"]},
    }
    await hass.config.async_set_time_zone("UTC")
    config = schedule()
    config["days"] = 1
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("### Card-local templates", 1)[1]
    match = re.search(r"```yaml\n(.*?)\n```", section, re.DOTALL)
    assert match is not None
    card = yaml.safe_load(match.group(1))
    hass.states.async_set("sensor.example_prices", "ready", {"values": [0, None, "<safe>"]})
    Path(hass.config.path("ui-lovelace.yaml")).write_text(yaml.safe_dump({
        "title": "Isolated schedule",
        "views": [{"title": "Schedule", "path": "schedule", "cards": [card]}],
    }), encoding="utf-8")
    settings = {
        DOMAIN: {"schedules": [config]},
        "frontend": {},
        "lovelace": {
            "resource_mode": "yaml",
            "dashboards": {"schedule-test": {
                "mode": "yaml", "title": "Schedule test", "filename": "ui-lovelace.yaml",
            }},
        },
    }
    assert await async_setup_component(hass, DOMAIN, settings)
    assert await async_setup_component(hass, "frontend", settings)
    await hass.async_block_till_done()
    assert not any("display" in entity for entity in hass.states.async_entity_ids("sensor"))
    client = await aiohttp_client(hass.http.app)
    base = str(client.make_url("/")).rstrip("/")
    tokens = {
        "hassUrl": base, "clientId": base + "/", "access_token": hass_access_token,
        "token_type": "Bearer", "expires_in": 1800, "expires": 4102444800000,
    }
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            context = await browser.new_context()
            await context.add_init_script(
                f"""localStorage.setItem('hassTokens', {json.dumps(json.dumps(tokens))});
                const NativeWebSocket = window.WebSocket;
                window.testSockets = [];
                window.WebSocket = class extends NativeWebSocket {{
                  constructor(...args) {{ super(...args); window.testSockets.push(this); }}
                }};"""
            )
            page = await context.new_page()
            await page.goto(base + "/schedule-test/schedule")
            schedule_card = page.locator("operations-schedule-card")
            rows = schedule_card.locator("tbody tr")
            await rows.first.locator("td").nth(0).filter(
                has_text=hass.states.get(SNAPSHOT).attributes["start"]
            ).wait_for()
            await rows.first.locator("td").nth(1).filter(has_text="0").wait_for()
            await rows.nth(2).locator("td").nth(1).filter(has_text="<safe>").wait_for()
            button = rows.last.locator("button[data-kind=cycle]")
            await button.filter(has_text="Not planned").wait_for()
            hass.states.async_set("sensor.example_prices", "ready", {"values": [42] * 48})
            await rows.first.locator("td").nth(1).filter(has_text="42").wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 0
            await button.click()
            await button.filter(has_text="off").wait_for()
            await button.locator('.origin[title="Manual"]').wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 1
            hass.states.async_set("input_select.branch", "a")
            hass.states.async_set("sensor.branch_a", "alpha")
            hass.states.async_set("sensor.branch_b", "beta")
            await schedule_card.evaluate("""card => card.setConfig({
              schedule_id: 'household', snapshot_entity: 'sensor.operations_schedule_household_plan',
              days: 1, columns: [
                {type: 'data', name: 'Index', template: "{% set operations_schedule_output = 'local' %}{{ slot.index ~ ':' ~ slot.start }}"},
                {type: 'device', id: 'car', template_mode: 'series',
                 template: "{{ {'start': plan.start, 'resolution_minutes': plan.resolution_minutes, 'values': state_attr('sensor.example_prices', 'values')} }}"},
                {type: 'data', name: 'Branch', template: "{{ states('sensor.branch_' ~ states('input_select.branch')) }}"},
              ]
            })""")
            await rows.first.locator("td").nth(0).filter(
                has_text=f"0:{hass.states.get(SNAPSHOT).attributes['start']}"
            ).wait_for()
            await button.filter(has_text="42").wait_for()
            await button.locator('.origin[title="Manual"]').wait_for()
            await rows.first.locator("td").nth(2).filter(has_text="alpha").wait_for()
            hass.states.async_set("input_select.branch", "b")
            await rows.first.locator("td").nth(2).filter(has_text="beta").wait_for()
            hass.states.async_set("sensor.branch_b", "updated")
            await rows.first.locator("td").nth(2).filter(has_text="updated").wait_for()
            hass.states.async_set("sensor.example_prices", "ready", {"values": [True]})
            await schedule_card.locator(".warning").filter(has_text="invalid entry").wait_for()
            await button.filter(has_text="Disabled").wait_for()
            hass.states.async_set("sensor.example_prices", "ready", {"values": [23] * 48})
            await button.filter(has_text="23").wait_for()
            await context.set_offline(True)
            await page.evaluate("window.testSockets.forEach(socket => socket.close())")
            await schedule_card.locator(".warning").filter(has_text="connection unavailable").wait_for()
            hass.states.async_set("sensor.example_prices", "ready", {"values": [24]})
            await context.set_offline(False)
            await rows.first.locator("td").nth(1).filter(has_text="24").wait_for(timeout=45000)
        finally:
            await browser.close()


async def _schedule_dashboard(hass, hass_storage, hass_access_token, aiohttp_client, config, card):
    """Serve the real card in an isolated authenticated Lovelace dashboard."""
    hass_storage["onboarding"] = {
        "version": 4, "minor_version": 1, "key": "onboarding",
        "data": {"done": ["user", "core_config", "analytics", "integration"]},
    }
    await hass.config.async_set_time_zone("UTC")
    Path(hass.config.path("ui-lovelace.yaml")).write_text(yaml.safe_dump({
        "title": "Isolated schedule",
        "views": [{"title": "Schedule", "path": "schedule", "cards": [{
            "type": "custom:operations-schedule-card",
            "schedule_id": "household",
            "snapshot_entity": SNAPSHOT,
            "days": config["days"],
            **card,
        }]}],
    }), encoding="utf-8")
    settings = {
        DOMAIN: {"schedules": [config]},
        "frontend": {},
        "lovelace": {
            "resource_mode": "yaml",
            "dashboards": {"schedule-test": {
                "mode": "yaml", "title": "Schedule test", "filename": "ui-lovelace.yaml",
            }},
        },
    }
    assert await async_setup_component(hass, DOMAIN, settings)
    assert await async_setup_component(hass, "frontend", settings)
    await hass.async_block_till_done()
    client = await aiohttp_client(hass.http.app)
    base = str(client.make_url("/")).rstrip("/")
    tokens = {
        "hassUrl": base, "clientId": base + "/", "access_token": hass_access_token,
        "token_type": "Bearer", "expires_in": 1800, "expires": 4102444800000,
    }
    script = f"""
      localStorage.setItem("hassTokens", {json.dumps(json.dumps(tokens))});
      const NativeWebSocket = window.WebSocket;
      window.testSockets = [];
      window.WebSocket = class extends NativeWebSocket {{
        constructor(...args) {{ super(...args); window.testSockets.push(this); }}
      }};
    """
    return base, script


async def test_two_real_frontend_dashboards_reconnect_and_reload(
    hass, hass_storage, hass_access_token, aiohttp_client, socket_enabled
):
    """Keep plan and template values synchronized in two real Lovelace views."""
    config = schedule()
    config["days"] = 1
    config["devices"][0]["modes"].reverse()
    hass.states.async_set("sensor.synthetic_price", "10")
    base, script = await _schedule_dashboard(
        hass, hass_storage, hass_access_token, aiohttp_client, config, {
            "columns": [{
                "type": "device", "id": "car",
                "template": (
                    "{{ (slot.mode or 'none') ~ ':' ~ plan.revision ~ ':' ~ "
                    "states('sensor.synthetic_price') }}"
                ),
            }],
        },
    )
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            contexts = [await browser.new_context(), await browser.new_context()]
            pages = []
            for context in contexts:
                await context.add_init_script(script)
                page = await context.new_page()
                await page.goto(base + "/schedule-test/schedule")
                pages.append(page)
            first, second = pages
            for page in pages:
                await page.locator("operations-schedule-card button[data-kind=cycle]").last.wait_for()
            first_button = first.locator("operations-schedule-card button[data-kind=cycle]").last
            second_button = second.locator("operations-schedule-card button[data-kind=cycle]").last
            for button in (first_button, second_button):
                await button.filter(has_text="none:0:10").wait_for()
            hass.states.async_set("sensor.synthetic_price", "20")
            for button in (first_button, second_button):
                await button.filter(has_text="none:0:20").wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 0

            hass.states.async_set("sensor.synthetic_price", "unavailable")
            for button in (first_button, second_button):
                await button.filter(has_text="none:0:unavailable").wait_for()
            hass.states.async_set("sensor.synthetic_price", "20")
            for button in (first_button, second_button):
                await button.filter(has_text="none:0:20").wait_for()

            await first_button.click()
            await second_button.locator('.origin[title="Manual"]').wait_for()
            for button in (first_button, second_button):
                await button.filter(has_text="charging:1:20").wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 1

            old_count = await second.evaluate("window.testSockets.length")
            await contexts[1].set_offline(True)
            await second.evaluate("window.testSockets.forEach(socket => socket.close())")
            await first_button.click()
            await first_button.filter(has_text="off:2:20").wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 2
            assert await second_button.locator(".origin").inner_text() == "M"
            await contexts[1].set_offline(False)
            await second.wait_for_function(
                "(count) => window.testSockets.length > count && "
                "window.testSockets.at(-1).readyState === WebSocket.OPEN",
                arg=old_count, timeout=30000,
            )
            await second_button.filter(has_text="off:2:20").wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 2
            await first.reload()
            await first.locator(
                "operations-schedule-card button[data-kind=cycle]"
            ).last.filter(has_text="off:2:20").wait_for()
            assert hass.states.get(SNAPSHOT).attributes["revision"] == 2
        finally:
            await browser.close()


async def test_forecast_preserves_dashboard_scroll(
    hass, hass_storage, hass_access_token, aiohttp_client, socket_enabled
):
    """Keep a third-day slot in place across repeated edits, forecasts and full redraws."""
    config = schedule()
    base, script = await _schedule_dashboard(
        hass, hass_storage, hass_access_token, aiohttp_client, config, {
            "layout": "consecutive",
            "columns": [
                {"type": "data", "entity": "sensor.synthetic_price", "attribute": "data"},
                {"type": "device", "id": "car", "entity": "sensor.synthetic_forecast",
                 "attribute": "data"},
            ],
        },
    )
    grid = hass.states.get(SNAPSHOT).attributes
    count = len(grid["devices"][0]["slots"])
    index = 110
    assert count == 144

    def publish(entity, values):
        hass.states.async_set(entity, str(values[0]), {"data": {
            "start": grid["start"], "resolution_minutes": 30, "values": values,
        }})

    publish("sensor.synthetic_price", [12] * count)
    publish("sensor.synthetic_forecast", [40] * count)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            page = await browser.new_page()
            await page.add_init_script(script)
            await page.goto(base + "/schedule-test/schedule")
            card = page.locator("operations-schedule-card")
            target = card.locator("button[data-kind=cycle]").nth(index)
            await target.filter(has_text="40").wait_for()
            await target.evaluate("b => b.scrollIntoView({block:'center', behavior:'instant'})")
            # Reading geometry does not auto-scroll the locator into view like click() does.
            position = """async b => {
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                return b.getBoundingClientRect().top;
            }"""
            before = await target.evaluate(position)
            assert 0 < before < page.viewport_size["height"]
            for mode, value in [("Disabled", 40), ("Charging", 52.5), ("Unset", 40)]:
                await target.click()
                await target.filter(has_text=mode).wait_for()
                await target.and_(card.locator("button:not(.pending)")).wait_for()
                assert abs(await target.evaluate(position) - before) < 10, mode
                publish("sensor.synthetic_forecast", [40] * index + [value] * (count - index))
                await target.filter(has_text=str(value)).wait_for()
                assert abs(await target.evaluate(position) - before) < 10, (mode, value)
                # Exercise the full redraw used at slot boundaries without waiting 30 minutes.
                await card.evaluate("card => card._render()")
                assert abs(await target.evaluate(position) - before) < 10, "full redraw"
        finally:
            await browser.close()


async def test_readme_cell_styles(
    hass, hass_storage, hass_access_token, aiohttp_client, socket_enabled
):
    """Style cells from the README example through an attribute and a real template."""
    config = schedule()
    config["days"] = 1
    section = (ROOT / "README.md").read_text(encoding="utf-8").split("### Cell styles", 1)[1]
    example = yaml.safe_load(re.search(r"```yaml\n(.*?)\n```", section, re.DOTALL).group(1))
    base, script = await _schedule_dashboard(
        hass, hass_storage, hass_access_token, aiohttp_client, config, {
            "columns": [
                {"type": "data", "entity": "sensor.styled", "attribute": "data"},
                {"type": "data", "template_mode": "series",
                 "template": "{{ state_attr('sensor.styled', 'data') }}"},
                {"type": "device", "id": "car", "entity": "sensor.styled", "attribute": "data"},
            ],
        },
    )
    example["start"] = hass.states.get(SNAPSHOT).attributes["start"]
    hass.states.async_set("sensor.styled", "ready", {"data": example})
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"), chromium_sandbox=True,
        )
        try:
            page = await browser.new_page()
            await page.add_init_script(script)
            await page.goto(base + "/schedule-test/schedule")
            rows = page.locator("operations-schedule-card tbody tr")
            for column in range(3):
                await rows.nth(1).locator("td").nth(column).filter(has_text="12 %").wait_for()
                colors = [
                    await rows.nth(row).locator("td").nth(column).evaluate(
                        "cell => getComputedStyle(cell).backgroundColor"
                    ) for row in (1, 2, 3)
                ]
                assert colors == ["rgb(176, 0, 32)", "rgb(46, 125, 50)", "rgb(176, 0, 32)"]
            assert await page.locator("operations-schedule-card .warning").count() == 0
        finally:
            await browser.close()


async def test_readme_day_summaries(
    hass, hass_storage, hass_access_token, aiohttp_client, socket_enabled
):
    """Show the README day summaries through an attribute and a real template."""
    config = schedule()
    config["days"] = 1
    section = (ROOT / "README.md").read_text(encoding="utf-8").split("### Day summary rows", 1)[1]
    example, card = map(yaml.safe_load, re.findall(r"```yaml\n(.*?)\n```", section, re.DOTALL)[:2])
    base, script = await _schedule_dashboard(
        hass, hass_storage, hass_access_token, aiohttp_client, config, {
            "day_summary_rows": card["day_summary_rows"],
            "columns": card["columns"],
        },
    )
    snapshot = hass.states.get(SNAPSHOT).attributes
    example["start"] = snapshot["start"]
    today = dt_util.parse_datetime(snapshot["start"]).astimezone(ZoneInfo(snapshot["time_zone"]))
    example["day_summaries"] = {today.date().isoformat(): example["day_summaries"]["2027-01-01"]}
    hass.states.async_set("sensor.example_car_forecast", "ready", {"series": example})
    prices = {key: example[key] for key in ("start", "resolution_minutes")} | {"values": [28.1]}
    hass.states.async_set("sensor.example_prices", "ready", {"series": prices})
    hass.states.async_set("sensor.example_average_price", "28.1")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"), chromium_sandbox=True,
        )
        try:
            page = await browser.new_page()
            await page.add_init_script(script)
            await page.goto(base + "/schedule-test/schedule")
            cells = page.locator("operations-schedule-card tr.summary td")
            await cells.nth(0).filter(has_text="Min 8 %").wait_for()
            assert await cells.nth(0).evaluate(
                "cell => getComputedStyle(cell).backgroundColor"
            ) == "rgb(176, 0, 32)"
            await cells.nth(1).filter(has_text="Ø 28.1").wait_for()
            assert await page.locator("operations-schedule-card .warning").count() == 0
        finally:
            await browser.close()


async def test_integration_serves_its_card(hass, hass_storage, aiohttp_client, socket_enabled):
    """Load the bundled card through a content-dependent URL without a dashboard resource."""
    hass_storage["onboarding"] = {
        "version": 4, "minor_version": 1, "key": "onboarding",
        "data": {"done": ["user", "core_config", "analytics", "integration"]},
    }
    settings = {DOMAIN: {"schedules": [schedule()]}}
    # Reloading the entry rereads the YAML file.
    Path(hass.config.path("configuration.yaml")).write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert await async_setup_component(hass, DOMAIN, settings)
    assert await async_setup_component(hass, "frontend", {"frontend": {}})
    await hass.async_block_till_done()
    client = await aiohttp_client(hass.http.app)
    page = await (await client.get("/")).text()
    source = CARD_PATH.read_bytes()
    url = f"{CARD_URL}?v={hashlib.sha256(source).hexdigest()[:12]}"
    assert url in page
    response = await client.get(url)
    assert response.status == 200 and await response.read() == source
    assert "javascript" in response.headers["Content-Type"]
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert (await client.get(url)).status == 200


async def test_integration_works_without_frontend(hass):
    """Set up schedules when Home Assistant runs without a frontend."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"schedules": [schedule()]}})
    await hass.async_block_till_done()
    assert hass.states.get(SNAPSHOT) is not None
    assert "frontend" not in hass.config.components
