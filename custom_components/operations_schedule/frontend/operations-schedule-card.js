const DAY_MS = 86400000;
const REQUEST_TIMEOUT_MS = 15000;
// Only the running slot switches a device right away, so only its edits wait for further clicks.
const CURRENT_SLOT_DELAY_MS = 1000;
// On touch screens a long press unlocks the table until no cell was tapped for a while.
const HOLD_MS = 600;
const UNLOCKED_MS = 5000;
const MAX_TEMPLATE_BYTES = 32768;
const MAX_SERIES_BYTES = 131072;
const MAX_TEXT_BYTES = 512;
const encoder = new TextEncoder();
const SLUG = /^[a-z0-9_]+$/;
const LOCAL = /^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d)$/;
const ISO = /^(\d{4})(?:-(\d\d)-(\d\d)|(\d\d)(\d\d)|-?W(\d\d)(?:-?(\d))?)[Tt ](\d\d):?(\d\d)(?::?(\d\d)(?:[.,](\d+))?)?(Z|[+-]\d\d(?::?\d\d)?)$/;

class RequestTimeout extends Error {}

function withTimeout(request, message) {
  let timer;
  const timeout = new Promise((resolve, reject) => {
    timer = setTimeout(() => reject(new RequestTimeout(message)), REQUEST_TIMEOUT_MS);
  });
  return Promise.race([request, timeout]).finally(() => clearTimeout(timer));
}

function utc(year, month, day, hour = 0, minute = 0, second = 0) {
  if (year < 1 || year > 9999) throw new Error("invalid date or time");
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  date.setUTCHours(hour, minute, second, 0);
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 ||
      date.getUTCDate() !== day || date.getUTCHours() !== hour ||
      date.getUTCMinutes() !== minute || date.getUTCSeconds() !== second) {
    throw new Error("invalid date or time");
  }
  return date.getTime();
}

function partsFormatter(zone) {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
}

function partsAt(formatter, instant) {
  const result = {};
  for (const part of formatter.formatToParts(new Date(instant))) {
    if (part.type !== "literal") result[part.type] = Number(part.value);
  }
  return result;
}

function wallAt(formatter, instant) {
  const p = partsAt(formatter, instant);
  return utc(p.year, p.month, p.day, p.hour, p.minute, p.second);
}

function parseTimestamp(value, formatter) {
  if (typeof value === "number") {
    if (!Number.isFinite(value) || !Number.isSafeInteger(value * 1000)) {
      throw new Error("invalid or imprecise Unix timestamp");
    }
    return value * 1000;
  }
  if (typeof value !== "string") throw new Error("invalid timestamp");
  const local = LOCAL.exec(value);
  if (local) {
    const wall = utc(...local.slice(1).map(Number));
    const key = value.slice(0, 10);
    formatter.offsetCache ||= new Map();
    let offsets = formatter.offsetCache.get(key);
    if (!offsets) {
      offsets = new Set();
      const midnight = utc(...local.slice(1, 4).map(Number));
      for (let hour = -48; hour <= 72; hour += 6) {
        const sample = midnight + hour * 3600000;
        offsets.add(wallAt(formatter, sample) - sample);
      }
      formatter.offsetCache.set(key, offsets);
    }
    const candidates = [...offsets].map(offset => wall - offset)
      .filter(instant => wallAt(formatter, instant) === wall);
    if (candidates.length !== 1) {
      throw new Error(candidates.length ? "ambiguous local timestamp" : "nonexistent local timestamp");
    }
    return candidates[0];
  }
  const match = ISO.exec(value);
  if (!match) throw new Error("timestamp requires an ISO offset");
  let year = Number(match[1]);
  let month = Number(match[2] || match[4]);
  let day = Number(match[3] || match[5]);
  if (match[6]) {
    const week = Number(match[6]);
    const weekday = Number(match[7] || 1);
    if (week < 1 || week > 53 || weekday < 1 || weekday > 7) throw new Error("invalid ISO week");
    const jan4 = utc(year, 1, 4);
    const monday = jan4 - ((new Date(jan4).getUTCDay() + 6) % 7) * DAY_MS;
    const result = new Date(monday + ((week - 1) * 7 + weekday - 1) * DAY_MS);
    const thursday = new Date(monday + ((week - 1) * 7 + 3) * DAY_MS);
    if (thursday.getUTCFullYear() !== year) throw new Error("invalid ISO week");
    year = result.getUTCFullYear();
    month = result.getUTCMonth() + 1;
    day = result.getUTCDate();
  }
  const fraction = match[11] || "";
  if (fraction.slice(6).replace(/0/g, "") || fraction.slice(3).replace(/0/g, "")) {
    throw new Error("timestamp is not aligned to a slot");
  }
  let instant = utc(year, month, day, Number(match[8]), Number(match[9]), Number(match[10] || 0));
  instant += Number((fraction + "000").slice(0, 3));
  if (match[12] !== "Z") {
    const offset = match[12].slice(1).replace(":", "");
    const hours = Number(offset.slice(0, 2));
    const minutes = Number(offset.slice(2) || 0);
    if (hours > 23 || minutes > 59) throw new Error("invalid UTC offset");
    instant -= (match[12][0] === "+" ? 1 : -1) * (hours * 60 + minutes) * 60000;
  }
  return instant;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function validateStyle(style) {
  if (!style || typeof style !== "object" || Array.isArray(style)) throw new Error("Style must be a mapping");
  for (const [key, value] of Object.entries(style)) {
    if (!["color", "background_color", "font_size"].includes(key) || typeof value !== "string") {
      throw new Error(`Invalid style property: ${key}`);
    }
    if (key === "font_size") {
      const match = /^(\d+(?:\.\d+)?)(px|rem|em|%)$/.exec(value);
      if (!match || Number(match[1]) <= 0 || Number(match[1]) > (match[2] === "%" ? 300 : match[2] === "px" ? 48 : 3)) {
        throw new Error("Invalid font_size");
      }
    } else if (!CSS.supports("color", value) || /[;{}]|url\s*\(|var\s*\(/i.test(value)) {
      throw new Error(`Invalid ${key}`);
    }
  }
}

function applyStyle(textNode, cell, ...styles) {
  const style = Object.assign({}, ...styles);
  textNode.style.color = style.color || "";
  cell.style.backgroundColor = style.background_color || "";
  textNode.style.fontSize = style.font_size || "";
}

function sameEntry(a, b) {
  return a?.text === b?.text && JSON.stringify(a?.style) === JSON.stringify(b?.style);
}

function cssWidth(value, name) {
  const width = typeof value === "number" ? `${value}px` : value;
  const match = typeof width === "string" && /^(\d+(?:\.\d+)?)(px|em|rem|ch)$/.exec(width);
  if (!match || Number(match[1]) <= 0) throw new Error(`${name} must be a positive size such as 120, "120px" or "8em"`);
  return width;
}

function markCollapsed(cell, collapsed) {
  cell.classList.toggle("collapsed", collapsed);
  const button = cell.querySelector("button[data-column]");
  if (button) {
    button.setAttribute("aria-expanded", String(!collapsed));
    button.title = collapsed ? `Show column ${button.textContent}` : "Hide column";
  } else if (collapsed) cell.setAttribute("aria-hidden", "true");
  else cell.removeAttribute("aria-hidden");
}

class OperationsScheduleCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: "open"});
    this._queue = [];
    this._settling = null;
    this._busy = false;
    this._awaiting = null;
    this._error = "";
    this._blocked = false;
    this._minimumRevision = null;
    this._minimumGeneration = null;
    this._snapshotCache = new WeakMap();
    this._templateGeneration = 0;
    this._templates = [];
    this._connectionLost = () => {
      this._stopTemplates();
      this._templateConnectionError = "Template connection unavailable";
      this._render();
    };
    this._connectionReady = () => {
      this._templateConnectionError = "";
      this._stopTemplates();
      this._render();
    };
  }

  setConfig(config) {
    if (this._busy || this._awaiting || this._uncertain || this._queue.length) throw new Error("Cannot change card configuration while edits are pending");
    if (!config || typeof config.schedule_id !== "string" || !SLUG.test(config.schedule_id) ||
        typeof config.snapshot_entity !== "string" || !/^sensor\.[a-z0-9_]+$/.test(config.snapshot_entity)) {
      throw new Error("schedule_id and snapshot_entity are required");
    }
    if (config.days !== undefined && (!Number.isInteger(config.days) || config.days < 1 || config.days > 5)) {
      throw new Error("days must be from 1 to 5");
    }
    if (config.start_at_current_hour !== undefined && typeof config.start_at_current_hour !== "boolean") {
      throw new Error("start_at_current_hour must be a boolean");
    }
    if (config.day_summary_rows !== undefined && typeof config.day_summary_rows !== "boolean") {
      throw new Error("day_summary_rows must be a boolean");
    }
    if (config.hide_unset !== undefined && typeof config.hide_unset !== "boolean") {
      throw new Error("hide_unset must be a boolean");
    }
    if (config.layout !== undefined && !["side_by_side", "consecutive"].includes(config.layout)) {
      throw new Error("layout must be side_by_side or consecutive");
    }
    for (const name of ["column_width", "time_width", "row_height"]) {
      if (config[name] !== undefined) cssWidth(config[name], name);
    }
    if (config.table_width !== undefined && config.table_width !== "auto" &&
        !(/^\d+(\.\d+)?%$/.test(config.table_width) && parseFloat(config.table_width) > 0)) {
      cssWidth(config.table_width, "table_width");
    }
    if (!Array.isArray(config.columns) || !config.columns.length) throw new Error("columns must be a non-empty list");
    const seenDevices = new Set();
    let templateCount = 0;
    for (const column of config.columns) {
      if (!column || !["device", "data"].includes(column.type)) throw new Error("Invalid column type");
      if (column.name !== undefined && (typeof column.name !== "string" || !column.name.trim())) throw new Error("Invalid column name");
      if (column.width !== undefined) cssWidth(column.width, "Column width");
      if (column.style !== undefined) validateStyle(column.style);
      if (column.type === "device") {
        if (typeof column.id !== "string" || !SLUG.test(column.id) || seenDevices.has(column.id)) throw new Error("Invalid or duplicate device column");
        seenDevices.add(column.id);
        if (column.entity !== undefined && (typeof column.entity !== "string" || !/^[a-z0-9_]+\.[a-z0-9_]+$/.test(column.entity))) throw new Error("Invalid data entity");
      } else if (column.template === undefined && (typeof column.entity !== "string" || !/^[a-z0-9_]+\.[a-z0-9_]+$/.test(column.entity))) {
        throw new Error("Data column requires an entity");
      }
      if (column.attribute !== undefined && (typeof column.attribute !== "string" || !column.attribute)) throw new Error("Invalid data attribute");
      if (column.template !== undefined) {
        templateCount++;
        if (typeof column.template !== "string" || !column.template.trim() ||
            encoder.encode(column.template).length > MAX_TEMPLATE_BYTES) throw new Error("Invalid or oversized column template");
        if (column.entity !== undefined || column.attribute !== undefined) throw new Error("Template cannot be combined with entity or attribute");
        if (column.template_mode !== undefined && !["slot", "series"].includes(column.template_mode)) throw new Error("Invalid template mode");
      } else if (column.template_mode !== undefined) {
        throw new Error("template_mode requires a template");
      }
    }
    if (templateCount > 9) throw new Error("A card may have at most 9 templates");
    const styles = config.mode_styles === undefined ? {} : config.mode_styles;
    if (!styles || typeof styles !== "object" || Array.isArray(styles)) throw new Error("mode_styles must be a mapping");
    for (const [device, modes] of Object.entries(styles)) {
      if (!SLUG.test(device) || !modes || typeof modes !== "object" || Array.isArray(modes)) throw new Error("Invalid device styles");
      for (const [mode, style] of Object.entries(modes)) {
        if (!SLUG.test(mode)) throw new Error("Invalid mode style ID");
        validateStyle(style);
      }
    }
    if (this._config && (this._config.snapshot_entity !== config.snapshot_entity ||
        this._config.schedule_id !== config.schedule_id)) {
      this._override = null;
      this._error = "";
      this._blocked = false;
      this._savedScroll = null;
      this._discardScroll = true;
    }
    this._stopTemplates();
    this._config = config;
    this._collapsed = this._loadCollapsed();
    this._lastEntities = null;
    if (this.isConnected && this._hass) this.hass = this._hass;
  }

  // Hidden columns are a view preference, so each browser remembers its own.
  _columnKeys() {
    return this._config.columns.map((column, index) => column.type === "device" ? `device:${column.id}`
      : `data:${index}:${column.name || column.entity || ""}`);
  }

  _collapsedStorageKey() { return `operations-schedule-card:collapsed:${this._config.schedule_id}`; }

  _loadCollapsed() {
    try {
      const stored = JSON.parse(localStorage.getItem(this._collapsedStorageKey()));
      return new Set(Array.isArray(stored) ? stored.filter(key => typeof key === "string") : []);
    } catch { return new Set(); }
  }

  _toggleColumn(index) {
    const key = this._columnKeys()[index];
    const collapsed = !this._collapsed.has(key);
    // Reread, because another card of this schedule may have stored its columns.
    const stored = this._loadCollapsed();
    for (const keys of [this._collapsed, stored]) {
      if (collapsed) keys.add(key);
      else keys.delete(key);
    }
    try { localStorage.setItem(this._collapsedStorageKey(), JSON.stringify([...stored])); } catch { /* This view only. */ }
    for (const row of this.shadowRoot.querySelectorAll(".days tr:not(.date)")) markCollapsed(row.cells[index + 1], collapsed);
  }

  set hass(hass) {
    const languageChanged = (this._hass?.locale?.language || this._hass?.language) !==
      (hass.locale?.language || hass.language);
    if (this._connection !== hass.connection) {
      this._detachConnection();
      this._connection = hass.connection;
      this._templateConnectionError = "";
      if (this.isConnected) this._attachConnection();
    }
    this._hass = hass;
    const entity = this._config?.snapshot_entity;
    const previous = this._lastEntities?.get(entity);
    if (this._override) {
      const current = hass.states[entity];
      if (!current || ["unavailable", "unknown"].includes(current.state) ||
          current.attributes.generation !== this._override.attributes.generation ||
          Number(current.attributes.revision) >= Number(this._override.attributes.revision)) {
        this._override = null;
      }
    }
    this._advance();
    const entities = [entity, ...(this._config?.columns.map(column => column.entity).filter(Boolean) || [])];
    const changed = !this._lastEntities || entities.some(id => this._lastEntities.get(id) !== hass.states[id]);
    const displayChanged = !this._lastEntities || entities.slice(1).some(id => this._lastEntities.get(id) !== hass.states[id]);
    this._lastEntities = new Map(entities.map(id => [id, hass.states[id]]));
    if (languageChanged || (changed && !this._updateSnapshotCells(previous, hass.states[entity]))) {
      this._render();
      return;
    }
    if (!changed) return;
    const templated = previous !== hass.states[entity] &&
      this._config.columns.some(column => column.template !== undefined);
    if (templated) this._syncTemplates();
    if (displayChanged || templated) this._refreshDisplay();
  }

  _updateSnapshotCells(previous, current) {
    if (this._override || !this._cellUpdates || !this.shadowRoot.querySelector(".days") || !previous || !current ||
        ["unavailable", "unknown"].includes(previous.state) ||
        ["unavailable", "unknown"].includes(current.state)) return false;
    let before, after;
    try {
      before = this._expandSnapshot(previous);
      after = this._expandSnapshot(current);
    } catch {
      return false;
    }
    if (before.schedule_id !== after.schedule_id || before.time_zone !== after.time_zone ||
        before.generation !== after.generation ||
        before.resolution_minutes !== after.resolution_minutes || !Number.isSafeInteger(after.revision) ||
        !Array.isArray(before.devices) ||
        !Array.isArray(after.devices) || before.devices.length !== after.devices.length) return false;
    const changed = [];
    for (let i = 0; i < before.devices.length; i++) {
      const oldDevice = before.devices[i], newDevice = after.devices[i];
      if (!oldDevice || !newDevice || typeof oldDevice !== "object" || typeof newDevice !== "object" ||
          !Array.isArray(newDevice.modes)) return false;
      if (JSON.stringify([oldDevice.id, oldDevice.name, oldDevice.modes]) !==
          JSON.stringify([newDevice.id, newDevice.name, newDevice.modes]) ||
          !Array.isArray(oldDevice.slots) || !Array.isArray(newDevice.slots) ||
          oldDevice.slots.length !== newDevice.slots.length) return false;
      for (let index = 0; index < oldDevice.slots.length; index++) {
        const oldSlot = oldDevice.slots[index], newSlot = newDevice.slots[index];
        if (!oldSlot || !newSlot || typeof oldSlot !== "object" || typeof newSlot !== "object") return false;
        if (oldSlot.start !== newSlot.start) return false;
        if (oldSlot.mode !== newSlot.mode || oldSlot.source !== newSlot.source) {
          if (newSlot.mode !== null && !newDevice.modes.some(mode => mode.id === newSlot.mode)) return false;
          changed.push([newDevice.id, newSlot]);
        }
      }
    }
    for (const [device, slot] of changed) this._cellUpdates.get(device)?.get(slot.start)?.(slot);
    return true;
  }

  _refreshDisplay(index) {
    if (this._refreshSeries) this._refreshSeries(index);
    else this._render();
  }

  _refreshCell(device, start) {
    const draw = this._cellUpdates?.get(device)?.get(start);
    if (!draw) return;
    const slot = this._snapshot().devices.find(item => item.id === device)?.slots.find(item => item.start === start);
    if (slot) draw(slot);
  }

  connectedCallback() { this._attachConnection(); this._render(); }
  disconnectedCallback() { clearTimeout(this._timer); this._cancelHold(); this._lock(); this._settleEdit(); this._detachConnection(); this._stopTemplates(); }
  getCardSize() { return 12; }
  getGridOptions() { return {columns: 12, rows: "auto", min_columns: 3}; }

  _attachConnection() {
    if (this._connectionAttached || !this._connection?.addEventListener) return;
    this._connection.addEventListener("disconnected", this._connectionLost);
    this._connection.addEventListener("ready", this._connectionReady);
    this._connectionAttached = true;
  }

  _detachConnection() {
    if (this._connectionAttached) {
      this._connection.removeEventListener("disconnected", this._connectionLost);
      this._connection.removeEventListener("ready", this._connectionReady);
    }
    this._connectionAttached = false;
    this._stopTemplates();
  }

  _stopTemplates() {
    this._templateGeneration++;
    for (const entry of this._templates) {
      if (entry?.timer) clearTimeout(entry.timer);
      if (entry?.unsubscribe) this._unsubscribeTemplate(entry.unsubscribe);
    }
    this._templates = [];
    this._templateKey = null;
  }

  _unsubscribeTemplate(unsubscribe) {
    try {
      Promise.resolve(unsubscribe()).catch(error => console.warn("Template unsubscribe failed:", error));
    } catch (error) {
      console.warn("Template unsubscribe failed:", error);
    }
  }

  _syncTemplates() {
    if (!this._config.columns.some(column => column.template !== undefined)) return;
    const state = this._override || this._hass.states[this._config.snapshot_entity];
    if (!state || ["unavailable", "unknown"].includes(state.state)) {
      this._stopTemplates();
      return;
    }
    const snapshot = this._snapshot();
    const key = JSON.stringify(state.attributes);
    if (this._templateKey === key) return;
    const previous = this._templates;
    this._stopTemplates();
    this._templateKey = key;
    const generation = this._templateGeneration;
    this._config.columns.forEach((column, index) => {
      if (column.template === undefined) return;
      const entry = {error: this._templateConnectionError || "", result: null, hasResult: false};
      const old = previous[index];
      // Keep showing the last result until the new subscription answers.
      if (!entry.error && old?.hasResult) {
        entry.result = old.result;
        entry.hasResult = true;
        entry.snapshot = old.snapshot;
      }
      this._templates[index] = entry;
      if (this._templateConnectionError) return;
      const device = column.type === "device" ? state.attributes.devices.find(item => item.id === column.id) : undefined;
      if (column.type === "device" && !device) {
        entry.error = `Unknown device: ${column.id}`;
        return;
      }
      const variables = {plan: state.attributes};
      if (device) variables.device = device;
      let template = column.template;
      if ((column.template_mode || "slot") === "slot") {
        const fields = device ? ", 'mode': device.slots[loop.index0].mode, 'source': device.slots[loop.index0].source" : "";
        template = `{% macro operations_schedule_cell(slot) %}${template}{% endmacro %}
{% set operations_schedule_output = namespace(values=[]) %}
{% for item in plan.devices[0].slots %}
{% set slot = {'index': loop.index0, 'start': (as_datetime(plan.start) + timedelta(minutes=loop.index0 * plan.resolution_minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')${fields}} %}
{% set operations_schedule_output.values = operations_schedule_output.values + [operations_schedule_cell(slot)] %}
{% endfor %}
{{ operations_schedule_output.values | to_json }}`;
      }
      const message = {type: "render_template", template, variables, strict: true, report_errors: true};
      const connection = this._hass.connection;
      if (!connection?.subscribeMessage) {
        entry.error = "Template connection unavailable";
        return;
      }
      const update = event => {
        if (generation !== this._templateGeneration || entry.timedOut) return;
        if (event.error && event.level === "ERROR") {
          entry.error = event.error;
          entry.result = null;
          entry.hasResult = false;
        } else if (Object.hasOwn(event, "result")) {
          try {
            let result = event.result;
            if (typeof result === "string") {
              if (encoder.encode(result).length > MAX_SERIES_BYTES) throw new Error("Template result is too large");
              result = JSON.parse(result);
            }
            if ((column.template_mode || "slot") === "slot") {
              if (!Array.isArray(result) || result.length !== snapshot.devices[0].slots.length) throw new Error("Invalid slot template result");
              result = {start: snapshot.start, resolution_minutes: snapshot.resolution_minutes, values: result};
            }
            if (encoder.encode(JSON.stringify(result)).length > MAX_SERIES_BYTES) throw new Error("Template result is too large");
            entry.result = result;
            entry.snapshot = snapshot;
            entry.hasResult = true;
            entry.error = "";
          } catch (error) {
            entry.result = null;
            entry.hasResult = false;
            entry.error = error.message || String(error);
          }
        } else return;
        this._refreshDisplay(index);
      };
      try {
        entry.timer = setTimeout(() => {
          if (generation !== this._templateGeneration) return;
          entry.timedOut = true;
          entry.error = "Template subscription timed out";
          entry.result = null;
          entry.hasResult = false;
          this._refreshDisplay(index);
        }, REQUEST_TIMEOUT_MS);
        Promise.resolve(connection.subscribeMessage(update, message)).then(unsubscribe => {
          clearTimeout(entry.timer);
          if (generation !== this._templateGeneration || entry.timedOut) this._unsubscribeTemplate(unsubscribe);
          else entry.unsubscribe = unsubscribe;
        }, error => {
          clearTimeout(entry.timer);
          if (generation !== this._templateGeneration) return;
          entry.error = error.message || String(error);
          entry.result = null;
          entry.hasResult = false;
          this._refreshDisplay(index);
        });
      } catch (error) {
        clearTimeout(entry.timer);
        entry.error = error.message || String(error);
      }
    });
  }

  _snapshot() {
    const state = this._override || this._hass?.states[this._config.snapshot_entity];
    if (!state || ["unavailable", "unknown"].includes(state.state)) throw new Error("Schedule snapshot is unavailable");
    return this._expandSnapshot(state);
  }

  _expandSnapshot(state) {
    const data = state.attributes;
    if (!data || typeof data !== "object") throw new Error("Invalid or incompatible schedule snapshot");
    if (data.schedule_id !== this._config.schedule_id) throw new Error("Invalid or incompatible schedule snapshot");
    const cached = this._snapshotCache.get(data);
    if (cached) return cached;
    if (data.schedule_id !== this._config.schedule_id || !Number.isSafeInteger(data.revision) ||
        (data.generation !== undefined && (typeof data.generation !== "string" ||
          !/^[0-9a-f]{32}$/.test(data.generation))) ||
        ![15, 30, 60].includes(data.resolution_minutes) || typeof data.time_zone !== "string" ||
        typeof data.start !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(data.start) ||
        !Array.isArray(data.devices) || !data.devices.length ||
        !data.devices.every(device => device && typeof device === "object")) {
      throw new Error("Invalid or incompatible schedule snapshot");
    }
    const start = Date.parse(data.start);
    if (!Number.isFinite(start) || data.start.startsWith("0000-") ||
        new Date(start).toISOString().replace(".000Z", "Z") !== data.start) {
      throw new Error("Invalid snapshot start");
    }
    const count = data.devices[0].slots?.length;
    if (!Number.isInteger(count) || count < 1 || count > 512 ||
        !data.devices.every(device => Array.isArray(device.slots) && device.slots.length === count)) {
      throw new Error("Invalid snapshot slots");
    }
    const devices = data.devices.map(device => ({
      ...device,
      slots: device.slots.map((slot, index) => {
        const instant = start + index * data.resolution_minutes * 60000;
        if (!slot || typeof slot !== "object" || Array.isArray(slot) ||
            Object.keys(slot).length !== 2 || !Object.hasOwn(slot, "mode") ||
            !Object.hasOwn(slot, "source") ||
            (slot.mode === null ? slot.source !== "unset" :
              typeof slot.mode !== "string" || !["manual", "algorithm"].includes(slot.source)) ||
            !Number.isFinite(new Date(instant).getTime())) throw new Error("Invalid snapshot slot");
        const stamp = new Date(instant).toISOString().replace(".000Z", "Z");
        if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(stamp)) throw new Error("Invalid snapshot range");
        return {...slot, start: stamp};
      }),
    }));
    const expanded = {...data, devices};
    this._snapshotCache.set(data, expanded);
    return expanded;
  }

  _validateDevices(snapshot) {
    const devices = new Map(snapshot.devices.map(device => [device.id, device]));
    for (const column of this._config.columns.filter(item => item.type === "device")) {
      const device = devices.get(column.id);
      if (!device || !Array.isArray(device.modes) || !Array.isArray(device.slots)) throw new Error(`Unknown or invalid device: ${column.id}`);
    }
    for (const [id, modes] of Object.entries(this._config.mode_styles || {})) {
      const device = devices.get(id);
      if (!device || !Array.isArray(device.modes)) throw new Error(`Unknown style device: ${id}`);
      for (const mode of Object.keys(modes)) {
        if (!device.modes.some(item => item.id === mode)) throw new Error(`Unknown style mode: ${id}.${mode}`);
      }
    }
    return devices;
  }

  // Instants whose selection changed since a template result was rendered.
  _changedSelections(id, before) {
    const after = this._snapshot();
    if (!before || before === after) return new Set();
    const old = new Map(before.devices.find(device => device.id === id)?.slots.map(slot => [slot.start, slot]));
    return new Set(after.devices.find(device => device.id === id).slots.filter(slot => {
      const match = old.get(slot.start);
      return !match || match.mode !== slot.mode || match.source !== slot.source;
    }).map(slot => Date.parse(slot.start)));
  }

  _series(column, index, formatter, starts, min, max) {
    const values = new Map();
    const summaries = new Map();
    const warnings = [];
    const templated = column.template !== undefined;
    let series;
    let outdated = new Set();
    if (templated) {
      const entry = this._templates[index];
      if (entry?.error) return {values, summaries, warnings: [`${column.name || column.id || "Template"}: ${entry.error}`]};
      if (!entry?.hasResult) return {values, summaries, warnings};
      series = entry.result;
      if (column.type === "device") outdated = this._changedSelections(column.id, entry.snapshot);
    } else {
      if (!column.entity) return {values, summaries, warnings};
      const state = this._hass.states[column.entity];
      if (!state || ["unavailable", "unknown"].includes(state.state)) {
        return {values, summaries, warnings: [`${column.name || column.entity}: data entity unavailable`]};
      }
      series = state.attributes[column.attribute || "series"];
    }
    const label = column.name || column.id || column.entity || "Template";
    if (!series || typeof series !== "object" || Array.isArray(series) ||
        !Object.keys(series).every(key => ["start", "resolution_minutes", "values", "styles", "day_summaries"].includes(key)) ||
        (Object.hasOwn(series, "styles") && (!series.styles || typeof series.styles !== "object" || Array.isArray(series.styles))) ||
        !Object.hasOwn(series, "start") || !Object.hasOwn(series, "resolution_minutes") ||
        !Object.hasOwn(series, "values") ||
        ![15, 30, 60].includes(series.resolution_minutes) ||
        !Array.isArray(series.values) || series.values.length > 512) {
      return {values, summaries, warnings: [`${label}: invalid data series`]};
    }
    let start;
    try {
      start = parseTimestamp(series.start, formatter);
    } catch (error) {
      return {values, summaries, warnings: [`${label}: ${error.message}`]};
    }
    const last = start + Math.max(0, series.values.length - 1) * series.resolution_minutes * 60000;
    if (!Number.isSafeInteger(last) || !Number.isFinite(new Date(last).getTime()) ||
        new Date(last).getUTCFullYear() > 9999 || new Date(last).getUTCFullYear() < 1) {
      return {values, summaries, warnings: [`${label}: invalid series range`]};
    }
    const styles = new Map();
    for (const [name, style] of Object.entries(series.styles || {})) {
      try {
        validateStyle(style);
        styles.set(name, style);
      } catch (error) {
        styles.set(name, undefined);
        warnings.push(`${label}: style ${name}: ${error.message}`);
      }
    }
    const parseEntry = item => {
      let entry = item, style;
      if (item !== null && typeof item === "object") {
        if (Array.isArray(item) || !Object.keys(item).length ||
            !Object.keys(item).every(key => ["value", "style"].includes(key)) ||
            (item.style !== undefined && item.style !== null && typeof item.style !== "string")) throw new Error("invalid entry");
        entry = item.value ?? null;
        if (typeof item.style === "string") {
          if (!styles.has(item.style)) warnings.push(`${label}: unknown style: ${item.style.slice(0, 64)}`);
          style = styles.get(item.style);
        }
      }
      if (entry !== null && !["string", "number"].includes(typeof entry) ||
          (typeof entry === "number" && (!Number.isFinite(entry) ||
            (Number.isInteger(entry) && !Number.isSafeInteger(entry))))) throw new Error("invalid entry");
      if (templated && encoder.encode(String(entry)).length > MAX_TEXT_BYTES) throw new Error("entry is too large");
      return {text: entry === null ? undefined : String(entry), style};
    };
    if (this._config.day_summary_rows && Object.hasOwn(series, "day_summaries")) {
      const days = series.day_summaries;
      if (!days || typeof days !== "object" || Array.isArray(days) ||
          !Object.keys(days).every(date => /^\d{4}-\d\d-\d\d$/.test(date))) {
        warnings.push(`${label}: day_summaries must map dates (YYYY-MM-DD) to texts`);
      } else {
        for (const [date, item] of Object.entries(days)) {
          try { summaries.set(date, parseEntry(item)); } catch (error) { warnings.push(`${label}: summary ${date}: ${error.message}`); }
        }
      }
    }
    for (const [index, item] of series.values.entries()) {
      if (item === null) continue;
      try {
        const entry = parseEntry(item);
        const instant = start + index * series.resolution_minutes * 60000;
        if (!Number.isSafeInteger(instant) || !Number.isFinite(new Date(instant).getTime())) throw new Error("invalid series range");
        if (instant < min || instant >= max) continue;
        if (!starts.has(instant)) throw new Error("timestamp is not aligned to a slot");
        if (!outdated.has(instant)) values.set(instant, entry);
      } catch (error) {
        warnings.push(`${label}: ${error.message}`);
        if (templated) return {values: new Map(), summaries, warnings};
      }
    }
    return {values, summaries, warnings};
  }

  _queueEdit(device, slot, mode, current) {
    if (this._blocked) return;
    const hadError = Boolean(this._error);
    this._error = "";
    // Cycling passes through other modes; replace unsent choices so only the last is saved.
    const sending = this._busy || this._awaiting ? this._queue[0] : null;
    this._queue = this._queue.filter(edit => edit === sending ||
      edit.device !== device.id || edit.start !== slot.start);
    const edit = {device: device.id, start: slot.start, mode, current};
    this._queue.push(edit);
    clearTimeout(this._editTimer);
    this._settling = current ? edit : null;
    if (current) this._editTimer = setTimeout(() => this._settleEdit(), CURRENT_SLOT_DELAY_MS);
    if (hadError) this._render();
    else this._refreshCell(device.id, slot.start);
    this._drain();
  }

  // A short touch while scrolling looks like a tap, so taps count only while unlocked.
  _unlock() {
    clearTimeout(this._lockTimer);
    this._unlocked = true;
    this.shadowRoot.querySelector(".days")?.classList.add("unlocked");
    this._lockTimer = setTimeout(() => this._lock(), UNLOCKED_MS);
  }

  _lock() {
    clearTimeout(this._lockTimer);
    this._unlocked = false;
    this.shadowRoot.querySelector(".days")?.classList.remove("unlocked");
  }

  // The integration provides a switch for this; without it the table stays protected.
  _firstTapNeedsLong() {
    return !Object.values(this._hass?.states || {}).some(state => state.state === "off" &&
      state.attributes?.card_setting === "first_tap_needs_long" &&
      state.attributes.schedule_id === this._config.schedule_id);
  }

  _startHold(event) {
    this._cancelHold();
    this._touch = event.pointerType === "touch" && this._firstTapNeedsLong();
    this._held = false;
    const button = event.target.closest("button[data-device]");
    if (!this._touch || !event.isPrimary || !button || button.disabled) return;
    button.toggleAttribute("data-holding", true);
    // The browser cancels the pointer as soon as the touch scrolls.
    const end = () => this._cancelHold();
    for (const name of ["pointerup", "pointercancel"]) window.addEventListener(name, end, true);
    const timer = setTimeout(() => {
      this._cancelHold();
      if (!button.isConnected || button.disabled) return;
      this._unlock();
      this._touch = false;
      button.click();
      // Releasing the finger may cause another click, which must not count.
      this._touch = this._held = true;
      navigator.vibrate?.(30);
    }, HOLD_MS);
    this._endHold = () => {
      clearTimeout(timer);
      button.removeAttribute("data-holding");
      for (const name of ["pointerup", "pointercancel"]) window.removeEventListener(name, end, true);
    };
  }

  _cancelHold() {
    this._endHold?.();
    this._endHold = null;
  }

  _settleEdit() {
    clearTimeout(this._editTimer);
    this._settling = null;
    this._drain();
  }

  async _drain() {
    if (this._busy || this._awaiting || !this._queue.length || this._blocked ||
        this._queue[0] === this._settling) return;
    this._busy = true;
    const edit = this._queue[0];
    let request;
    try {
      const snapshot = this._snapshot();
      request = this._hass.callWS({
        type: "call_service", domain: "operations_schedule", service: "update_slots",
        return_response: true,
        service_data: {schedule_id: snapshot.schedule_id, source: "manual",
          expected_revision: snapshot.revision,
          ...(snapshot.generation === undefined ? {} : {expected_generation: snapshot.generation}),
          changes: [{id: edit.device, slots: [{start: edit.start, mode: edit.mode}]}]},
      });
      const result = await withTimeout(request, "Action timed out");
      if (!result?.response || !Number.isSafeInteger(result.response.revision)) throw new Error("Invalid action response");
      if (result.response.generation !== snapshot.generation ||
          this._snapshot().generation !== snapshot.generation) {
        throw new Error("The schedule was reset; review the current snapshot");
      }
      this._awaiting = {edit, revision: result.response.revision, generation: snapshot.generation};
      this._waitTimer = setTimeout(() => {
        this._minimumRevision = result.response.revision;
        this._minimumGeneration = snapshot.generation;
        this._fail("Timed out waiting for the saved snapshot; the action may already have been applied");
      }, REQUEST_TIMEOUT_MS);
      this._advance();
    } catch (error) {
      if (error instanceof RequestTimeout) {
        this._uncertain = true;
        request.then(
          result => this._lateActionSettled(result),
          () => this._lateActionSettled()
        );
        await this._fail("Action timed out; its outcome is uncertain and it may still complete. Editing remains blocked until the request settles", false);
      } else {
        await this._fail(error.message || String(error));
      }
    } finally {
      this._busy = false;
      if (!this._awaiting && !this._blocked && this._queue.length) this._drain();
    }
  }

  _advance() {
    if (!this._awaiting) return;
    let snapshot;
    try { snapshot = this._snapshot(); } catch { return; }
    if (snapshot.generation !== this._awaiting.generation) {
      this._fail("The schedule was reset; review the current snapshot");
      return;
    }
    if (snapshot.revision < this._awaiting.revision) return;
    const {edit, revision} = this._awaiting;
    const slot = snapshot.devices.find(device => device.id === edit.device)?.slots.find(item => item.start === edit.start);
    if (snapshot.revision !== revision || !slot || slot.mode !== edit.mode) {
      this._fail("The schedule changed elsewhere; review the current snapshot");
      return;
    }
    clearTimeout(this._waitTimer);
    this._awaiting = null;
    this._queue.shift();
    this._refreshCell(edit.device, edit.start);
    if (!this._busy) this._drain();
  }

  async _fail(message, refresh = true) {
    clearTimeout(this._waitTimer);
    clearTimeout(this._editTimer);
    this._settling = null;
    this._awaiting = null;
    this._queue = [];
    this._blocked = true;
    this._error = `${message}. Pending indicators and unsent edits were cleared; reread the snapshot before retrying.`;
    this._render();
    if (refresh) await this._refresh();
  }

  _lateActionSettled(result) {
    this._uncertain = false;
    if (Number.isSafeInteger(result?.response?.revision)) {
      this._minimumRevision = result.response.revision;
      this._minimumGeneration = result.response.generation;
    }
    this._error = "The timed-out request settled; its outcome may still be uncertain. Review the refreshed snapshot before retrying.";
    if (this._refreshing) {
      this._refreshAfterSettle = true;
    } else {
      this._refresh();
    }
  }

  async _refresh() {
    if (this._refreshing) return;
    this._refreshing = true;
    this._render();
    try {
      const states = await withTimeout(this._hass.callWS({type: "get_states"}), "Snapshot refresh timed out");
      const latest = states.find(state => state.entity_id === this._config.snapshot_entity);
      if (!latest || ["unavailable", "unknown"].includes(latest.state)) throw new Error("Snapshot is unavailable");
      const current = this._hass.states[this._config.snapshot_entity];
      if (current && ["unavailable", "unknown"].includes(current.state)) throw new Error("Snapshot is unavailable");
      const currentIsNewer = current && (current.attributes.generation === latest.attributes.generation ?
        Number(current.attributes.revision) > Number(latest.attributes.revision) :
        Date.parse(current.last_updated) > Date.parse(latest.last_updated));
      this._override = currentIsNewer ? current : latest;
      const snapshot = this._snapshot();
      if (this._minimumRevision != null && snapshot.generation === this._minimumGeneration &&
          snapshot.revision < this._minimumRevision) {
        throw new Error(`Snapshot has not reached revision ${this._minimumRevision}`);
      }
      this._minimumRevision = null;
      this._minimumGeneration = null;
      this._blocked = Boolean(this._uncertain || this._refreshAfterSettle);
      this._error = this._error.split(" Refresh failed: ")[0];
    } catch (error) {
      this._error = `${this._error.split(" Refresh failed: ")[0]} Refresh failed: ${error.message || String(error)}`;
    } finally {
      this._refreshing = false;
    }
    if (this._refreshAfterSettle) {
      this._refreshAfterSettle = false;
      await this._refresh();
      return;
    }
    this._render();
  }

  _render() {
    if (!this.isConnected || !this.shadowRoot || !this._config || !this._hass) return;
    clearTimeout(this._timer);
    this._refreshSeries = null;
    const previousDays = this.shadowRoot.querySelector(".days");
    if (previousDays && !this._discardScroll) this._savedScroll = {left: previousDays.scrollLeft, top: previousDays.scrollTop};
    const active = this.shadowRoot.activeElement;
    const focus = active && {device: active.dataset.device, start: active.dataset.start,
      kind: active.dataset.kind, column: active.dataset.column, region: active.classList.contains("days")};
    const root = element("ha-card");
    this._cellUpdates = new Map();
    const style = element("style");
    style.textContent = `
      :host { display:block; } ha-card { padding:16px; color:var(--primary-text-color); }
      .days { display:flex; gap:16px; align-items:flex-start; overflow-x:auto; }
      .days.consecutive { display:block; } .day { min-width:max-content; }
      table { border-collapse:collapse; width:100%; } caption { font-weight:bold; text-align:center; padding:8px 0; }
      th,td { border:1px solid var(--divider-color,#aaa); padding:3px; text-align:center; vertical-align:middle; }
      th { background:var(--secondary-background-color,#eee); } tr.current { outline:3px solid var(--primary-color,#03a9f4); outline-offset:-3px; }
      button { color:var(--primary-text-color); font:inherit; }
      button { min-height:40px; min-width:90px; border:1px solid var(--divider-color,#888); border-radius:4px; background:var(--card-background-color,#fff); cursor:pointer; }
      button:disabled { cursor:default; }
      td.device { position:relative; padding:0; background:var(--card-background-color,#fff); }
      td.device.selected { background:var(--primary-color,#176b37); }
      button.selected { color:var(--text-primary-color,#fff); }
      button[data-device] { display:block; box-sizing:border-box; width:100%; padding:4px 1em; border:0; border-radius:0; background:none; outline:none; white-space:pre-line; }
      /* The cell carries the color and this overlay the clicks, so both fill rows of any height. */
      button[data-device]::after { content:""; position:absolute; inset:0; }
      button[data-device].pending::after { outline:2px dashed var(--warning-color,#ff9800); outline-offset:-3px; }
      /* Touch screens keep the hover state after a tap. */
      @media(hover:hover) { button[data-device]:not(:disabled):hover::after, button[data-column]:hover::after { background:rgba(127,127,127,.18); } }
      button[data-device] { touch-action:manipulation; -webkit-touch-callout:none; -webkit-user-select:none; user-select:none; }
      /* The delay keeps quick taps and scrolling from flashing. */
      button[data-device][data-holding]::after { background:linear-gradient(var(--warning-color,#ff9800),var(--warning-color,#ff9800)) no-repeat left/0% 100%; opacity:.6; animation:hold ${HOLD_MS - 100}ms linear 100ms forwards; }
      @keyframes hold { to { background-size:100% 100%; } }
      .days.unlocked table { outline:2px solid var(--warning-color,#ff9800); outline-offset:-1px; }
      button[data-device]:focus-visible::after { outline:2px solid var(--primary-text-color); outline-offset:-2px; }
      /* Full-size buttons hide the row outline, so repeat it above them. */
      tr.current td.device::after { content:""; position:absolute; inset:0; z-index:1; pointer-events:none; border:solid var(--primary-color,#03a9f4); border-width:3px 0; }
      tr.current td.device:last-child::after { border-right-width:3px; }
      .sized { box-sizing:border-box; overflow-wrap:anywhere; }
      .sized button { min-width:0; }
      .mode-label { font-size:.8em; }
      /* row_height: only the text may make a row higher than configured. */
      tr.fixed-height > * { padding-top:0; padding-bottom:0; line-height:1.2; }
      /* Leave room for the 3px frame of the current row. */
      tr.fixed-height button[data-device] { min-height:0; padding-top:3px; padding-bottom:3px; }
      .origin { position:absolute; z-index:1; top:2px; left:2px; font:bold 11px/1 sans-serif; }
      button[data-column] { min-width:0; min-height:0; padding:0; border:0; background:none; color:inherit; font:inherit; overflow-wrap:inherit; }
      th.toggle { position:relative; }
      button[data-column]::after { content:""; position:absolute; inset:0; }
      button[data-column]:focus-visible { outline:none; }
      button[data-column]:focus-visible::after { outline:2px solid var(--primary-text-color); outline-offset:-2px; }
      /* A hidden column keeps its cell colors and restores on a click anywhere. */
      .collapsed { box-sizing:border-box; width:14px !important; min-width:14px; max-width:14px; padding-left:0 !important; padding-right:0 !important; overflow:hidden; font-size:0 !important; cursor:pointer; }
      td.collapsed > * { display:none; }
      .collapsed button[data-column]::before { content:"›"; font-size:14px; }
      tr.summary > * { background:var(--secondary-background-color,#eee); font-weight:bold; white-space:pre-line; }
      .warning { color:var(--error-color,#b00020); margin:8px 0; }
      .sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }
      @media(max-width:600px) { ha-card { padding:8px; } .days { gap:8px; } }
    `;
    root.append(style);
    const liveStatus = element("div", undefined, "sr-only");
    liveStatus.setAttribute("aria-live", "polite");
    liveStatus.setAttribute("aria-atomic", "true");
    liveStatus.dataset.scheduleStatus = "true";
    root.append(liveStatus);
    if (this._error) {
      const alert = element("div", this._error, "warning");
      alert.setAttribute("role", "alert");
      root.append(alert);
      if (this._blocked) {
        const retry = element("button", "Refresh snapshot");
        retry.type = "button";
        retry.disabled = this._refreshing;
        retry.addEventListener("click", () => this._refresh());
        root.append(retry);
      }
    }
    try {
      const snapshot = this._snapshot();
      const devices = this._validateDevices(snapshot);
      this._syncTemplates();
      const formatter = partsFormatter(snapshot.time_zone);
      const weekdayFormatter = new Intl.DateTimeFormat(this._hass.locale?.language || this._hass.language || undefined, {
        timeZone: snapshot.time_zone, weekday: "long",
      });
      const first = snapshot.devices[0];
      if (!Array.isArray(first.slots) || !first.slots.length) throw new Error("Schedule contains no slots");
      const duration = snapshot.resolution_minutes * 60000;
      const grouped = new Map();
      for (const slot of first.slots) {
        const instant = Date.parse(slot.start);
        if (!Number.isFinite(instant)) throw new Error("Invalid snapshot slot");
        const p = partsAt(formatter, instant);
        const date = `${p.year}-${String(p.month).padStart(2, "0")}-${String(p.day).padStart(2, "0")}`;
        if (!grouped.has(date)) grouped.set(date, []);
        grouped.get(date).push({start: slot.start, instant, label: `${String(p.hour).padStart(2, "0")}:${String(p.minute).padStart(2, "0")}`});
      }
      const days = [...grouped].slice(0, this._config.days || 5);
      if (this._config.days && this._config.days > grouped.size) throw new Error("days exceeds the schedule horizon");
      const visible = days.flatMap(([, slots]) => slots);
      const starts = new Set(visible.map(slot => slot.instant));
      const readSeries = (column, index) => this._series(column, index, formatter, starts,
        visible[0].instant, visible.at(-1).instant + duration);
      const series = this._config.columns.map(readSeries);
      const displayCells = series.map(() => new Map());
      const summaryCells = series.map(() => new Map());
      const warning = element("div", undefined, "warning");
      warning.setAttribute("role", "status");
      const updateWarnings = () => {
        const message = [...new Set(series.flatMap(item => item.warnings))].join("; ");
        if (message) {
          warning.textContent = message;
          if (!warning.parentNode) root.insertBefore(warning, root.querySelector(".days"));
        } else warning.remove();
      };
      updateWarnings();
      const dayContainer = element("div", undefined, `days ${this._config.layout || "side_by_side"}${this._unlocked ? " unlocked" : ""}`);
      dayContainer.tabIndex = 0;
      dayContainer.setAttribute("role", "region");
      dayContainer.setAttribute("aria-label", "Schedule days");
      dayContainer.addEventListener("pointerdown", event => this._startHold(event));
      dayContainer.addEventListener("contextmenu", event => {
        if (this._touch && event.target.closest("button[data-device]")) event.preventDefault();
      });
      dayContainer.addEventListener("click", event => {
        const cell = event.target.closest("th.toggle, td.collapsed");
        if (cell) this._toggleColumn(cell.cellIndex - 1);
      });
      const deviceSlots = new Map([...devices].map(([id, device]) => [id, new Map(device.slots.map(slot => [slot.start, slot]))]));
      const now = Date.now();
      const localNow = partsAt(formatter, now);
      const hourStart = Math.floor(now / 60000) * 60000 - localNow.minute * 60000;
      const width = value => value === undefined ? "" : cssWidth(value, "width");
      const timeWidth = width(this._config.time_width);
      const widths = this._config.columns.map(column => width(column.width ?? this._config.column_width));
      const rowHeight = width(this._config.row_height);
      const configured = this._config.table_width;
      // Stretching a table whose columns are all sized would override their widths.
      const tableWidth = configured === undefined ? (timeWidth && widths.every(Boolean) ? "auto" : "")
        : configured === "auto" || String(configured).endsWith("%") ? configured : width(configured);
      const columnKeys = this._columnKeys();
      const drawText = (cell, column, item) => {
        const value = item?.text;
        applyStyle(cell, cell, column.style, item?.style);
        if (value !== undefined && value !== "") cell.textContent = value;
        else cell.replaceChildren(element("span", "No display data", "sr-only"));
      };
      let tableCount = 0;
      const makeTable = () => {
        const tableIndex = tableCount++;
        const table = element("table", undefined, "day");
        if (tableWidth) table.style.width = tableWidth;
        if (tableWidth && tableWidth !== "auto") { table.style.minWidth = "0"; table.style.flexShrink = "0"; }
        const header = element("tr");
        const heading = (text, size, index) => {
          const cell = element("th", index === undefined ? text : undefined, size ? "sized" : "");
          cell.style.width = size;
          if (index !== undefined) {
            const button = element("button", text);
            button.type = "button";
            button.dataset.column = `${tableIndex}-${index}`;
            cell.classList.add("toggle");
            cell.append(button);
            markCollapsed(cell, this._collapsed.has(columnKeys[index]));
          }
          header.append(cell);
        };
        heading("Time", timeWidth);
        this._config.columns.forEach((column, index) => heading(column.name || devices.get(column.id)?.name || column.entity || "Data", widths[index], index));
        const head = element("thead"); head.append(header); table.append(head);
        return table;
      };
      const singleTable = this._config.layout === "consecutive" ? makeTable() : null;
      if (singleTable) dayContainer.append(singleTable);
      for (const [date, daySlots] of days) {
        // Filter rows only. Series, templates and repeated-hour labels use the full grid.
        const slots = this._config.start_at_current_hour
          ? daySlots.filter(slot => slot.instant >= hourStart || slot.instant + duration > now)
          : daySlots;
        if (!slots.length) continue;
        const dateHeading = `${weekdayFormatter.format(new Date(slots[0].instant))}, ${date}`;
        const table = singleTable || makeTable();
        if (!singleTable) table.prepend(element("caption", dateHeading));
        const body = element("tbody");
        if (singleTable) {
          const dateRow = element("tr", undefined, "date");
          const heading = element("th", dateHeading);
          heading.colSpan = this._config.columns.length + 1;
          heading.scope = "rowgroup";
          dateRow.append(heading); body.append(dateRow);
        }
        if (this._config.day_summary_rows) {
          const row = element("tr", undefined, "summary");
          if (rowHeight) { row.classList.add("fixed-height"); row.style.height = rowHeight; }
          const heading = element("th", "Day", timeWidth ? "sized" : "");
          heading.scope = "row";
          row.append(heading);
          this._config.columns.forEach((column, index) => {
            const cell = element("td", undefined, widths[index] ? "sized" : "");
            const draw = item => drawText(cell, column, item);
            summaryCells[index].set(date, draw);
            draw(series[index].summaries.get(date));
            if (this._collapsed.has(columnKeys[index])) markCollapsed(cell, true);
            row.append(cell);
          });
          body.append(row);
        }
        const counts = new Map();
        for (const slot of daySlots) counts.set(slot.label, (counts.get(slot.label) || 0) + 1);
        for (const slot of slots) {
          const row = element("tr");
          if (slot.instant <= now && now < slot.instant + duration) { row.className = "current"; row.setAttribute("aria-current", "time"); }
          if (rowHeight) { row.classList.add("fixed-height"); row.style.height = rowHeight; }
          let label = slot.label;
          if (counts.get(label) > 1) {
            const offset = (wallAt(formatter, slot.instant) - slot.instant) / 60000;
            label += ` UTC${offset >= 0 ? "+" : "-"}${String(Math.floor(Math.abs(offset) / 60)).padStart(2, "0")}:${String(Math.abs(offset) % 60).padStart(2, "0")}`;
          }
          const time = element("th", label, timeWidth ? "sized" : ""); time.scope = "row"; row.append(time);
          this._config.columns.forEach((column, index) => {
            const cell = element("td", undefined, `${column.type}${widths[index] ? " sized" : ""}`);
            let entry = series[index].values.get(slot.instant);
            if (column.type === "data") {
              const draw = item => drawText(cell, column, item);
              displayCells[index].set(slot.instant, draw);
              draw(entry);
            } else {
              const device = devices.get(column.id);
              let stored = deviceSlots.get(column.id).get(slot.start);
              if (!stored) throw new Error(`Missing slot for device ${column.id}`);
              let mode;
              const button = element("button");
              button.type = "button";
              button.dataset.device = column.id; button.dataset.start = slot.start; button.dataset.kind = "cycle";
              button.addEventListener("click", event => {
                const now = Date.now();
                if (slot.instant + duration <= now) return;
                // Keyboard activation has no click count.
                if (this._touch && event.detail) {
                  if (this._held) return;
                  if (!this._unlocked) {
                    const status = this.shadowRoot.querySelector("[data-schedule-status]");
                    if (status) status.textContent = `${device.name}, ${date} ${label}: touch and hold to change the mode`;
                    return;
                  }
                  this._unlock();
                }
                const choices = [null, ...device.modes.map(item => item.id)];
                this._queueEdit(device, slot, choices[(choices.indexOf(mode) + 1) % choices.length], slot.instant <= now);
              });
              cell.append(button);
              const draw = value => {
                stored = value;
                const pending = [...this._queue].reverse().find(edit => edit.device === column.id && edit.start === slot.start);
                mode = pending ? pending.mode : value.mode;
                const modeName = mode === null ? "Unset" : device.modes.find(item => item.id === mode)?.name;
                if (modeName === undefined) throw new Error(`Unknown snapshot mode: ${mode}`);
                const origin = pending ? "Pending" : value.source === "manual" ? "Manual" : value.source === "algorithm" ? "Algorithm" : "Unset";
                // An empty slot has no origin worth repeating; only show that it is still saving.
                const text = entry?.text;
                const hasTemplateText = column.template !== undefined && !pending && text !== undefined;
                const displayName = hasTemplateText ? text : modeName;
                const stateParts = mode !== null ? [displayName, origin] : pending ? [displayName, "Pending"] : [displayName];
                button.className = `${mode !== null ? "selected" : ""} ${pending ? "pending" : ""}`;
                cell.classList.toggle("selected", mode !== null);
                const completed = slot.instant + duration <= Date.now();
                button.disabled = this._blocked || completed;
                button.title = completed ? "Completed slot" : "";
                button.setAttribute("aria-label", `${device.name}, ${date} ${label}, ${stateParts.join(", ")}${column.template !== undefined ? "" : text === undefined || text === "" ? ", no display data" : `, ${text}`}. ${completed ? "Completed slot" : "Cycle mode"}`);
                button.replaceChildren();
                const showLabel = mode !== null || hasTemplateText || pending?.current || !this._config.hide_unset;
                if (column.template === undefined && text !== undefined && text !== "") {
                  button.append(element("span", text));
                  if (showLabel) button.append(element("br"));
                }
                else if (column.entity) button.append(element("span", "No display data", "sr-only"));
                // Other slots save at once; the outline marks that without a short text change.
                if (showLabel) button.append(element("span", pending?.current ? stateParts.join(" · ") : displayName, "mode-label"));
                if (mode !== null && !pending) {
                  const marker = element("span", value.source === "manual" ? "M" : "A", "origin");
                  marker.title = origin;
                  marker.setAttribute("aria-hidden", "true");
                  button.append(marker);
                }
                applyStyle(button, cell, column.style,
                  mode !== null ? this._config.mode_styles?.[column.id]?.[mode] : undefined,
                  pending ? undefined : entry?.style);
                if (this.shadowRoot.activeElement === button) {
                  const status = this.shadowRoot.querySelector("[data-schedule-status]");
                  if (status) status.textContent = `${device.name}, ${date} ${label}: ${stateParts.join(", ")}`;
                }
              };
              if (!this._cellUpdates.has(column.id)) this._cellUpdates.set(column.id, new Map());
              this._cellUpdates.get(column.id).set(slot.start, draw);
              displayCells[index].set(slot.instant, value => {
                entry = value;
                draw(stored);
              });
              draw(stored);
            }
            if (this._collapsed.has(columnKeys[index])) markCollapsed(cell, true);
            row.append(cell);
          });
          body.append(row);
        }
        table.append(body);
        if (!singleTable) dayContainer.append(table);
      }
      root.append(dayContainer);
      // Keep dashboard scroll anchors and keyboard focus intact on forecast updates.
      this._refreshSeries = only => {
        this._config.columns.forEach((column, index) => {
          if (only === undefined ? !column.entity && column.template === undefined : index !== only) return;
          const next = readSeries(column, index);
          for (const [instant, draw] of displayCells[index]) {
            const value = next.values.get(instant);
            if (!sameEntry(value, series[index].values.get(instant))) draw(value);
          }
          for (const [date, draw] of summaryCells[index]) {
            const value = next.summaries.get(date);
            if (!sameEntry(value, series[index].summaries.get(date))) draw(value);
          }
          series[index] = next;
        });
        updateWarnings();
      };
      const next = visible.find(slot => slot.instant <= now && now < slot.instant + duration);
      this._timer = setTimeout(() => this._render(), next ? Math.max(100, next.instant + duration - now + 50) : 60000);
    } catch (error) {
      this._stopTemplates();
      const alert = element("div", error.message || String(error), "warning");
      alert.setAttribute("role", "alert");
      root.append(alert);
    }
    // Lovelace scrolls outside the card, across multiple shadow roots.
    // Replacing a focused table can reset that viewport even with preventScroll.
    const scrollParents = [];
    if (previousDays && !this._discardScroll) {
      for (let node = this; node; node = node.assignedSlot || node.parentElement || node.getRootNode().host) {
        if (node.scrollTop) scrollParents.push([node, node.scrollTop]);
      }
    }
    this._discardScroll = false;
    this.shadowRoot.replaceChildren(root);
    const daysContainer = this.shadowRoot.querySelector(".days");
    if (this._savedScroll && daysContainer) {
      daysContainer.scrollLeft = this._savedScroll.left;
      daysContainer.scrollTop = this._savedScroll.top;
    }
    if (focus?.region) {
      daysContainer?.focus({preventScroll: true});
    } else if (focus?.column) {
      this.shadowRoot.querySelector(`button[data-column="${focus.column}"]`)?.focus({preventScroll: true});
    } else if (focus?.device) {
      const target = [...this.shadowRoot.querySelectorAll("[data-device]")].find(node =>
        node.dataset.device === focus.device && node.dataset.start === focus.start && node.dataset.kind === focus.kind);
      target?.focus({preventScroll: true});
    }
    if (daysContainer && scrollParents.length) requestAnimationFrame(() => {
      if (!daysContainer.isConnected) return;
      for (const [node, top] of scrollParents) {
        if (node.scrollTop === 0) node.scrollTop = top;
      }
    });
  }
}

if (customElements.get("operations-schedule-card")) {
  console.warn("Operations Schedule card is already loaded; remove any separate dashboard resource for it.");
} else {
  customElements.define("operations-schedule-card", OperationsScheduleCard);
  window.customCards = window.customCards || [];
  window.customCards.push({type: "operations-schedule-card", name: "Operations Schedule", description: "Edit an Operations Schedule plan"});
}
