"""Compare the original charging card with the isolated generic scheduler."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

from playwright.async_api import async_playwright, expect
import pytest
import yaml

from homeassistant.setup import async_setup_component
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.components.template.helpers import DATA_COORDINATORS
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from test_configuration import DOMAIN, schedule
from test_plan import SNAPSHOT

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests/fixtures"
PROTOTYPE = FIXTURES / "charging-schedule-prototype.js"
UTC = timezone.utc


def stamp(value):
    return int(value.timestamp())


async def set_helper(hass, value):
    await hass.services.async_call(
        "input_text", "set_value",
        {"entity_id": "input_text.charging_schedule_plan", "value": json.dumps(value, separators=(",", ":"))},
        blocking=True,
    )
    await hass.async_block_till_done()


async def seed_plan(hass, current):
    snapshot = hass.states.get(SNAPSHOT).attributes
    start = datetime.fromisoformat(snapshot["start"].replace("Z", "+00:00"))
    count = len(snapshot["devices"][0]["slots"])
    index = (stamp(current) - stamp(start)) // 3600
    home, car = ["0"] * count, ["0"] * count
    home[index], car[index + 1] = "1", "1"
    await set_helper(hass, {
        "timestamp": stamp(start), "home_battery_charging": "".join(home),
        "car_battery_charging": "".join(car),
    })
    await hass.services.async_call(
        DOMAIN, "update_slots",
        {"schedule_id": "household", "source": "manual", "expected_revision": 0,
         "changes": [
             {"id": "sbh", "slots": [{"start": current.isoformat().replace("+00:00", "Z"), "mode": "charging"}]},
             {"id": "car", "slots": [{"start": (current + timedelta(hours=1)).isoformat().replace("+00:00", "Z"), "mode": "charging"}]},
         ]},
        blocking=True, return_response=True,
    )
    await hass.async_block_till_done()


async def prepare(hass, freezer, recorder_mock, now, car_capacity):
    """Set up real isolated entities, Recorder history, helper, provider and integration."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    current = now.replace(minute=0, second=0, microsecond=0)
    history = {"home": [], "car": []}
    for hours, home, car in ((-4, 38, 53), (-2, 40, 55)):
        instant = current + timedelta(hours=hours, seconds=-1)
        freezer.move_to(instant)
        hass.states.async_set("sensor.parity_home_soc", str(home))
        hass.states.async_set("sensor.parity_car_soc", str(car))
        history["home"].append({"lc": stamp(instant), "s": str(home)})
        history["car"].append({"lc": stamp(instant), "s": str(car)})
        await async_wait_recording_done(hass)
    freezer.move_to(now)
    hass.states.async_set("sensor.parity_home_soc", "50")
    hass.states.async_set("sensor.parity_car_soc", "60")
    hass.states.async_set("number.parity_home_power", "3000")
    hass.states.async_set("sensor.parity_car_power", "6000")
    hass.states.async_set("sensor.parity_history", "ready", history)
    hass.states.async_set("sensor.epex_spot_data_final_price", "ready", {"hourly": [
        {"s": stamp(current), "t": 24.126},
    ]})
    hass.states.async_set("sensor.epex_price_prediction_hourly_endprice", "ready", {"hourly": [
        {"s": stamp(current), "t": 99},
        {"s": stamp(current + timedelta(hours=1)), "t": 22.234},
    ]})
    await async_wait_recording_done(hass)
    fixture = yaml.safe_load((ROOT / "tests/fixtures/prototype_parity.yaml").read_text())
    for component in ("input_text", "template", "automation"):
        assert await async_setup_component(hass, component, fixture)
    config = schedule()
    config.update(days=3, resolution_minutes=60)
    # Charging first, so one click on an unset cell matches the prototype's toggle.
    config["devices"][0]["modes"].reverse()
    config["devices"] = [
        {**config["devices"][0], "id": "sbh", "name": "Home battery"},
        {**config["devices"][0], "id": "car", "name": "Car battery"},
    ]
    settings = {**fixture, DOMAIN: {"schedules": [config]},
                "operations_parity": {"car_capacity_kwh": car_capacity}}
    assert await async_setup_component(hass, DOMAIN, settings)
    await hass.async_block_till_done()
    await seed_plan(hass, current)
    assert await async_setup_component(hass, "operations_parity", settings)
    assert await async_setup_component(hass, "history", settings)
    await hass.async_block_till_done()
    return settings, current


def install_frontend(hass, settings, car_capacity):
    www = Path(hass.config.path("www"))
    www.mkdir(exist_ok=True)
    flex_cells = Path(os.environ.get("OPERATIONS_SCHEDULE_FLEX_CELLS", FIXTURES / "flex-cells-card.js"))
    if not flex_cells.is_file():
        raise FileNotFoundError(
            "Flex Cells bundle not found; set OPERATIONS_SCHEDULE_FLEX_CELLS "
            "or place it at tests/fixtures/flex-cells-card.js"
        )
    shutil.copy(PROTOTYPE, www)
    shutil.copy(flex_cells, www / "flex-cells-card.js")
    proto = {
        "type": "custom:charging-schedule-prototype",
        "home_battery_soc_entity": "sensor.parity_home_soc",
        "car_soc_entity": "sensor.parity_car_soc",
        "home_battery_capacity_kwh": 20,
        "car_battery_capacity_kwh": car_capacity,
        "home_battery_charging_power_entity": "number.parity_home_power",
        "car_battery_charging_power_entity": "sensor.parity_car_power" if car_capacity else None,
    }
    new = {
        "type": "custom:operations-schedule-card", "schedule_id": "household",
        "snapshot_entity": SNAPSHOT, "days": 3,
        "columns": [
            {"type": "data", "name": "Price", "entity": "sensor.parity_price"},
            {"type": "device", "id": "sbh", "name": "Home battery",
             "entity": "sensor.parity_home"},
            {"type": "device", "id": "car", "name": "Car battery",
             "entity": "sensor.parity_car"},
        ],
    }
    Path(hass.config.path("ui-lovelace.yaml")).write_text(yaml.safe_dump({
        "title": "Synthetic parity", "views": [{"title": "Parity", "path": "parity", "cards": [proto, new]}],
    }))
    settings.update({
        "frontend": {},
        "lovelace": {
            "resource_mode": "yaml",
            "resources": [
                {"url": "/local/flex-cells-card.js", "type": "module"},
                {"url": "/local/charging-schedule-prototype.js", "type": "module"},
            ],
            "dashboards": {"parity-test": {
                "mode": "yaml", "title": "Parity", "filename": "ui-lovelace.yaml",
            }},
        },
    })


def test_missing_flex_cells_reports_how_to_provide_it(tmp_path, monkeypatch):
    """Report the local parity dependency when the configured bundle is missing."""
    monkeypatch.setenv("OPERATIONS_SCHEDULE_FLEX_CELLS", str(tmp_path / "missing.js"))
    hass = SimpleNamespace(config=SimpleNamespace(path=lambda name: str(tmp_path / name)))
    with pytest.raises(FileNotFoundError, match="OPERATIONS_SCHEDULE_FLEX_CELLS"):
        install_frontend(hass, {}, None)


def test_flex_cells_can_be_supplied_from_an_external_path(tmp_path, monkeypatch):
    """Use a separately supplied Flex Cells bundle regardless of its filename."""
    bundle = tmp_path / "bundle.js"
    bundle.write_text("external bundle", encoding="utf-8")
    monkeypatch.setenv("OPERATIONS_SCHEDULE_FLEX_CELLS", str(bundle))
    hass = SimpleNamespace(config=SimpleNamespace(path=lambda name: str(tmp_path / name)))
    install_frontend(hass, {}, None)
    assert (tmp_path / "www/flex-cells-card.js").read_text(encoding="utf-8") == "external bundle"


async def comparison(page):
    prototype = await page.locator("charging-schedule-prototype").evaluate("""prototype => {
      const oldDays = [...prototype.shadowRoot.querySelectorAll("section.day")];
      return {
        status: prototype.shadowRoot.querySelector("#status").textContent,
        old: oldDays.map(section => {
          const flex = section.querySelector("flex-cells-card");
          return {heading:section.querySelector("h3").textContent,
            rows:flex.config.rows.map(row => row.cells.map(cell => cell.value)),
            buttons:flex.shadowRoot ? [...flex.shadowRoot.querySelectorAll("button[data-charge-device]")]
              .map(button => ({device:button.dataset.chargeDevice,start:button.dataset.chargeStart,
                selected:button.getAttribute("aria-pressed")})) : []};
        }),
      };
    }""")
    prototype["modern"] = await page.locator("operations-schedule-card").evaluate("""modern =>
        [...modern.shadowRoot.querySelectorAll("table.day")].map(table => ({
          date:table.querySelector("caption").textContent,
          rows:[...table.querySelectorAll("tbody tr")].map(row => ({
            time:row.querySelector("th").textContent,
            current:row.getAttribute("aria-current") === "time",
            price:row.querySelectorAll("td")[0].textContent,
            buttons:[...row.querySelectorAll("button[data-kind=cycle]")].map(button => ({
              text:button.querySelector("span")?.textContent || "",
              selected:button.classList.contains("selected"),start:button.dataset.start,
            })),
          })),
        }))
    """)
    return prototype


@pytest.mark.parametrize("persistent_database", [True])
@pytest.mark.freeze_time(tick=True, real_asyncio=True)
@pytest.mark.parametrize(
    ("now_text", "car_capacity"),
    [
        ("2026-12-29T11:30:00+00:00", 60),
        ("2026-03-29T10:30:00+00:00", 60),
        ("2026-10-25T11:30:00+00:00", 60),
        ("2026-12-29T11:30:00+00:00", None),
    ],
    ids=["ordinary", "spring-dst", "fall-dst", "optional-car-settings"],
)
async def test_real_frontend_matches_charging_prototype(
    recorder_mock, hass, freezer, hass_storage, hass_admin_user, hass_admin_credential, aiohttp_client, caplog,
    socket_enabled, now_text, car_capacity,
):
    """Compare every prototype and integration row using real isolated Home Assistant."""
    now = datetime.fromisoformat(now_text)
    settings, current = await prepare(hass, freezer, recorder_mock, now, car_capacity)
    hass_storage["onboarding"] = {
        "version": 4, "minor_version": 1, "key": "onboarding",
        "data": {"done": ["user", "core_config", "analytics", "integration"]},
    }
    install_frontend(hass, settings, car_capacity)
    assert await async_setup_component(hass, "frontend", settings)
    await hass.async_block_till_done()
    await hass.auth.async_link_user(hass_admin_user, hass_admin_credential)
    refresh = await hass.auth.async_create_refresh_token(
        hass_admin_user, "http://localhost:8123/", credential=hass_admin_credential
    )
    access_token = hass.auth.async_create_access_token(refresh)
    client = await aiohttp_client(hass.http.app, server_kwargs={"access_log": None})
    base = str(client.make_url("/")).rstrip("/")
    tokens = {"hassUrl": base, "clientId": base + "/", "access_token": access_token,
              "token_type": "Bearer", "expires_in": 1800, "expires": 4102444800000}
    script = f"""
      localStorage.setItem("hassTokens", {json.dumps(json.dumps(tokens))});
      window.parityNow = {stamp(now) * 1000};
      const RealDate = Date;
      window.Date = class extends RealDate {{
        constructor(...args) {{ super(...(args.length ? args : [window.parityNow])); }}
        static now() {{ return window.parityNow; }}
      }};
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ.get("OPERATIONS_SCHEDULE_CHROMIUM"),
            chromium_sandbox=True,
        )
        try:
            page = await browser.new_page(viewport={"width": 1500, "height": 1000})
            await page.add_init_script(script)
            await page.goto(base + "/parity-test/parity")
            await page.locator("charging-schedule-prototype flex-cells-card").first.wait_for()
            await page.locator("operations-schedule-card button[data-kind=cycle]").first.wait_for()
            await expect(page.locator("charging-schedule-prototype #status")).not_to_contain_text("Loading past")
            data = await comparison(page)
            assert len(data["old"]) == len(data["modern"]) == 3, data
            assert not data["status"], data["status"]
            baseline = json.loads((ROOT / "tests/fixtures/prototype_baseline.json").read_text())
            assert hashlib.sha256(PROTOTYPE.read_bytes()).hexdigest() == baseline["prototype_sha256"]
            expected_case = next(
                case for case in baseline["cases"]
                if datetime.fromisoformat(case["now"].replace("Z", "+00:00")) == now
            )
            assert [len(day["rows"]) for day in data["old"]] == expected_case["slot_counts"]
            for old_day, new_day, expected_date in zip(data["old"], data["modern"], expected_case["dates"], strict=True):
                assert expected_date in new_day["date"]
                assert datetime.strptime(old_day["heading"], "%a, %d %b %Y").date().isoformat() == expected_date
            first_day = data["old"][0]["rows"]
            assert [row[0].removeprefix("▶ ") for row in first_day if "02:00" in row[0]] == expected_case["first_day_0200_labels"]
            if car_capacity is not None:
                current_index = next(i for i, row in enumerate(first_day) if row[0].startswith("▶ "))
                for expected in baseline["expected_rows_for_each_case"]:
                    assert first_day[current_index + expected["slot_offset"]] == expected["cells"]
            for old_day, new_day in zip(data["old"], data["modern"], strict=True):
                assert len(old_day["rows"]) == len(new_day["rows"])
                assert len(old_day["buttons"]) == len(old_day["rows"]) * 2
                for old, new in zip(old_day["rows"], new_day["rows"], strict=True):
                    label = old[0].removeprefix("▶ ")
                    label = re.sub(
                        r" GMT([+-])(\d{1,2})$",
                        lambda match: f" UTC{match[1]}{int(match[2]):02d}:00",
                        label,
                    )
                    assert label == new["time"]
                    assert old[0].startswith("▶ ") == new["current"]
                    assert old[1] == new["price"]
                    assert old[2:] == [button["text"] for button in new["buttons"]]
                for old, new in zip(old_day["buttons"], (button for row in new_day["rows"] for button in row["buttons"]), strict=True):
                    assert (old["selected"] == "true") == new["selected"]
                    assert int(old["start"]) == stamp(datetime.fromisoformat(new["start"].replace("Z", "+00:00"))) * 1000
            assert hass.states.get("binary_sensor.charging_schedule_plan_home").state == "on"
            assert hass.states.get("sensor.operations_schedule_household_home_battery").state == "charging"
            assert current == now.replace(minute=0)

            old_home = page.locator(f'charging-schedule-prototype button[data-charge-device="sbh"][data-charge-start="{stamp(current) * 1000}"]')
            old_car = page.locator(f'charging-schedule-prototype button[data-charge-device="car"][data-charge-start="{stamp(current) * 1000}"]')
            iso = current.isoformat().replace("+00:00", "Z")
            new_home = page.locator(f'operations-schedule-card button[data-device="sbh"][data-start="{iso}"][data-kind="cycle"]')
            new_car = page.locator(f'operations-schedule-card button[data-device="car"][data-start="{iso}"][data-kind="cycle"]')

            await old_home.click()
            await expect(old_home).to_have_attribute("aria-pressed", "false")
            # Clearing a charging cell takes two steps: Charging, Off, Unset.
            await new_home.click()
            await expect(new_home).to_contain_text("Disabled")
            await new_home.click()
            await expect(new_home).not_to_have_class(re.compile(r"\bselected\b"))
            await old_car.click()
            await expect(old_car).to_have_attribute("aria-pressed", "true")
            await new_car.click()
            await expect(new_car).to_have_class(re.compile(r"\bselected\b"))
            for button in (new_home, new_car):
                await expect(button).not_to_have_class(re.compile(r"\bpending\b"))
            await hass.async_block_till_done()
            assert hass.states.get("binary_sensor.charging_schedule_plan_home").state == "off"
            assert hass.states.get("sensor.operations_schedule_household_home_battery").state == "not_selected"
            assert hass.states.get("binary_sensor.charging_schedule_plan_car").state == "on"
            assert hass.states.get("sensor.operations_schedule_household_car_battery").state == "charging"

            await page.reload()
            await expect(old_home).to_have_attribute("aria-pressed", "false")
            await expect(old_car).to_have_attribute("aria-pressed", "true")
            await expect(new_home).not_to_have_class(re.compile(r"\bselected\b"))
            await expect(new_car).to_have_class(re.compile(r"\bselected\b"))

            hass.states.async_set("sensor.parity_home_soc", "98")
            hass.states.async_set("sensor.parity_car_soc", "99")
            await hass.async_block_till_done()
            await old_home.click()
            await new_home.click()
            await expect(old_home).to_have_attribute("aria-pressed", "true")
            await expect(new_home).to_have_class(re.compile(r"\bselected\b"))
            await expect(new_home).not_to_have_class(re.compile(r"\bpending\b"))
            await expect(new_home).to_contain_text("98% (+2%) · 19.60 kWh (+0.40 kWh)")
            if car_capacity is not None:
                await expect(new_car).to_contain_text("99% (+1%) · 59.40 kWh (+0.60 kWh)")
            await expect(old_home).to_contain_text("98% (+2%) · 19.60 kWh (+0.40 kWh)")
            if car_capacity is not None:
                await expect(old_car).to_contain_text("99% (+1%) · 59.40 kWh (+0.60 kWh)")
            next_iso = (current + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
            await expect(page.locator(
                f'operations-schedule-card button[data-device="sbh"][data-start="{next_iso}"][data-kind="cycle"]'
            )).to_contain_text("100% · 20.00 kWh")

            start = datetime.fromisoformat(hass.states.get(SNAPSHOT).attributes["start"].replace("Z", "+00:00"))
            midnight = start + timedelta(hours=len(first_day))
            midnight_iso = midnight.isoformat().replace("+00:00", "Z")
            for device in ("sbh", "car"):
                old_button = page.locator(
                    f'charging-schedule-prototype button[data-charge-device="{device}"]'
                    f'[data-charge-start="{stamp(midnight) * 1000}"]'
                )
                new_button = page.locator(
                    f'operations-schedule-card button[data-device="{device}"]'
                    f'[data-start="{midnight_iso}"][data-kind="cycle"]'
                )
                await old_button.click()
                await new_button.click()
                await expect(old_button).to_have_attribute("aria-pressed", "true")
                await expect(new_button).to_have_class(re.compile(r"\bselected\b"))
                await expect(new_button).not_to_have_class(re.compile(r"\bpending\b"))

            freezer.move_to(midnight)
            async_fire_time_changed(hass, midnight)
            await hass.async_block_till_done()
            await page.evaluate("(now) => { window.parityNow = now; }", stamp(midnight) * 1000)
            await page.locator("charging-schedule-prototype").evaluate("(card) => card._update(true)")
            await expect(page.locator("charging-schedule-prototype #status")).not_to_contain_text("Loading past")
            helper = json.loads(hass.states.get("input_text.charging_schedule_plan").state)
            assert helper["timestamp"] == stamp(midnight)
            assert helper["home_battery_charging"][0] == helper["car_battery_charging"][0] == "1"
            assert datetime.fromisoformat(hass.states.get(SNAPSHOT).attributes["start"].replace("Z", "+00:00")) == midnight
            for device in ("sbh", "car"):
                await expect(page.locator(
                    f'charging-schedule-prototype button[data-charge-device="{device}"]'
                    f'[data-charge-start="{stamp(midnight) * 1000}"]'
                )).to_have_attribute("aria-pressed", "true")
                await expect(page.locator(
                    f'operations-schedule-card button[data-device="{device}"]'
                    f'[data-start="{midnight_iso}"][data-kind="cycle"]'
                )).to_have_class(re.compile(r"\bselected\b"))
            assert hass.states.get("binary_sensor.charging_schedule_plan_home").state == "on"
            assert hass.states.get("binary_sensor.charging_schedule_plan_car").state == "on"
            assert hass.states.get("sensor.operations_schedule_household_home_battery").state == "charging"
            assert hass.states.get("sensor.operations_schedule_household_car_battery").state == "charging"
            hass.states.async_set("sensor.parity_home_soc", "invalid")
            await hass.async_block_till_done()
            assert all(hass.states.get(entity).state == "unavailable" for entity in (
                "sensor.parity_price", "sensor.parity_home", "sensor.parity_car"
            ))
            assert "Cannot calculate parity series from invalid inputs" in caplog.text
            hass.states.async_set("sensor.parity_home_soc", "50")
            await hass.async_block_till_done()
            assert hass.states.get("sensor.parity_home").state == "ready"
        finally:
            await browser.close()
            await hass.services.async_call("automation", "turn_off", {"entity_id": "all"}, blocking=True)
            for coordinator in hass.data.get(DATA_COORDINATORS, []):
                await coordinator.async_shutdown()
            for platform in async_get_platforms(hass, "template"):
                await platform.async_reset()


def test_both_plans_survive_full_process_restart(tmp_path):
    """Persist equivalent helper and schedule selections across real process restarts."""
    shutil.copytree(ROOT / "custom_components", tmp_path / "custom_components")
    fixture = yaml.safe_load((ROOT / "tests/fixtures/prototype_parity.yaml").read_text())
    config = schedule()
    config.update(days=3, resolution_minutes=60)
    config["devices"] = [
        {**config["devices"][0], "id": "sbh", "name": "Home battery"},
        {**config["devices"][0], "id": "car", "name": "Car battery"},
    ]
    configuration = {
        "homeassistant": {"name": "Parity restart", "latitude": 0, "longitude": 0,
                          "elevation": 0, "unit_system": "metric", "time_zone": "Europe/Berlin"},
        **fixture,
        DOMAIN: {"schedules": [config]},
    }
    (tmp_path / "configuration.yaml").write_text(yaml.safe_dump(configuration), encoding="utf-8")
    probe = ROOT / "tests/fixtures/prototype_restart_probe.py"
    results = []
    for action in ("write", "read"):
        process = subprocess.run(
            [sys.executable, str(probe), str(tmp_path), action],
            capture_output=True, text=True, timeout=120, check=False,
        )
        assert process.returncode == 0, process.stdout + process.stderr
        line = next(line for line in process.stdout.splitlines() if line.startswith("PARITY_RESTART="))
        results.append(json.loads(line.removeprefix("PARITY_RESTART=")))
    assert results[0] == results[1]
    assert list(results[1].values())[1:] == ["on", "on", "charging", "charging"]
