import "../custom_components/operations_schedule/frontend/operations-schedule-card.js";

const tests = [];
const test = (objective, run) => tests.push({objective, run});
const assert = (condition, message) => { if (!condition) throw new Error(message); };
const equal = (actual, expected, message) => assert(actual === expected, `${message}: ${actual} !== ${expected}`);
const nativeSetTimeout = window.setTimeout;
let editDelay = 0;
// Save edits in the running slot on the next tick unless a test exercises the real delay.
window.setTimeout = (fn, delay, ...args) => nativeSetTimeout(fn, delay === 1000 ? editDelay : delay, ...args);
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const wait = delay => new Promise(resolve => nativeSetTimeout(resolve, delay));
const id = "sensor.operations_schedule_household_plan";
const start = "2026-10-25T00:00:00Z";
const series = (values = [], first = start, resolution = 60) => ({
  start: first, resolution_minutes: resolution, values,
});
const snapshot = () => ({
  entity_id: id, state: "0", attributes: {
    schedule_id: "household", name: "Household", time_zone: "Europe/Berlin",
    revision: 0, start, resolution_minutes: 60, devices: [{
      id: "car", name: "Car",
      modes: [{id: "charging", name: "Charging"}, {id: "off", name: "Off"}],
      slots: Array.from({length: 25}, () => ({
        mode: null, source: "unset",
      })),
    }],
  },
});
const config = () => ({
  schedule_id: "household", snapshot_entity: id, days: 1,
  columns: [{type: "data", name: "Price", entity: "sensor.prices"},
    {type: "device", id: "car", entity: "sensor.forecast"}],
});

function fixture(settings = {}) {
  const host = document.querySelector("#fixture");
  host.replaceChildren();
  const card = document.createElement("operations-schedule-card");
  card.setConfig(settings.config || config());
  let state = settings.snapshot || snapshot();
  const calls = [];
  const hass = {
    connection: settings.connection,
    states: {[id]: state,
      "sensor.prices": {state: "ok", attributes: {series: settings.prices || series()}},
      "sensor.forecast": {state: "ok", attributes: {series: settings.forecast || series()}}},
    async callWS(message) {
      calls.push(message);
      if (settings.callWS) return settings.callWS(message, api);
      if (message.type === "get_states") return Object.values(hass.states);
      const request = message.service_data;
      if (request.expected_revision !== state.attributes.revision ||
          request.expected_generation !== state.attributes.generation) throw new Error("Revision conflict");
      state = structuredClone(state);
      state.attributes.revision++;
      state.state = String(state.attributes.revision);
      const entry = request.changes[0].slots[0];
      const index = (Date.parse(entry.start) - Date.parse(state.attributes.start)) /
        (state.attributes.resolution_minutes * 60000);
      const slot = state.attributes.devices[0].slots[index];
      slot.mode = entry.mode; slot.source = entry.mode === null ? "unset" : "manual";
      api.publish(state);
      return {response: {revision: state.attributes.revision, applied: 1, skipped: [],
        ...(state.attributes.generation === undefined ? {} : {generation: state.attributes.generation})}};
    },
  };
  const api = {
    card, hass, calls,
    publish(value) {
      state = value;
      hass.states = {...hass.states, [id]: value};
      card.hass = {...hass};
    },
    root: () => card.shadowRoot,
    buttons: () => [...card.shadowRoot.querySelectorAll("button[data-kind=cycle]")],
  };
  host.append(card);
  card.hass = hass;
  return api;
}

test("Submit the reset generation and display the newly saved selection", async () => {
  const initial = snapshot();
  initial.attributes.generation = "1234567890abcdef1234567890abcdef";
  const f = fixture({snapshot: initial});
  f.buttons()[0].click();
  await tick();
  equal(f.calls[0].service_data.expected_generation, initial.attributes.generation, "generation");
  assert(f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "new selection not displayed");
});

test("Discard an old in-flight edit when a reset changes the generation", async () => {
  let resolveEdit;
  const f = fixture({callWS(message, api) {
    if (message.type === "get_states") return Object.values(api.hass.states);
    return new Promise(resolve => { resolveEdit = resolve; });
  }});
  f.buttons()[0].click();
  await tick();
  const reset = snapshot();
  reset.attributes.generation = "1234567890abcdef1234567890abcdef";
  f.publish(reset);
  resolveEdit({response: {revision: 1, applied: 1, skipped: []}});
  await tick();
  await tick();
  assert(f.root().textContent.includes("reset"), "reset was not reported");
  assert(f.buttons()[0].querySelector(".origin") === null, "old selection was displayed");
  equal(f.calls.filter(call => call.type === "call_service").length, 1, "old edit resent");
});

test("Render card templates, retain controls, and discard obsolete subscription updates", async () => {
  const subscriptions = [];
  const connection = {
    subscribeMessage(callback, message) {
      const item = {callback, message, removed: false};
      subscriptions.push(item);
      return Promise.resolve(() => { item.removed = true; });
    },
  };
  const c = {schedule_id: "household", snapshot_entity: id, days: 1, columns: [
    {type: "data", name: "Template", template: "{{ slot.start }}"},
    {type: "device", id: "car", template_mode: "series", template: "{{ value }}"},
  ]};
  const f = fixture({config: c, connection});
  await tick();
  equal(subscriptions.length, 2, "one subscription per column");
  assert(subscriptions[0].message.template.includes("slot"), "slot wrapper missing");
  subscriptions[0].callback({result: JSON.stringify(["<b>safe</b>", ...Array(24).fill("")])});
  subscriptions[1].callback({result: series(["Custom", null, ""])});
  assert(f.root().textContent.includes("<b>safe</b>") && !f.root().querySelector("b"), "template HTML was interpreted");
  assert(f.buttons()[0].textContent.includes("Custom"), "device template missing");
  assert(!f.buttons()[0].textContent.includes("Unset"), "default label not replaced");
  assert(f.buttons()[1].textContent.includes("Unset"), "null did not use default");
  assert(!f.buttons()[2].textContent.includes("Unset"), "empty string did not override default");
  const original = subscriptions.slice();
  const updated = structuredClone(f.hass.states[id]);
  updated.attributes.revision = 1; updated.state = "1";
  updated.attributes.devices[0].slots[0] = {mode: "charging", source: "manual"};
  f.publish(updated);
  await tick();
  assert(original.every(item => item.removed), "old subscriptions not removed");
  original[1].callback({result: series(["STALE"])});
  assert(!f.root().textContent.includes("STALE"), "old callback applied");
  assert(f.buttons()[0].textContent.includes("Charging"), "default label missing while updating");
  subscriptions[3].callback({result: series(["Fresh"])});
  assert(f.buttons()[0].textContent.includes("Fresh") && f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "updated label or status missing");
  subscriptions[3].callback({error: "Template failed", level: "ERROR"});
  assert(f.root().textContent.includes("Template failed") && f.buttons()[0].textContent.includes("Charging"), "error fallback missing");
  subscriptions[3].callback({result: series(["Recovered"])});
  assert(f.buttons()[0].textContent.includes("Recovered") && !f.root().textContent.includes("Template failed"), "template did not recover");
  f.card.remove();
  assert(subscriptions.every(item => item.removed), "subscriptions leaked after removal");
});

test("Update template columns in place without blanking unaffected cells", async () => {
  const subscriptions = [];
  const connection = {subscribeMessage(callback) {
    subscriptions.push(callback);
    return Promise.resolve(() => {});
  }};
  const f = fixture({connection, config: {schedule_id: "household", snapshot_entity: id, days: 1, columns: [
    {type: "data", name: "One", template: "{{ slot.index }}"},
    {type: "data", name: "Two", template: "{{ slot.index }}"},
    {type: "device", id: "car", template: "{{ slot.mode }}"},
  ]}});
  let renders = 0;
  const render = f.card._render;
  f.card._render = function () { renders++; return render.call(this); };
  const emit = (first, text) => [0, 1, 2].forEach(i => subscriptions[first + i]({result: Array(25).fill(`${text}${i}`)}));
  const table = f.root().querySelector("table");
  emit(0, "old");
  assert(table.textContent.includes("old0") && table.textContent.includes("old2"), "initial results missing");
  f.buttons()[0].click();
  await tick(); await tick();
  equal(subscriptions.length, 6, "templates not refreshed for the new plan");
  assert(f.buttons()[0].textContent.includes("Charging"), "changed cell kept outdated text");
  assert(f.buttons()[1].textContent.includes("old2"), "unaffected device cell was blanked");
  assert(table.querySelector("td").textContent === "old0", "data column was blanked");
  emit(3, "new");
  assert(f.buttons()[0].textContent.includes("new2") && !table.textContent.includes("old"), "new results missing");
  subscriptions[3]({error: "Broken", level: "ERROR"});
  assert(f.root().querySelector(".warning")?.textContent.includes("Broken"), "warning missing");
  assert(!table.textContent.includes("new0") && table.textContent.includes("new1"), "wrong column cleared");
  subscriptions[3]({result: Array(25).fill("fixed")});
  assert(!f.root().querySelector(".warning") && table.textContent.includes("fixed"), "column did not recover");
  equal(renders, 0, "full rebuilds");
  assert(f.root().querySelector("table") === table, "table was replaced");
});

test("Validate template configuration and series without stale or unsafe output", async () => {
  const c = {schedule_id: "household", snapshot_entity: id,
    columns: [{type: "data", template: "{{ value }}", template_mode: "series"}]};
  for (const change of [
    {template_mode: "invalid"}, {template: ""}, {template: "é".repeat(16385)},
    {entity: "sensor.other"}, {attribute: "series"},
  ]) {
    const card = document.createElement("operations-schedule-card");
    let error = false;
    try { card.setConfig({...c, columns: [{...c.columns[0], ...change}]}); } catch { error = true; }
    assert(error, `invalid template configuration accepted: ${Object.keys(change)}`);
  }
  const excessive = document.createElement("operations-schedule-card");
  let excessiveError = false;
  try { excessive.setConfig({...c, columns: Array.from({length: 10}, () => c.columns[0])}); } catch { excessiveError = true; }
  assert(excessiveError, "excess template columns accepted");
  const subscriptions = [];
  const connection = {subscribeMessage(callback) {
    subscriptions.push(callback);
    return Promise.resolve(() => {});
  }};
  const f = fixture({config: c, connection});
  await tick();
  const emit = result => subscriptions[0]({result});
  emit(JSON.stringify(series([0, null, "<b>literal</b>"])));
  assert(f.root().textContent.includes("0") && f.root().textContent.includes("<b>literal</b>"), "valid JSON output missing");
  assert(!f.root().querySelector("b"), "template output interpreted as HTML");
  for (const invalid of [
    series(["misaligned"], "2026-10-25T00:30:00Z"),
    series(["é".repeat(257)]),
    {start, resolution_minutes: 60, values: [true]},
    {start, resolution_minutes: 60, values: Array(513).fill(null)},
    {start, resolution_minutes: 60, values: Array(512).fill("a".repeat(512))},
    {start, resolution_minutes: 60, values: [], extra: true},
    null, false, 0,
    "not-json",
  ]) {
    emit(invalid);
    assert(f.root().querySelector(".warning"), "invalid series did not warn");
    assert(!f.root().textContent.includes("<b>literal</b>"), "stale result retained");
  }
  emit(series(["recovered"]));
  assert(f.root().textContent.includes("recovered") && !f.root().querySelector(".warning"), "valid result did not recover");
  emit(series(["é".repeat(256)]));
  assert(!f.root().querySelector(".warning"), "valid UTF-8 limit rejected");
  emit(series(["first", "second"], "2026-10-25T00:00:00Z"));
  assert(f.root().textContent.includes("first") && f.root().textContent.includes("second"), "DST instants not matched");
  emit(series(["missing"], "2026-03-29 02:00"));
  assert(f.root().textContent.includes("nonexistent local timestamp"), "nonexistent DST instant accepted");
});

test("Template pending edits and delayed subscriptions do not expose stale labels", async () => {
  const subscriptions = [];
  const connection = {subscribeMessage(callback) {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    subscriptions.push({callback, resolve, removed: false});
    return promise;
  }};
  let resolveEdit;
  const c = {schedule_id: "household", snapshot_entity: id, columns: [
    {type: "device", id: "car", template: "{{ slot.mode }}"},
  ]};
  const f = fixture({config: c, connection, callWS() {
    return new Promise(resolve => { resolveEdit = resolve; });
  }});
  subscriptions[0].callback({result: Array(25).fill("Committed")});
  assert(f.buttons()[0].textContent.includes("Committed"), "committed label missing");
  f.buttons()[0].click();
  assert(f.buttons()[0].textContent.includes("Pending"), "pending indicator missing");
  assert(!f.buttons()[0].textContent.includes("Committed"), "committed label shown for pending edit");
  await tick();
  const old = subscriptions[0];
  const updated = structuredClone(f.hass.states[id]);
  updated.attributes.revision = 1; updated.state = "1";
  updated.attributes.devices[0].slots[0] = {mode: "charging", source: "manual"};
  f.publish(updated);
  resolveEdit({response: {revision: 1, applied: 1, skipped: []}});
  old.resolve(() => { old.removed = true; });
  await tick();
  assert(old.removed, "late subscription was not cleaned up");
  old.callback({result: Array(25).fill("STALE")});
  assert(!f.root().textContent.includes("STALE"), "late callback changed card");
  subscriptions[1].resolve(() => { subscriptions[1].removed = true; });
  subscriptions[1].callback({result: Array(25).fill("Confirmed")});
  assert(f.buttons()[0].textContent.includes("Confirmed"), "confirmed label missing");
  f.card.remove();
});

test("Reconnect template subscriptions and ignore callbacks from the old connection", async () => {
  const callbacks = [];
  const events = new Map();
  const connection = {
    addEventListener(name, callback) { events.set(name, callback); },
    removeEventListener(name) { events.delete(name); },
    subscribeMessage(callback) {
      const item = {callback, removed: false};
      callbacks.push(item);
      return Promise.resolve(() => { item.removed = true; });
    },
  };
  const c = {schedule_id: "household", snapshot_entity: id,
    columns: [{type: "data", template: "{{ slot.start }}"}]};
  const f = fixture({config: c, connection});
  await tick();
  callbacks[0].callback({result: Array(25).fill("before")});
  events.get("disconnected")();
  assert(callbacks[0].removed, "disconnected subscription not removed");
  assert(f.root().textContent.includes("connection unavailable"), "disconnect warning missing");
  callbacks[0].callback({result: Array(25).fill("stale")});
  assert(!f.root().textContent.includes("stale"), "disconnected callback applied");
  events.get("ready")();
  await tick();
  equal(callbacks.length, 2, "subscription was not restored");
  callbacks[1].callback({result: Array(25).fill("after")});
  assert(f.root().textContent.includes("after"), "reconnected result missing");
  f.card.remove();
  equal(events.size, 0, "connection listeners leaked");
});

test("Bound template subscriptions at the maximum schedule horizon", async () => {
  const state = snapshot();
  state.attributes.time_zone = "UTC";
  state.attributes.start = "2026-12-29T00:00:00Z";
  state.attributes.resolution_minutes = 15;
  state.attributes.devices[0].slots = Array.from({length: 480}, () => ({mode: null, source: "unset"}));
  const subscriptions = [];
  const connection = {subscribeMessage(callback) {
    const item = {callback, removed: false};
    subscriptions.push(item);
    return Promise.resolve(() => { item.removed = true; });
  }};
  const c = {schedule_id: "household", snapshot_entity: id, days: 5,
    columns: Array.from({length: 9}, (_, i) => ({type: "data", name: `Column ${i}`, template: "{{ slot.index }}"}))};
  const f = fixture({config: c, snapshot: state, connection});
  await tick();
  equal(subscriptions.length, 9, "subscriptions must be per column, not per slot");
  subscriptions[0].callback({result: Array(480).fill("value")});
  assert(f.root().textContent.includes("value"), "maximum horizon template missing");
  f.card.remove();
  assert(subscriptions.every(item => item.removed), "maximum horizon subscriptions leaked");
});

test("Render configured columns, a shorter horizon and both day layouts", async () => {
  const c = config(); c.layout = "consecutive";
  const f = fixture({config: c});
  equal(f.root().querySelectorAll("table").length, 1, "day count");
  equal(f.root().querySelectorAll("tbody tr").length, 24, "first partial fixture day");
  assert(f.root().querySelector(".days.consecutive"), "consecutive layout missing");
  assert(f.root().textContent.includes("Price") && f.root().textContent.includes("Car"), "headers missing");
  c.days = 2;
  f.card.setConfig(c);
  equal(f.root().querySelectorAll("table").length, 1, "consecutive layout must use one table");
  equal(f.root().querySelectorAll("tbody").length, 2, "consecutive days");
  f.card.setConfig({...c, layout: "side_by_side"});
  equal(f.root().querySelectorAll("table").length, 2, "side-by-side days");
});

test("Center table cells and show localized weekdays for schedule-local dates", async () => {
  const state = snapshot();
  state.attributes.start = "2026-10-24T22:00:00Z";
  state.attributes.devices[0].slots.push({mode: null, source: "unset"});
  const c = config(); c.days = 2;
  const f = fixture({config: c, snapshot: state, prices: series([12], state.attributes.start)});
  f.card.hass = {...f.hass, locale: {language: "en"}};
  const captions = [...f.root().querySelectorAll("caption")];
  equal(captions[0].textContent, "Sunday, 2026-10-25", "first local date");
  equal(captions[1].textContent, "Monday, 2026-10-26", "next local date");
  for (const cell of f.root().querySelectorAll("caption, th, td")) {
    equal(getComputedStyle(cell).textAlign, "center", "table content alignment");
  }
  f.card.hass = {...f.hass, locale: {language: "de"}};
  equal(f.root().querySelector("caption").textContent, "Sonntag, 2026-10-25", "updated locale");
  f.card.setConfig({...c, layout: "consecutive"});
  const headings = [...f.root().querySelectorAll('th[scope="rowgroup"]')];
  equal(headings[0].textContent, "Sonntag, 2026-10-25", "consecutive date heading");
  equal(headings[1].textContent, "Montag, 2026-10-26", "consecutive next date");
  equal(getComputedStyle(headings[0]).textAlign, "center", "date heading alignment");
});

test("Apply named cell styles over mode and column styles and update them in place", async () => {
  const c = config();
  c.columns[0].style = {color: "#666666", font_size: "12px"};
  c.mode_styles = {car: {charging: {color: "#ffffff", background_color: "#245aa8"}}};
  const state = snapshot();
  state.attributes.devices[0].slots[1] = {mode: "charging", source: "manual"};
  const styles = {low: {color: "#ff0000"}, high: {color: "#ffffff", background_color: "#2e7d32", font_size: "14px"}};
  const f = fixture({config: c, snapshot: state,
    prices: {...series(["plain", {value: 12.5, style: "low"}, {value: "<b>x</b>", style: "high"}, {style: "high"}, null, {value: "text"}]), styles},
    forecast: {...series([{style: "high"}, {value: "51 %", style: "low"}]), styles}});
  const css = node => getComputedStyle(node);
  const row = n => f.root().querySelectorAll("tbody tr")[n];
  const data = n => row(n).querySelector("td.data"), device = n => row(n).querySelector("td.device");
  equal(css(data(0)).color, "rgb(102, 102, 102)", "column style");
  equal(css(data(0)).fontSize, "12px", "column font size");
  equal(data(1).textContent, "12.5", "styled number");
  equal(css(data(1)).color, "rgb(255, 0, 0)", "cell color over column color");
  equal(css(data(1)).fontSize, "12px", "unset property did not fall back to the column");
  equal(data(2).textContent, "<b>x</b>", "HTML was interpreted");
  equal(css(data(2)).fontSize, "14px", "cell font size");
  equal(css(data(3)).backgroundColor, "rgb(46, 125, 50)", "style without text");
  assert(data(3).textContent === "No display data" && data(4).textContent === "No display data", "empty cells have text");
  equal(data(5).textContent, "text", "object without a style");
  assert(device(0).textContent.includes("Unset"), "style-only entry hid the device label");
  equal(css(device(0)).backgroundColor, "rgb(46, 125, 50)", "device cell background");
  equal(css(device(1)).backgroundColor, "rgb(36, 90, 168)", "mode background was not kept");
  equal(css(device(1).querySelector("button")).color, "rgb(255, 0, 0)", "cell color over mode color");
  assert(!f.root().querySelector(".warning"), "valid styles warned");
  device(1).querySelector("button").click();
  assert(css(device(1).querySelector("button")).color !== "rgb(255, 0, 0)", "outdated style on a pending edit");
  await tick();
  const table = f.root().querySelector("table"), next = {...styles, low: {color: "#0000ff"}};
  f.hass.states = {...f.hass.states, "sensor.prices": {state: "ok", attributes: {
    series: {...series(["plain", {value: 12.5, style: "low"}]), styles: next}}}};
  f.card.hass = {...f.hass};
  assert(f.root().querySelector("table") === table, "style change rebuilt the table");
  equal(css(data(1)).color, "rgb(0, 0, 255)", "changed style with unchanged text");
  equal(data(2).style.backgroundColor, "", "removed style remained");
});

test("Warn about invalid cell styles but keep valid text", async () => {
  const show = (values, styles) => {
    const f = fixture({prices: {...series(values), ...(styles === undefined ? {} : {styles})}});
    return {text: f.root().querySelector("td.data").textContent, cell: f.root().querySelector("td.data"),
      warning: f.root().querySelector(".warning")?.textContent || ""};
  };
  for (const name of ["missing", "constructor", "__proto__"]) {
    const result = show([{value: "kept", style: name}], {});
    assert(result.text === "kept" && result.warning.includes(`unknown style: ${name}`), `unknown style ${name}`);
  }
  for (const style of [{color: "url(x)"}, {position: "fixed"}, {color: "red;top:0"}, {font_size: "900px"}, null, "red"]) {
    const result = show([{value: "kept", style: "bad"}], {bad: style});
    assert(result.text === "kept" && result.warning.includes("style bad") && !result.cell.style.color, `invalid style ${JSON.stringify(style)}`);
  }
  for (const entry of [{}, ["a"], {value: "x", color: "red"}, {value: {}}, {value: true}, {value: "x", style: 1}]) {
    assert(show([entry]).warning.includes("invalid entry"), `invalid entry accepted: ${JSON.stringify(entry)}`);
  }
  for (const styles of [null, [], "red"]) assert(show(["x"], styles).warning.includes("invalid data series"), "invalid styles map accepted");
  let rejected = false;
  try {
    document.createElement("operations-schedule-card").setConfig({...config(),
      columns: [{type: "device", id: "car", style: {display: "none"}}]});
  } catch { rejected = true; }
  assert(rejected, "invalid column style accepted");
});

test("Style cells from a series template", async () => {
  let emit;
  const f = fixture({connection: {subscribeMessage(callback) { emit = callback; return Promise.resolve(() => {}); }},
    config: {schedule_id: "household", snapshot_entity: id, columns: [{type: "data", template: "x", template_mode: "series"}]}});
  await tick();
  emit({result: {...series([{value: "low", style: "low"}]), styles: {low: {color: "#ff0000"}}}});
  equal(getComputedStyle(f.root().querySelector("td.data")).color, "rgb(255, 0, 0)", "template cell style");
  assert(!f.root().querySelector(".warning"), "template style warned");
});

test("Make the whole device cell clickable, including beside taller cells", async () => {
  const c = config(); c.columns.splice(1, 0, {type: "data", name: "Note", entity: "sensor.note"});
  c.mode_styles = {car: {charging: {background_color: "#245aa8", font_size: "12px"}}};
  const f = fixture({config: c});
  f.hass.states = {...f.hass.states, "sensor.note": {state: "ok", attributes: {series: series(["1\n2\n3\n4\n5\n6"])}}};
  f.card.hass = {...f.hass};
  f.root().querySelector("td.data:nth-of-type(2)").style.cssText = "white-space:pre-line";
  const cell = f.root().querySelector("td.device");
  const box = cell.getBoundingClientRect();
  assert(box.height > 80, `row was not stretched: ${box.height}`);
  for (const [x, y] of [[box.left + 2, box.top + 2], [box.right - 2, box.top + 2],
    [box.left + 2, box.bottom - 2], [box.right - 2, box.bottom - 2]]) {
    assert(f.root().elementFromPoint(x, y)?.closest("button") === cell.querySelector("button"), `corner ${x},${y} is not clickable`);
  }
  f.root().elementFromPoint(box.right - 2, box.bottom - 2).click();
  await tick();
  equal(f.calls.length, 1, "corner click was not sent");
  equal(getComputedStyle(cell).backgroundColor, "rgb(36, 90, 168)", "mode color does not fill the cell");
  assert(f.root().elementFromPoint(box.left + 6, box.top + 6).className === "origin", "marker tooltip is covered");
  equal(getComputedStyle(f.root().querySelector("tr.current td.device"), "::after").borderTopWidth, "3px", "current-slot outline is hidden");
});

test("Apply configured column and table widths and reject invalid values", async () => {
  const measure = changes => {
    const {columns, ...rest} = changes;
    const base = config();
    base.columns = base.columns.map((column, i) => ({...column, ...columns?.[i]}));
    const f = fixture({config: {...base, ...rest}});
    const size = node => node.getBoundingClientRect().width;
    return {cells: [...f.root().querySelectorAll("thead th")].map(size),
      table: size(f.root().querySelector("table")), room: size(f.root().querySelector(".days"))};
  };
  const near = (actual, expected, message) => assert(Math.abs(actual - expected) <= 2, `${message}: ${actual} !== ${expected}`);
  const standard = measure({});
  near(standard.table, standard.room, "default table width");
  for (const layout of ["side_by_side", "consecutive"]) {
    let m = measure({layout, columns: [{width: 70}, {}]});
    near(m.cells[1], 70, "one column width");
    near(m.table, m.room, "table should still fill the card");
    m = measure({layout, time_width: "80px", column_width: 60, columns: [{}, {width: "150px"}]});
    [80, 60, 150].forEach((expected, i) => near(m.cells[i], expected, `column ${i}`));
    m = measure({layout, table_width: "360px"});
    near(m.table, 360, "fixed table width");
    m = measure({layout, table_width: "50%"});
    near(m.table, m.room / 2, "relative table width");
    m = measure({layout, table_width: "auto"});
    assert(m.table < m.room - 20, "auto table was stretched");
  }
  for (const change of [{column_width: 0}, {column_width: "wide"}, {time_width: "10%"}, {table_width: "0%"},
    {table_width: "calc(1px)"}, {table_width: null}, {columns: [{type: "device", id: "car", width: "1px;color:red"}]}]) {
    let error = false;
    try { document.createElement("operations-schedule-card").setConfig({...config(), ...change}); } catch { error = true; }
    assert(error, `invalid width accepted: ${JSON.stringify(change)}`);
  }
});

test("Apply a configured row height without clipping text and reject invalid values", async () => {
  for (const layout of ["side_by_side", "consecutive"]) {
    const rows = (settings, forecast) => {
      const f = fixture({config: {...config(), layout, ...settings}, forecast: series(forecast || [])});
      f.card.style.lineHeight = "1.6";
      return [...f.root().querySelectorAll("tr:has(button[data-device])")].map(row => ({
        height: row.getBoundingClientRect().height, cell: row.querySelector("td.device"), button: row.querySelector("button[data-device]")}));
    };
    const standard = rows({});
    assert(standard[1].height >= 40, `default height changed: ${standard[1].height}`);
    for (const [value, expected] of [[28, 28], ["30px", 30], ["80px", 80]]) {
      for (const {height} of rows({row_height: value})) assert(Math.abs(height - expected) <= 1.5, `${value}: ${height}`);
    }
    const long = ["50%->49%\n10kWh -> 9.8kWh"];
    const before = rows({}, long)[0].height;
    const [first, second] = rows({row_height: "20px"}, long);
    assert(first.height > 40 && first.height < before - 10, `multi-line row: ${first.height}, default ${before}`);
    assert(first.button.scrollHeight <= first.cell.clientHeight + 1, "text clipped");
    assert(second.height < 28, `other row grew: ${second.height}`);
    // The whole cell stays clickable.
    first.cell.scrollIntoView({block: "center"});
    const box = first.cell.getBoundingClientRect();
    const hit = first.cell.getRootNode().elementFromPoint(box.left + box.width / 2, box.bottom - 3);
    assert(hit === first.button, "bottom of the cell is not clickable");
  }
  for (const row_height of [0, "50%", "tall", null, "1px;color:red"]) {
    let error = false;
    try { document.createElement("operations-schedule-card").setConfig({...config(), row_height}); } catch { error = true; }
    assert(error, `invalid row height accepted: ${row_height}`);
  }
});

test("Hide and restore columns by clicking the header without changing modes", async () => {
  localStorage.clear();
  const size = node => node.getBoundingClientRect().width;
  try {
    for (const layout of ["side_by_side", "consecutive"]) for (const widths of [{}, {time_width: 60, column_width: 90}]) {
      const settings = {config: {...config(), days: 1, layout, ...widths}, prices: series(["12.5"]), forecast: series(["40 %"])};
      const f = fixture(settings);
      const rows = () => [...f.root().querySelectorAll("tr:has(td)")];
      const heads = () => [...f.root().querySelectorAll("thead th")];
      const original = size(heads()[2]);
      assert(!heads()[0].querySelector("button"), "Time column can be hidden");
      equal(heads()[2].querySelector("button").getAttribute("aria-expanded"), "true", "expanded state");
      // The whole header is clickable, not only its text.
      heads()[2].scrollIntoView({block: "center"});
      const box = heads()[2].getBoundingClientRect();
      f.root().elementFromPoint(box.left + 3, box.top + 3).click();
      assert(size(heads()[2]) <= 16 && size(rows()[0].cells[2]) <= 16, `hidden width ${size(heads()[2])}`);
      equal(heads()[2].querySelector("button").getAttribute("aria-expanded"), "false", "collapsed state");
      equal(getComputedStyle(f.buttons()[0]).display, "none", "hidden mode button");
      assert(size(heads()[1]) > 40, "other column hidden");
      f.card._render();
      assert(size(heads()[2]) <= 16, "hidden column restored by an update");
      const again = fixture(settings);
      assert(size([...again.root().querySelectorAll("thead th")][2]) <= 16, "hidden column not remembered");
      const strip = again.root().querySelectorAll("tr:has(td)")[3].cells[2];
      strip.scrollIntoView({block: "center"});
      const area = strip.getBoundingClientRect();
      again.root().elementFromPoint(area.left + 7, area.top + area.height / 2).click();
      await tick();
      assert(Math.abs(size([...again.root().querySelectorAll("thead th")][2]) - original) <= 2, "width not restored");
      equal(again.calls.length + f.calls.length, 0, "clicking a hidden column changed a mode");
      assert(!strip.hasAttribute("aria-hidden"), "restored cell hidden from assistive technology");
      again.buttons()[0].click();
      await tick();
      equal(again.calls.length, 1, "restored column is not editable");
      // Data columns work the same, and focus stays on the header.
      const price = again.root().querySelectorAll("thead th")[1].querySelector("button");
      price.focus(); price.click();
      assert(size(price.parentElement) <= 16 && again.root().activeElement === price, "data column or focus");
      again.card._render();
      const active = again.root().activeElement;
      equal(active?.dataset.column, "0-0", "focus lost by an update");
      active.click();
      equal(localStorage.getItem("operations-schedule-card:collapsed:household"), "[]", "stored columns");
    }
    localStorage.setItem("operations-schedule-card:collapsed:household", "{broken");
    assert(fixture().buttons().length > 0, "invalid stored columns break the card");
  } finally { localStorage.clear(); }
});

test("Distinguish repeated local times and reject ambiguous local data", async () => {
  const f = fixture({prices: series(["ambiguous"], "2026-10-25 02:00")});
  const text = f.root().textContent;
  assert(text.includes("02:00 UTC+02:00") && text.includes("02:00 UTC+01:00"), "DST labels missing");
  assert(text.includes("ambiguous local timestamp"), "DST data validation missing");
  const valid = fixture({prices: series([12, 13])});
  assert(valid.root().textContent.includes("12") && valid.root().textContent.includes("13"), "repeated hours missing");
});

test("Render complete spring and autumn DST days with the correct number of slots", async () => {
  for (const [first, count, invalid] of [
    ["2026-03-28T23:00:00Z", 23, "2026-03-29 02:00"],
    ["2026-10-24T22:00:00Z", 25, "2026-10-25 02:00"],
  ]) {
    const state = snapshot();
    state.attributes.start = first;
    state.attributes.devices[0].slots = Array.from({length: count}, (_, index) => ({
      mode: null, source: "unset",
    }));
    const f = fixture({snapshot: state, prices: series(["invalid"], invalid)});
    equal(f.buttons().length, count, "DST slot count");
    assert(f.root().textContent.includes(count === 23 ? "nonexistent local timestamp" : "ambiguous local timestamp"), "invalid DST time accepted");
  }
});

test("Match compact timestamps and display untrusted text safely", async () => {
  const f = fixture({prices: series(["<img src=x onerror=alert(1)>", null, "<b>safe</b>"])});
  const root = f.root();
  assert(root.textContent.includes("<b>safe</b>") && !root.querySelector("b"), "text was treated as HTML");
  assert(root.textContent.includes("No display data"), "missing value is not accessible");
  const misaligned = fixture({prices: series(["bad"], "2026-10-25T00:30:00Z")});
  assert(misaligned.root().textContent.includes("not aligned"), "alignment warning missing");
  const invalid = fixture({prices: series(["bad"], "not a date")});
  assert(invalid.root().textContent.includes("timestamp requires"), "invalid warning missing");
  const legacy = fixture({prices: [{s: start, t: 12}]});
  assert(legacy.root().textContent.includes("invalid data series"), "legacy series accepted");
});

test("Accept Unix, offset ISO, ISO week and unambiguous local timestamps", async () => {
  for (const [first, value] of [
    [1792886400, "unix"], ["2026-10-25T02:00:00+01:00", "offset"],
    ["2026-W43-7T03:00+01", "week"], ["2026-10-25 04:00", "local"],
  ]) {
    const f = fixture({prices: series([value], first)});
    assert(f.root().textContent.includes(value), `${value} missing`);
    assert(!f.root().querySelector('.warning[role="status"]'), "valid data generated a warning");
  }
});

test("Preserve a selected mode when its external display data is missing", async () => {
  const state = snapshot();
  state.attributes.devices[0].slots[0] = {...state.attributes.devices[0].slots[0], mode: "charging", source: "algorithm"};
  const f = fixture({snapshot: state});
  const button = f.buttons()[0];
  assert(button.classList.contains("selected") && button.querySelector(".origin")?.textContent === "A", "selected origin lost");
  assert(button.getAttribute("aria-label").includes("no display data"), "missing value label absent");
});

test("Cycle a single configured mode without requiring an off mode", async () => {
  const state = snapshot();
  state.attributes.devices[0].modes = [{id: "charging", name: "Charging"}];
  const f = fixture({snapshot: state});
  for (const mode of ["charging", null]) {
    f.buttons()[0].click();
    await tick();
    equal(f.calls.at(-1).service_data.changes[0].slots[0].mode, mode, "cycled mode");
  }
});

test("Display multiline device text beside compact manual and algorithm markers", async () => {
  const state = snapshot();
  state.attributes.devices[0].modes[0].name = "Charge\nnow";
  state.attributes.devices[0].slots[0] = {mode: "charging", source: "algorithm"};
  const f = fixture({snapshot: state, forecast: series(["12%\n19%"])});
  const button = f.buttons()[0];
  const marker = button.querySelector(".origin");
  equal(marker.textContent, "A", "algorithm marker");
  equal(marker.title, "Algorithm", "marker tooltip");
  assert(button.getAttribute("aria-label").includes("Algorithm"), "missing accessible origin");
  for (const label of [button.firstElementChild, button.querySelector(".mode-label")]) {
    const range = document.createRange();
    range.selectNodeContents(label);
    const lines = [...range.getClientRects()].filter(rect => rect.width > 0);
    assert(lines.length === 2 && lines[1].top > lines[0].top, "newline collapsed");
    assert(marker.getBoundingClientRect().right <= lines[0].left, "marker overlaps label");
  }
  button.click();
  await tick();
  equal(button.querySelector(".origin").textContent, "M", "manual marker");
  assert(!button.innerText.includes("Manual"), "full origin still visible");
  button.click();
  await tick();
  assert(!button.querySelector(".origin"), "unset has an origin marker");
});

test("Cycle from Unset through the configured modes and back without a dropdown", async () => {
  const f = fixture();
  equal(f.root().querySelectorAll("select").length, 0, "unexpected mode selector");
  const text = () => f.buttons()[0].querySelector(".mode-label").textContent;
  equal(text(), "Unset", "initial text");
  for (const [mode, expected] of [["charging", "Charging"], ["off", "Off"], [null, "Unset"]]) {
    f.buttons()[0].click();
    await tick();
    equal(f.calls.at(-1).service_data.changes[0].slots[0].mode, mode, "cycled mode");
    equal(text(), expected, "cell text");
  }
});

test("Queue rapid clicks and use the confirmed revision for each request", async () => {
  let resolveFirst;
  const f = fixture({callWS(message, api) {
    if (message.type === "get_states") return Object.values(api.hass.states);
    if (api.calls.length === 1) return new Promise(resolve => { resolveFirst = resolve; });
    const state = structuredClone(api.hass.states[id]); state.attributes.revision = 2; state.state = "2";
    state.attributes.devices[0].slots[0].mode = "off"; state.attributes.devices[0].slots[0].source = "manual";
    api.publish(state);
    return {response: {revision: 2, applied: 1, skipped: []}};
  }});
  f.buttons()[0].click();
  assert(f.buttons()[0].textContent.includes("Pending"), "pending not shown");
  await tick();
  f.buttons()[0].click();
  await tick();
  equal(f.calls.length, 1, "parallel write started");
  const state = structuredClone(f.hass.states[id]); state.state = "1"; state.attributes.revision = 1;
  state.attributes.devices[0].slots[0].mode = "charging"; state.attributes.devices[0].slots[0].source = "manual";
  f.publish(state);
  resolveFirst({response: {revision: 1, applied: 1, skipped: []}});
  await tick(); await tick();
  equal(f.calls.length, 2, "queued edit not sent");
  equal(f.calls[1].service_data.expected_revision, 1, "queued revision");
  equal(f.calls[1].service_data.changes[0].slots[0].mode, "off", "queued mode");
});

test("Save only the final mode after cycling through modes in the running slot", async () => {
  editDelay = 1000;
  try {
    const f = fixture();
    const modes = () => f.calls.map(call => call.service_data.changes[0].slots[0].mode);
    f.buttons()[0].click();
    await wait(600);
    f.buttons()[0].click();
    await wait(600);
    equal(f.calls.length, 0, "a further click did not restart the delay");
    assert(f.buttons()[0].textContent.includes("Off · Pending"), "final mode not shown as pending");
    await wait(600);
    equal(JSON.stringify(modes()), '["off"]', "saved modes");
    assert(f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "edit not committed");
  } finally { editDelay = 0; }
});

test("Save other slots at once and merge clicks made during a save", async () => {
  editDelay = 1000;
  try {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const f = fixture();
    const save = f.hass.callWS;
    f.hass.callWS = async message => { await gate; return save(message); };
    f.card.hass = {...f.hass};
    const modes = () => f.calls.map(call => call.service_data.changes[0].slots[0].mode);
    const label = () => f.buttons()[1].querySelector(".mode-label").textContent;
    f.buttons()[1].click();
    assert(f.buttons()[1].classList.contains("pending"), "pending outline missing");
    assert(f.buttons()[1].getAttribute("aria-label").includes("Charging, Pending"), "pending state not accessible");
    equal(label(), "Charging", "label during the save");
    f.buttons()[1].click();
    f.buttons()[1].click();
    f.buttons()[1].click();
    equal(label(), "Charging", "label after cycling");
    f.buttons()[1].click();
    equal(label(), "Off", "final label");
    release();
    await wait(100);
    equal(JSON.stringify(modes()), '["charging","off"]', "saved modes");
    assert(!f.buttons()[1].classList.contains("pending"), "edit not committed");
  } finally { editDelay = 0; }
});

test("Save the running slot at once when another cell is clicked or the card is removed", async () => {
  editDelay = 1000;
  try {
    const f = fixture();
    const starts = () => f.calls.map(call => call.service_data.changes[0].slots[0].start);
    f.buttons()[0].click();
    await tick();
    equal(f.calls.length, 0, "running slot sent without delay");
    f.buttons()[1].click();
    await wait(50);
    equal(JSON.stringify(starts()), '["2026-10-25T00:00:00Z","2026-10-25T01:00:00Z"]', "cells not sent in order");
    f.buttons()[0].click();
    f.card.remove();
    await tick();
    equal(starts()[2], "2026-10-25T00:00:00Z", "edit lost when the card was removed");
    equal(f.calls.length, 3, "edit sent twice");
  } finally { editDelay = 0; }
});

test("Announce a focused edit as pending and then saved in a polite atomic live region", async () => {
  let resolveSave;
  const f = fixture({callWS() {
    return new Promise(resolve => { resolveSave = resolve; });
  }});
  const button = f.buttons()[0];
  button.focus();
  button.click();
  const status = f.root().querySelector("[data-schedule-status]");
  equal(status.getAttribute("aria-live"), "polite", "live priority");
  equal(status.getAttribute("aria-atomic"), "true", "atomic announcement");
  assert(!status.hasAttribute("role"), "live region must not map to a status bar");
  assert(status.textContent.includes("Charging, Pending"), "pending announcement missing");
  await tick();
  const state = structuredClone(f.hass.states[id]); state.state = "1"; state.attributes.revision = 1;
  state.attributes.devices[0].slots[0].mode = "charging"; state.attributes.devices[0].slots[0].source = "manual";
  f.publish(state);
  resolveSave({response: {revision: 1, applied: 1, skipped: []}});
  await tick();
  assert(f.root().querySelector("[data-schedule-status]").textContent.includes("Charging, Manual"), "saved announcement missing");
  assert(f.root().activeElement === button, "edit lost keyboard focus");
});

test("Keep the clicked slot and dashboard position when a forecast refreshes", async () => {
  const f = fixture({config: {...config(), layout: "consecutive"}, forecast: series(Array(25).fill(40))});
  const host = f.card.parentElement;
  host.style.cssText = "height:240px;overflow:auto";
  try {
    const button = f.buttons()[15];
    button.scrollIntoView({block: "center"});
    button.focus({preventScroll: true});
    button.click();
    await tick();
    const top = host.scrollTop;
    assert(top > 0, "dashboard did not scroll");
    f.hass.states["sensor.forecast"] = {state: "ok", attributes: {
      series: series(Array.from({length: 25}, (_, i) => i >= 15 ? 52.5 : 40))}};
    f.card.hass = {...f.hass};
    await tick();
    equal(host.scrollTop, top, "dashboard position");
    assert(f.root().activeElement === button, "forecast replaced the focused button");
    assert(button.textContent.includes("52.5") && button.textContent.includes("Charging"), "stale forecast or mode");
    button.click();
    await tick();
    assert(button.textContent.includes("Off"), "second edit failed");
  } finally {
    host.style.cssText = "";
  }
});

test("Preserve horizontal scrolling and keyboard focus while the card refreshes", async () => {
  const host = document.querySelector("#fixture");
  host.style.width = "320px";
  try {
    const c = config(); c.days = 2;
    const f = fixture({config: c});
    const days = f.root().querySelector(".days");
    assert(days.scrollWidth > days.clientWidth, "fixture did not overflow");
    days.scrollLeft = days.scrollWidth;
    const previous = days.scrollLeft;
    const button = f.buttons().at(-1);
    button.focus({preventScroll: true});
    f.hass.states = {...f.hass.states, "sensor.prices": {state: "ok", attributes: {series: series([12])}}};
    f.card.hass = {...f.hass};
    equal(f.root().querySelector(".days").scrollLeft, previous, "scroll position");
    equal(f.root().activeElement?.dataset.start, button.dataset.start, "keyboard focus");
    const available = f.hass.states[id];
    f.publish({...available, state: "unavailable"});
    f.publish(available);
    equal(f.root().querySelector(".days").scrollLeft, previous, "scroll after availability recovery");
    f.root().querySelector(".days").focus({preventScroll: true});
    f.hass.states = {...f.hass.states, "sensor.prices": {state: "ok", attributes: {series: series([13])}}};
    f.card.hass = {...f.hass};
    assert(f.root().activeElement === f.root().querySelector(".days"), "scroll region focus was lost");
  } finally {
    host.style.width = "";
  }
});

test("Block uncertain timed-out actions and refresh after a late response", async () => {
  const original = window.setTimeout;
  window.setTimeout = (fn, delay, ...args) => original(fn, delay === 15000 ? 15 : delay, ...args);
  let resolveAction;
  try {
    const f = fixture({callWS(message, api) {
      if (message.type === "get_states") return Object.values(api.hass.states);
      return new Promise(resolve => { resolveAction = resolve; });
    }});
    f.buttons()[0].click();
    await tick();
    f.buttons()[0].click();
    await new Promise(resolve => original(resolve, 40));
    assert(f.root().textContent.includes("outcome is uncertain"), "uncertain timeout not shown");
    assert(f.buttons()[0].disabled && !f.buttons()[0].classList.contains("pending"), "uncertain edit was not blocked");
    [...f.root().querySelectorAll("button")].find(button => button.textContent === "Refresh snapshot").click();
    await tick();
    assert(f.buttons()[0].disabled, "refresh unblocked an unsettled action");
    const state = structuredClone(f.hass.states[id]); state.state = "1"; state.attributes.revision = 1;
    state.attributes.devices[0].slots[0].mode = "charging"; state.attributes.devices[0].slots[0].source = "manual";
    f.publish(state);
    resolveAction({response: {revision: 1, applied: 1, skipped: []}});
    await tick(); await tick();
    assert(!f.buttons()[0].disabled && f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "late result did not recover");
    equal(f.calls.filter(call => call.type === "call_service").length, 1, "discarded edit was sent");
  } finally {
    window.setTimeout = original;
  }
});

test("Refetch when an action settles during an in-flight recovery refresh", async () => {
  const original = window.setTimeout;
  window.setTimeout = (fn, delay, ...args) => original(fn, delay === 15000 ? 15 : delay, ...args);
  let resolveAction, resolveRefresh, refreshCount = 0;
  try {
    const f = fixture({callWS(message, api) {
      if (message.type === "call_service") return new Promise(resolve => { resolveAction = resolve; });
      if (++refreshCount === 1) return new Promise(resolve => { resolveRefresh = resolve; });
      return Object.values(api.hass.states);
    }});
    f.buttons()[0].click();
    await new Promise(resolve => original(resolve, 40));
    [...f.root().querySelectorAll("button")].find(button => button.textContent === "Refresh snapshot").click();
    const old = structuredClone(f.hass.states[id]);
    const updated = structuredClone(old); updated.state = "1"; updated.attributes.revision = 1;
    updated.attributes.devices[0].slots[0].mode = "charging"; updated.attributes.devices[0].slots[0].source = "manual";
    f.publish(updated);
    resolveAction({response: {revision: 1, applied: 1, skipped: []}});
    await tick();
    assert(f.buttons()[0].disabled, "unblocked before the in-flight refresh finished");
    resolveRefresh([old]);
    await tick(); await tick();
    equal(refreshCount, 2, "fresh post-action read not issued");
    assert(!f.buttons()[0].disabled && f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "late action not reconciled");
  } finally {
    window.setTimeout = original;
  }
});

test("Report uncertainty when a timed-out request later rejects", async () => {
  const original = window.setTimeout;
  window.setTimeout = (fn, delay, ...args) => original(fn, delay === 15000 ? 15 : delay, ...args);
  let rejectAction;
  try {
    const f = fixture({callWS(message, api) {
      if (message.type === "get_states") return Object.values(api.hass.states);
      return new Promise((resolve, reject) => { rejectAction = reject; });
    }});
    f.buttons()[0].click();
    await new Promise(resolve => original(resolve, 40));
    rejectAction(new Error("Connection lost"));
    await tick(); await tick();
    assert(!f.buttons()[0].disabled && f.root().textContent.includes("outcome may still be uncertain"), "late rejection was treated as rollback");
    equal(f.calls.filter(call => call.type === "call_service").length, 1, "action was retried");
  } finally {
    window.setTimeout = original;
  }
});

test("Wait for a late success revision before unblocking the card", async () => {
  const original = window.setTimeout;
  window.setTimeout = (fn, delay, ...args) => original(fn, delay === 15000 ? 15 : delay, ...args);
  let resolveAction;
  try {
    const f = fixture({callWS(message, api) {
      if (message.type === "get_states") return Object.values(api.hass.states);
      return new Promise(resolve => { resolveAction = resolve; });
    }});
    f.buttons()[0].click();
    await new Promise(resolve => original(resolve, 40));
    resolveAction({response: {revision: 1, applied: 1, skipped: []}});
    await tick(); await tick();
    assert(f.buttons()[0].disabled && f.root().textContent.includes("Snapshot has not reached revision 1"), "late success accepted an old snapshot");
    const saved = structuredClone(f.hass.states[id]); saved.state = "1"; saved.attributes.revision = 1;
    saved.attributes.devices[0].slots[0].mode = "charging"; saved.attributes.devices[0].slots[0].source = "manual";
    f.publish(saved);
    [...f.root().querySelectorAll("button")].find(button => button.textContent === "Refresh snapshot").click();
    await tick(); await tick();
    assert(!f.buttons()[0].disabled && f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "late confirmed revision did not recover");
  } finally {
    window.setTimeout = original;
  }
});

test("Retry a stalled snapshot refresh without accepting its late result", async () => {
  const original = window.setTimeout;
  window.setTimeout = (fn, delay, ...args) => original(fn, delay === 15000 ? 15 : delay, ...args);
  let refreshCount = 0;
  let resolveOld;
  try {
    const f = fixture({callWS(message, api) {
      if (message.type === "call_service") throw new Error("Disconnected");
      if (++refreshCount === 1) return new Promise(resolve => { resolveOld = resolve; });
      return Object.values(api.hass.states);
    }});
    f.buttons()[0].click();
    await new Promise(resolve => original(resolve, 40));
    assert(f.buttons()[0].disabled && f.root().textContent.includes("Snapshot refresh timed out"), "stalled refresh not reported");
    [...f.root().querySelectorAll("button")].find(button => button.textContent === "Refresh snapshot").click();
    await tick(); await tick();
    assert(!f.buttons()[0].disabled, "successful refresh did not recover");
    resolveOld([]);
    await tick();
    assert(!f.buttons()[0].disabled && !f.root().textContent.includes("Refresh failed"), "late refresh overwrote recovery");
  } finally {
    window.setTimeout = original;
  }
});

test("Do not recover from an acknowledged write using an older snapshot", async () => {
  const original = window.setTimeout;
  window.setTimeout = (fn, delay, ...args) => original(fn, delay === 15000 ? 15 : delay, ...args);
  try {
    const f = fixture({callWS(message, api) {
      if (message.type === "get_states") return Object.values(api.hass.states);
      return {response: {revision: 1, applied: 1, skipped: []}};
    }});
    f.buttons()[0].click();
    await new Promise(resolve => original(resolve, 40));
    assert(f.buttons()[0].disabled && f.root().textContent.includes("Snapshot has not reached revision 1"), "old snapshot unblocked editing");
    const saved = structuredClone(f.hass.states[id]); saved.state = "1"; saved.attributes.revision = 1;
    saved.attributes.devices[0].slots[0].mode = "charging"; saved.attributes.devices[0].slots[0].source = "manual";
    f.publish(saved);
    [...f.root().querySelectorAll("button")].find(button => button.textContent === "Refresh snapshot").click();
    await tick(); await tick();
    assert(!f.buttons()[0].disabled && f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "confirmed revision did not recover");
  } finally {
    window.setTimeout = original;
  }
});

test("Reject a stale write, clear pending state and refresh the snapshot", async () => {
  const f = fixture({callWS(message, api) {
    if (message.type === "get_states") return Object.values(api.hass.states);
    throw new Error("Revision conflict");
  }});
  f.buttons()[0].click();
  await tick(); await tick();
  assert(f.root().textContent.includes("Revision conflict"), "conflict not displayed");
  assert(!f.buttons()[0].classList.contains("pending") && !f.buttons()[0].disabled, "pending or refresh state wrong");
  assert(f.calls.some(call => call.type === "get_states"), "snapshot not refreshed");
  const unavailable = {...f.hass.states[id], state: "unavailable"};
  f.publish(unavailable);
  assert(f.root().textContent.includes("snapshot is unavailable"), "refresh hid a later unavailable snapshot");
});

test("Keep edits blocked after a failed refresh and permit an explicit retry", async () => {
  let canRefresh = false;
  const f = fixture({callWS(message, api) {
    if (message.type !== "get_states") throw new Error("Write failed");
    if (!canRefresh) throw new Error("Disconnected");
    return Object.values(api.hass.states);
  }});
  f.buttons()[0].click();
  await tick(); await tick();
  assert(f.buttons()[0].disabled && f.root().textContent.includes("Refresh failed"), "failed refresh did not block edits");
  canRefresh = true;
  [...f.root().querySelectorAll("button")].find(button => button.textContent === "Refresh snapshot").click();
  await tick();
  assert(!f.buttons()[0].disabled && !f.root().textContent.includes("Refresh failed"), "retry did not recover");
});

test("Refresh external data without changing the saved selection", async () => {
  const state = snapshot();
  state.attributes.devices[0].slots[0].mode = "charging";
  state.attributes.devices[0].slots[0].source = "manual";
  const f = fixture({snapshot: state, forecast: series(["55%"])});
  assert(f.buttons()[0].textContent.includes("55%"), "initial value absent");
  f.hass.states = {...f.hass.states, "sensor.forecast": {state: "ok", attributes: {series: series(["70%"])}}};
  f.card.hass = {...f.hass};
  assert(f.buttons()[0].textContent.includes("70%") && f.buttons()[0].querySelector('.origin[title="Manual"]') !== null, "data refresh lost selection");
  equal(f.calls.length, 0, "data refresh mutated plan");
});

test("Update changed selections in place and rebuild when the horizon changes", async () => {
  const f = fixture();
  const first = f.buttons()[0];
  const updated = structuredClone(f.hass.states[id]);
  updated.state = "1"; updated.attributes.revision = 1;
  updated.attributes.devices[0].slots[0].mode = "charging";
  updated.attributes.devices[0].slots[0].source = "algorithm";
  f.publish(updated);
  assert(f.buttons()[0] === first && first.querySelector(".origin")?.textContent === "A", "selection was not updated in place");
  const rebased = structuredClone(updated);
  rebased.attributes.start = "2026-10-24T23:00:00Z";
  f.publish(rebased);
  assert(f.buttons()[0] !== first && f.buttons()[0].dataset.start === "2026-10-24T23:00:00Z", "changed horizon not rebuilt");
  const renamed = structuredClone(rebased);
  renamed.attributes.devices[0].name = "Renamed";
  f.publish(renamed);
  assert(f.root().textContent.includes("Renamed"), "changed device metadata not rebuilt");
  const malformed = structuredClone(renamed);
  malformed.attributes.devices[0] = null;
  f.publish(malformed);
  assert(f.root().textContent.includes("Invalid or incompatible schedule snapshot"), "malformed snapshot not reported");
});

test("Render the full five-day nine-device quarter-hour horizon without stretching data", async () => {
  const state = snapshot();
  state.attributes.time_zone = "UTC";
  state.attributes.start = "2026-12-29T00:00:00Z";
  state.attributes.resolution_minutes = 15;
  const base = Date.parse("2026-12-29T00:00:00Z");
  state.attributes.devices = Array.from({length: 9}, (_, index) => ({
    ...structuredClone(state.attributes.devices[0]), id: `device_${index}`,
    slots: Array.from({length: 480}, () => ({
      mode: null, source: "unset",
    })),
  }));
  const c = {schedule_id: "household", snapshot_entity: id, days: 5, layout: "consecutive",
    columns: [{type: "data", entity: "sensor.prices"},
      ...state.attributes.devices.map(device => ({type: "device", id: device.id}))]};
  const f = fixture({config: c, snapshot: state, prices: series(["one value", "second value"], base / 1000)});
  equal(f.buttons().length, 4320, "device cells");
  equal(f.root().querySelectorAll("tbody").length, 5, "day count");
  equal(f.root().textContent.split("one value").length - 1, 1, "hourly value was stretched");
  const rows = [...f.root().querySelectorAll("tbody:first-of-type tr")];
  assert(rows[1].textContent.includes("one value") && rows[5].textContent.includes("second value"),
    "hourly compact series did not match quarter-hour slots");
  assert(!rows[2].textContent.includes("one value"), "hourly value filled a quarter-hour slot");
});

test("Validate style IDs and values and preserve accessible mode text", async () => {
  const c = config();
  c.mode_styles = {car: {charging: {color: "#fff", background_color: "#176b37", font_size: "14px"}}};
  const state = snapshot(); state.attributes.devices[0].slots[0].mode = "charging"; state.attributes.devices[0].slots[0].source = "manual";
  const f = fixture({config: c, snapshot: state});
  equal(f.buttons()[0].style.fontSize, "14px", "font style");
  assert(f.buttons()[0].getAttribute("aria-label").includes("Charging, Manual"), "accessible selected state missing");
  let rejected = false;
  try { f.card.setConfig({...c, mode_styles: {car: {charging: {color: "red;display:none"}}}}); } catch { rejected = true; }
  assert(rejected, "unsafe CSS accepted");
  f.card.setConfig({...c, mode_styles: {car: {missing: {color: "red"}}}});
  assert(f.root().textContent.includes("Unknown style mode"), "unknown mode not reported");
});

test("Render unavailable snapshots and invalid configuration explicitly", async () => {
  const state = snapshot(); state.state = "unavailable";
  const f = fixture({snapshot: state});
  assert(f.root().textContent.includes("snapshot is unavailable"), "unavailable not reported");
  let rejected = false;
  try { f.card.setConfig({...config(), days: 6}); } catch { rejected = true; }
  assert(rejected, "invalid days accepted");
  rejected = false;
  try { f.card.setConfig({...config(), schedule_id: 123}); } catch { rejected = true; }
  assert(rejected, "numeric schedule ID accepted");
  rejected = false;
  try { f.card.setConfig({...config(), mode_styles: null}); } catch { rejected = true; }
  assert(rejected, "invalid mode styles accepted");
});

test("Reject obsolete and inconsistent snapshot slot structures", async () => {
  const legacy = snapshot();
  legacy.attributes.devices[0].slots[0].start = start;
  assert(fixture({snapshot: legacy}).root().textContent.includes("Invalid snapshot slot"),
    "per-slot timestamps were accepted");
  const missingStart = snapshot();
  delete missingStart.attributes.start;
  assert(fixture({snapshot: missingStart}).root().textContent.includes("Invalid or incompatible schedule snapshot"),
    "snapshot without shared start was accepted");
  const unequal = snapshot();
  unequal.attributes.devices.push({...structuredClone(unequal.attributes.devices[0]), id: "battery"});
  unequal.attributes.devices[1].slots.pop();
  assert(fixture({snapshot: unequal}).root().textContent.includes("Invalid snapshot slots"),
    "unequal device horizons were accepted");
});

test("Hide earlier hours while keeping completed slots read-only and series aligned", async () => {
  const clock = Date.now;
  try {
    const state = snapshot();
    state.attributes.resolution_minutes = 30;
    Date.now = () => Date.parse("2026-10-25T01:35:00Z");
    const full = fixture({snapshot: state});
    assert(full.buttons()[0].disabled && full.buttons()[2].disabled, "past slots editable");
    full.buttons()[0].click();
    equal(full.calls.length, 0, "past edit sent");
    for (const layout of ["consecutive", "side_by_side"]) {
      const f = fixture({snapshot: state, config: {...config(), layout, start_at_current_hour: true},
        forecast: series([10, 20, 30, 40], start, 30)});
      equal(f.buttons()[0].dataset.start, "2026-10-25T01:00:00Z", "wrong repeated hour");
      assert(f.buttons()[0].disabled && !f.buttons()[1].disabled, "wrong boundary");
      assert(f.buttons()[1].textContent.includes("40"), "shifted forecast");
      f.buttons()[1].click();
      await tick();
      equal(f.calls[0].service_data.changes[0].slots[0].start, "2026-10-25T01:30:00Z", "wrong edit");
    }
  } finally { Date.now = clock; }
});

test("Show a summary row per day only when enabled, with supplied texts and styles", async () => {
  const forecast = {...series([1]), styles: {low: {color: "#ffffff", background_color: "#b00020"}},
    day_summaries: {"2026-10-25": {value: "Min 12 %\nMax 95 %", style: "low"}, "2026-10-26": 7, "2026-10-30": "later"}};
  const prices = {...series([10]), day_summaries: {"2026-10-25": "Ø 28.1", "2026-10-26": null}};
  const state = snapshot();
  state.attributes.devices[0].slots = Array.from({length: 49}, () => ({mode: null, source: "unset"}));
  const rows = f => [...f.root().querySelectorAll("tr.summary")];
  const off = fixture({forecast, prices, snapshot: state});
  equal(rows(off).length, 0, "enabled by default");
  equal(off.root().querySelector(".warning"), null, "summaries of a disabled row reported");
  for (const layout of ["consecutive", "side_by_side"]) {
    const f = fixture({forecast, prices, snapshot: state, config: {...config(), days: 2, layout, day_summary_rows: true}});
    equal(rows(f).length, 2, "summary rows");
    equal(rows(f)[0].previousElementSibling?.className, layout === "consecutive" ? "date" : undefined, "position");
    assert(rows(f)[0].nextElementSibling.cells[0].textContent.startsWith("02:00"), "first slot");
    const [price, car] = [...rows(f)[0].cells].slice(1);
    equal(price.textContent, "Ø 28.1", "text");
    equal(car.textContent, "Min 12 %\nMax 95 %", "multi-line text");
    equal(car.style.backgroundColor, "rgb(176, 0, 32)", "style");
    equal(getComputedStyle(car).whiteSpace, "pre-line", "line breaks");
    equal(rows(f)[1].cells[1].textContent, "No display data", "null summary");
    equal(rows(f)[1].cells[2].textContent, "7", "number");
    equal(rows(f)[0].querySelector("button"), null, "summary is not editable");
    equal(f.root().querySelector(".warning"), null, "warning");
  }
});

test("Update, hide and validate summary cells like other cells", async () => {
  const c = {...config(), day_summary_rows: true, row_height: "30px"};
  const f = fixture({config: c, prices: {...series([10]), day_summaries: {"2026-10-25": "old"}}});
  const row = f.root().querySelector("tr.summary");
  equal(row.style.height, "30px", "row height");
  const show = data => {
    f.hass.states = {...f.hass.states, "sensor.prices": {state: "ok", attributes: {series: data}}};
    f.card.hass = {...f.hass};
  };
  show({...series([10]), day_summaries: {"2026-10-25": "<b>new</b>"}});
  equal(row.cells[1].textContent, "<b>new</b>", "update");
  assert(row.isConnected && !row.querySelector("b"), "rebuilt or rendered as HTML");
  show(series([10]));
  equal(row.cells[1].textContent, "No display data", "removed summary");
  f.root().querySelector("button[data-column]").click();
  assert(row.cells[1].classList.contains("collapsed"), "not hidden with its column");
  row.cells[1].click();
  assert(!row.cells[1].classList.contains("collapsed"), "strip does not restore the column");
  for (const [bad, text] of [[["a"], "day_summaries"], [{"25.10.2026": "a"}, "day_summaries"],
    [{"2026-10-25": [1]}, "invalid entry"], [{"2026-10-25": {value: "a", style: "none"}}, "unknown style"]]) {
    show({...series([10]), day_summaries: bad});
    assert(f.root().querySelector(".warning").textContent.includes(text), `not reported: ${text}`);
    equal(f.root().querySelector("tbody tr:nth-child(2) td").textContent, "10", "slot values lost");
  }
  let rejected = false;
  try { f.card.setConfig({...c, day_summary_rows: "yes"}); } catch { rejected = true; }
  assert(rejected, "invalid option accepted");
});

test("Show summaries from a series template", async () => {
  let emit;
  const c = {...config(), day_summary_rows: true, columns: [{type: "data", template_mode: "series", template: "x"}]};
  const f = fixture({config: c, connection: {subscribeMessage(callback) { emit = callback; return Promise.resolve(() => {}); }}});
  const cell = f.root().querySelector("tr.summary td");
  emit({result: {...series([1]), day_summaries: {"2026-10-25": "12 kWh"}}});
  equal(cell.textContent, "12 kWh", "template summary");
});

const realNow = Date.now;
Date.now = () => Date.parse(start);
const results = [];
for (const {objective, run} of tests) {
  try {
    await run();
    results.push(`PASS ${objective}`);
  } catch (error) {
    results.push(`FAIL ${objective}: ${error.stack || error}`);
  }
}
Date.now = realNow;
window.setTimeout = nativeSetTimeout;
document.querySelector("#fixture").replaceChildren();
document.querySelector("#results").textContent = results.join("\n");
document.body.dataset.failures = String(results.filter(result => result.startsWith("FAIL")).length);
