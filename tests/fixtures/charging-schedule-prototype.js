const FORECAST_ENTITY = "sensor.epex_price_prediction_hourly_endprice";
const DAY_AHEAD_ENTITY = "sensor.epex_spot_data_final_price";
const HOUR_MS = 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;
const HISTORY_LOOKBACK_MS = 10 * 24 * HOUR_MS;
const DEFAULT_PLAN_ENTITY = "input_text.charging_schedule_plan";
const DEFAULT_HOME_CHARGING_POWER_ENTITY = "number.sh20t_battery_max_charging_power";

function formatter(timeZone) {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZoneName: "shortOffset",
  });
}

function partsAt(dateFormatter, timestamp) {
  const parts = {};
  for (const part of dateFormatter.formatToParts(timestamp)) {
    if (part.type !== "literal") parts[part.type] = part.value;
  }
  return parts;
}

function dateKey(parts) {
  return `${parts.year}-${parts.month}-${parts.day}`;
}

export function makeDaySlots(timestamp, timeZone) {
  const dateFormatter = formatter(timeZone);
  const today = partsAt(dateFormatter, timestamp);
  const midnight = Date.UTC(Number(today.year), Number(today.month) - 1, Number(today.day));
  const days = Array.from({ length: 3 }, (_, index) => {
    const date = new Date(midnight + index * 24 * HOUR_MS);
    return { key: date.toISOString().slice(0, 10), slots: [] };
  });
  const byDate = new Map(days.map((day) => [day.key, day]));

  for (let instant = midnight - 18 * HOUR_MS; instant < midnight + 90 * HOUR_MS; instant += MINUTE_MS) {
    const parts = partsAt(dateFormatter, instant);
    if (parts.minute !== "00") continue;
    const day = byDate.get(dateKey(parts));
    if (day) {
      day.slots.push({
        start: instant,
        hour: `${parts.hour}:00`,
        offset: parts.timeZoneName,
      });
    }
  }

  for (const day of days) {
    const counts = new Map();
    for (const slot of day.slots) counts.set(slot.hour, (counts.get(slot.hour) || 0) + 1);
    for (const slot of day.slots) {
      slot.label = counts.get(slot.hour) > 1 ? `${slot.hour} ${slot.offset}` : slot.hour;
    }
  }
  return days;
}

function readHourlyPrices(entity, entityId, label) {
  if (!entity || entity.state === "unavailable") {
    return { prices: new Map(), warning: `${label} sensor ${entityId} is unavailable.` };
  }
  const hourly = entity.attributes?.hourly;
  if (!Array.isArray(hourly)) {
    return { prices: new Map(), warning: `${label} sensor ${entityId} has no hourly price data.` };
  }

  const prices = new Map();
  const duplicates = new Set();
  let invalid = 0;
  for (const entry of hourly) {
    if (!entry || !Number.isSafeInteger(entry.s) || !Number.isFinite(entry.t)) {
      invalid++;
      continue;
    }
    if (prices.has(entry.s) || duplicates.has(entry.s)) {
      prices.delete(entry.s);
      duplicates.add(entry.s);
    } else {
      prices.set(entry.s, entry.t);
    }
  }

  const issues = [];
  if (invalid) issues.push(`${invalid} invalid ${label.toLowerCase()} ${invalid === 1 ? "entry" : "entries"}`);
  if (duplicates.size) issues.push(`${duplicates.size} duplicate ${label.toLowerCase()} ${duplicates.size === 1 ? "hour" : "hours"}`);
  return { prices, warning: issues.length ? `Ignored ${issues.join(" and ")}.` : "" };
}

export function readPrices(entity) {
  return readHourlyPrices(entity, FORECAST_ENTITY, "Forecast");
}

export function readDayAheadPrices(entity) {
  return readHourlyPrices(entity, DAY_AHEAD_ENTITY, "Day-ahead");
}

export function readSoc(entity, entityId, label) {
  return readSocValue(entity?.state, entityId, label);
}

function readSocValue(raw, entityId, label) {
  const value = typeof raw === "string" && raw.trim() !== "" ? Number(raw) : NaN;
  if (raw === undefined || raw === "unavailable" || raw === "unknown" ||
      !Number.isFinite(value) || value < 0 || value > 100) {
    return {
      value: "—",
      percent: null,
      warning: `${label} SOC sensor ${entityId} is unavailable or has an invalid value.`,
    };
  }
  return { value: `${Number(value.toFixed(1))}%`, percent: value, warning: "" };
}

function readChargingPower(entity, entityId, label) {
  if (entityId === null) return { watts: null, warning: "" };
  const raw = entity?.state;
  const watts = typeof raw === "string" && raw.trim() !== "" ? Number(raw) : NaN;
  if (raw === undefined || raw === "unavailable" || raw === "unknown" ||
      !Number.isFinite(watts) || watts < 0) {
    return {
      watts: null,
      warning: `${label} charging power entity ${entityId} is unavailable or has an invalid value.`,
    };
  }
  return { watts, warning: "" };
}

function projectChargingHour(startPercent, capacityKwh, powerW, selected) {
  if (typeof startPercent !== "number" || !Number.isFinite(startPercent)) {
    return { endPercent: null, gainKwh: null };
  }
  if (!selected || capacityKwh === null || powerW === null) {
    return { endPercent: startPercent, gainKwh: null };
  }
  const availableKwh = capacityKwh * (100 - startPercent) / 100;
  const gainKwh = Math.min(powerW / 1000, Math.max(0, availableKwh));
  return {
    endPercent: Math.min(100, startPercent + gainKwh / capacityKwh * 100),
    gainKwh,
  };
}

function formatSoc(percent, capacityKwh, gainKwh = null) {
  if (typeof percent !== "number" || !Number.isFinite(percent)) return "—";
  const shownPercent = Number(percent.toFixed(1));
  const percentGain = gainKwh === null || capacityKwh === null
    ? ""
    : ` (+${Number((gainKwh / capacityKwh * 100).toFixed(1))}%)`;
  const soc = `${shownPercent}%${percentGain}`;
  if (capacityKwh === null) return soc;
  const storedKwh = (capacityKwh * percent / 100).toFixed(2);
  const energyGain = gainKwh === null ? "" : ` (+${gainKwh.toFixed(2)} kWh)`;
  return `${soc} · ${storedKwh} kWh${energyGain}`;
}

function historyTimestamp(row) {
  const timestamp = row.lc ?? row.lu ?? row.last_changed ?? row.last_updated;
  if (typeof timestamp === "number" && Number.isFinite(timestamp)) {
    return timestamp < 100_000_000_000 ? timestamp * 1000 : timestamp;
  }
  if (typeof timestamp === "string") {
    const parsed = Date.parse(timestamp);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export function readHistoricalSoc(rows, entityId, label, slotStart) {
  if (!Array.isArray(rows)) return { value: "—", percent: null, timestamp: null, warning: "" };
  let latest = null;
  for (const row of rows) {
    const timestamp = historyTimestamp(row);
    if (timestamp === null || timestamp > slotStart || (latest && timestamp <= latest.timestamp)) continue;
    latest = { timestamp, raw: row.s ?? row.state };
  }
  if (!latest) return { value: "—", percent: null, timestamp: null, warning: "" };
  return { ...readSocValue(latest.raw, entityId, label), timestamp: latest.timestamp };
}

function capacityKwh(value, defaultValue, label) {
  if (value === undefined) return defaultValue;
  if (value === null && defaultValue === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    throw new Error(`${label} capacity must be a positive number of kWh.`);
  }
  return value;
}

function scheduleSlots(days) {
  return days.flatMap(({ slots }) => slots);
}

function parseSavedPlan(raw, days) {
  if (raw === "" || raw === "unknown") return { selected: new Set(), valid: true };
  let plan;
  try {
    plan = JSON.parse(raw);
  } catch {
    return { selected: new Set(), valid: false, warning: "Saved charging plan is not valid JSON." };
  }
  const slots = scheduleSlots(days);
  const homeBits = plan?.home_battery_charging;
  const carBits = plan?.car_battery_charging;
  if (!plan || !Number.isSafeInteger(plan.timestamp) || plan.timestamp < 0 ||
      typeof homeBits !== "string" || typeof carBits !== "string" ||
      homeBits.length !== carBits.length || homeBits.length > 80 ||
      !/^[01]*$/.test(homeBits) || !/^[01]*$/.test(carBits)) {
    return { selected: new Set(), valid: false, warning: "Saved charging plan has an unsupported format." };
  }

  const selected = new Set();
  const currentSlots = new Set(slots.map((slot) => slot.start / 1000));
  for (let index = 0; index < homeBits.length; index++) {
    const timestamp = plan.timestamp + index * (HOUR_MS / 1000);
    if (!currentSlots.has(timestamp)) continue;
    if (homeBits[index] === "1") selected.add(`sbh:${timestamp * 1000}`);
    if (carBits[index] === "1") selected.add(`car:${timestamp * 1000}`);
  }
  return { selected, valid: true };
}

export function serializePlan(days, selected) {
  const slots = scheduleSlots(days);
  if (!slots.length) throw new Error("Cannot serialize an empty charging schedule.");
  const start = slots[0].start;
  const value = JSON.stringify({
    timestamp: start / 1000,
    home_battery_charging: slots.map((slot) => selected.has(`sbh:${slot.start}`) ? "1" : "0").join(""),
    car_battery_charging: slots.map((slot) => selected.has(`car:${slot.start}`) ? "1" : "0").join(""),
  });
  if (value.length > 255) throw new Error("Charging plan exceeds the input_text helper's 255-character limit.");
  return value;
}

function chargeButton(device, start, selected, date, time, soc, row, column) {
  const label = device === "sbh" ? "SBH battery" : "Car battery";
  const background = selected ? "#176b37" : "transparent";
  const color = selected ? "#fff" : "var(--primary-text-color)";
  return `<button type="button" data-charge-device="${device}" data-charge-start="${start}" aria-label="${label}, ${date} ${time}, SOC ${soc}" aria-pressed="${selected}" style="width:100%;min-height:36px;border:1px solid var(--divider-color);border-radius:4px;background:${background};color:${color};cursor:pointer"><fcc row="${row}" col="${column}" /></button>`;
}

class ChargingSchedulePrototype extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._selected = new Set();
    this._homeBatterySocEntity = "sensor.sh20t_battery_level";
    this._carSocEntity = "sensor.byd_atto_3_battery_level";
    this._homeBatteryCapacityKwh = 20;
    this._carBatteryCapacityKwh = null;
    this._homeBatteryChargingPowerEntity = DEFAULT_HOME_CHARGING_POWER_ENTITY;
    this._carBatteryChargingPowerEntity = null;
    this._planEntity = DEFAULT_PLAN_ENTITY;
    this._planWarning = "";
    this._planValid = false;
    this._lastPlanSensor = undefined;
    this._planSaveGeneration = 0;
    this._planWritePending = false;
    this._lastForecastSensor = undefined;
    this._lastDayAheadSensor = undefined;
    this._lastHomeBatterySocSensor = undefined;
    this._lastCarSocSensor = undefined;
    this._lastHomeBatteryPowerSensor = undefined;
    this._lastCarBatteryPowerSensor = undefined;
    this._lastHour = "";
    this._lastTimeZone = "";
    this._days = null;
    this._dayKey = "";
    this._historyKey = "";
    this._historyRequest = 0;
    this._history = new Map();
    this._historyLoading = false;
    this._historyWarning = "";
    this._ready = false;
    this._onClick = this._onClick.bind(this);
  }

  setConfig(config) {
    if (!config || typeof config !== "object") throw new Error("Card configuration is required.");
    this._homeBatterySocEntity = config.home_battery_soc_entity ??
      config.sbh_soc_entity ?? "sensor.sh20t_battery_level";
    this._carSocEntity = config.car_soc_entity ?? "sensor.byd_atto_3_battery_level";
    if (typeof this._homeBatterySocEntity !== "string" || !this._homeBatterySocEntity.trim() ||
        typeof this._carSocEntity !== "string" || !this._carSocEntity.trim()) {
      throw new Error("SBH and car SOC entity IDs must be non-empty strings.");
    }
    this._homeBatteryCapacityKwh = capacityKwh(
      config.home_battery_capacity_kwh, 20, "Home battery"
    );
    this._carBatteryCapacityKwh = capacityKwh(
      config.car_battery_capacity_kwh, null, "Car battery"
    );
    this._homeBatteryChargingPowerEntity =
      config.home_battery_charging_power_entity ?? DEFAULT_HOME_CHARGING_POWER_ENTITY;
    this._carBatteryChargingPowerEntity = config.car_battery_charging_power_entity ?? null;
    for (const [label, entityId] of [
      ["Home battery", this._homeBatteryChargingPowerEntity],
      ["Car battery", this._carBatteryChargingPowerEntity],
    ]) {
      if (entityId !== null &&
          (typeof entityId !== "string" || !/^(sensor|number)\.[a-z0-9_]+$/.test(entityId))) {
        throw new Error(`${label} charging power entity must be a sensor or number entity ID or null.`);
      }
    }
    this._planEntity = config.plan_entity ?? DEFAULT_PLAN_ENTITY;
    if (typeof this._planEntity !== "string" || !/^input_text\.[a-z0-9_]+$/.test(this._planEntity)) {
      throw new Error("Plan entity must be an input_text entity ID.");
    }
    if (this.isConnected) this._update(true);
  }

  set hass(hass) {
    this._hass = hass;
    if (this.isConnected) this._update();
  }

  connectedCallback() {
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card { padding: 16px; }
        h2 { margin: 0 0 8px; font-size: 1.2em; }
        p { margin: 6px 0; }
        #status { color: var(--warning-color, #b45f06); }
        .days { display: flex; gap: 12px; overflow-x: auto; align-items: flex-start; }
        .day { flex: 1 0 310px; min-width: 310px; }
        h3 { margin: 12px 0 6px; font-size: 1em; }
      </style>
      <ha-card>
        <h2>Charging schedule — prototype</h2>
        <p>Past rows carry forward the last recorded SOC; the current row uses live SOC and future rows carry forward estimated gains from selected hours. Selections are saved to Home Assistant and do not control charging.</p>
        <p>Future charge estimates use the configured power for one full hour at 100% efficiency and are approximate.</p>
        <p>Prices in cent/kWh: day-ahead, * forecast, — unavailable.</p>
        <p id="status" role="status"></p>
        <div class="days"></div>
      </ha-card>`;
    this.shadowRoot.addEventListener("click", this._onClick);
    this._timer = setInterval(() => this._update(), 15000);
    this._loadTimer = setTimeout(() => {
      if (!this._ready) this._status("Flex Cells Card is not loaded. Check its dashboard resource.");
    }, 10000);
    customElements.whenDefined("flex-cells-card").then(() => {
      this._ready = true;
      clearTimeout(this._loadTimer);
      if (this.isConnected) this._update(true);
    });
    this._update(true);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    clearTimeout(this._loadTimer);
    this._historyRequest++;
    this._historyLoading = false;
    this._planSaveGeneration++;
    this._planWritePending = false;
    this.shadowRoot.removeEventListener("click", this._onClick);
  }

  getCardSize() {
    return 12;
  }

  _status(message) {
    const status = this.shadowRoot.querySelector("#status");
    if (status) status.textContent = message;
  }

  _update(force = false) {
    if (!this.isConnected || !this._hass || !this._ready) return;
    const timeZone = this._hass.config?.time_zone;
    if (!timeZone) {
      this._historyRequest++;
      this._historyLoading = false;
      this._historyKey = "";
      this._status("Home Assistant's time zone is unavailable.");
      this.shadowRoot.querySelector(".days").replaceChildren();
      this._lastHour = "";
      return;
    }

    let nowParts;
    try {
      nowParts = partsAt(formatter(timeZone), Date.now());
    } catch (error) {
      this._historyRequest++;
      this._historyLoading = false;
      this._historyKey = "";
      this._status(`Invalid Home Assistant time zone: ${timeZone}.`);
      this.shadowRoot.querySelector(".days").replaceChildren();
      this._lastHour = "";
      console.error("Charging schedule prototype: invalid time zone", error);
      return;
    }

    const forecastSensor = this._hass.states?.[FORECAST_ENTITY];
    const dayAheadSensor = this._hass.states?.[DAY_AHEAD_ENTITY];
    const homeBatterySocSensor = this._hass.states?.[this._homeBatterySocEntity];
    const carSocSensor = this._hass.states?.[this._carSocEntity];
    const homeBatteryPowerSensor = this._homeBatteryChargingPowerEntity
      ? this._hass.states?.[this._homeBatteryChargingPowerEntity]
      : undefined;
    const carBatteryPowerSensor = this._carBatteryChargingPowerEntity
      ? this._hass.states?.[this._carBatteryChargingPowerEntity]
      : undefined;
    const planSensor = this._hass.states?.[this._planEntity];
    const today = dateKey(nowParts);
    const hour = `${today} ${nowParts.hour} ${nowParts.timeZoneName}`;
    if (!force && forecastSensor === this._lastForecastSensor &&
        dayAheadSensor === this._lastDayAheadSensor &&
        homeBatterySocSensor === this._lastHomeBatterySocSensor &&
        carSocSensor === this._lastCarSocSensor &&
        homeBatteryPowerSensor === this._lastHomeBatteryPowerSensor &&
        carBatteryPowerSensor === this._lastCarBatteryPowerSensor &&
        planSensor === this._lastPlanSensor &&
        hour === this._lastHour && timeZone === this._lastTimeZone) return;

    if (!this._days || today !== this._dayKey || timeZone !== this._lastTimeZone) {
      this._days = makeDaySlots(Date.now(), timeZone);
      this._dayKey = today;
    }
    this._lastForecastSensor = forecastSensor;
    this._lastDayAheadSensor = dayAheadSensor;
    this._lastHomeBatterySocSensor = homeBatterySocSensor;
    this._lastCarSocSensor = carSocSensor;
    this._lastHomeBatteryPowerSensor = homeBatteryPowerSensor;
    this._lastCarBatteryPowerSensor = carBatteryPowerSensor;
    this._lastPlanSensor = planSensor;
    this._lastHour = hour;
    this._lastTimeZone = timeZone;
    const historyKey = `${hour}|${timeZone}|${this._homeBatterySocEntity}|${this._carSocEntity}`;
    if (historyKey !== this._historyKey) {
      this._historyKey = historyKey;
      this._history = new Map();
      this._loadHistory(this._days[0].slots[0].start - HISTORY_LOOKBACK_MS, Date.now());
    }
    if (!planSensor || planSensor.state === "unavailable") {
      this._planValid = false;
      this._planWarning = `Persistent plan helper ${this._planEntity} is unavailable.`;
    } else {
      const saved = parseSavedPlan(planSensor.state, this._days);
      this._planValid = saved.valid;
      this._planWarning = saved.warning ?? "";
      if (saved.valid && !this._planWritePending) this._selected = saved.selected;
    }
    this._render(dayAheadSensor, forecastSensor, homeBatterySocSensor, carSocSensor);
  }

  async _loadHistory(start, end) {
    const request = ++this._historyRequest;
    this._historyLoading = true;
    this._historyWarning = "";
    this._render(
      this._hass.states?.[DAY_AHEAD_ENTITY],
      this._hass.states?.[FORECAST_ENTITY],
      this._hass.states?.[this._homeBatterySocEntity],
      this._hass.states?.[this._carSocEntity]
    );
    try {
      if (typeof this._hass.callWS !== "function") {
        throw new Error("Home Assistant history API is unavailable.");
      }
      const history = await this._hass.callWS({
        type: "history/history_during_period",
        start_time: new Date(start).toISOString(),
        end_time: new Date(end).toISOString(),
        entity_ids: [this._homeBatterySocEntity, this._carSocEntity],
        minimal_response: true,
        no_attributes: true,
        significant_changes_only: false,
      });
      if (request !== this._historyRequest || !this.isConnected) return;
      this._history = new Map([
        [this._homeBatterySocEntity, history?.[this._homeBatterySocEntity] ?? []],
        [this._carSocEntity, history?.[this._carSocEntity] ?? []],
      ]);
      this._historyWarning = "";
    } catch (error) {
      if (request !== this._historyRequest || !this.isConnected) return;
      this._history = new Map();
      this._historyWarning = "Past SOC history is unavailable; check Home Assistant Recorder.";
      console.error("Charging schedule prototype: cannot load SOC history", error);
    } finally {
      if (request === this._historyRequest && this.isConnected) {
        this._historyLoading = false;
        this._render(
          this._hass.states?.[DAY_AHEAD_ENTITY],
          this._hass.states?.[FORECAST_ENTITY],
          this._hass.states?.[this._homeBatterySocEntity],
          this._hass.states?.[this._carSocEntity]
        );
      }
    }
  }

  _render(dayAheadSensor, forecastSensor, homeBatterySocSensor, carSocSensor) {
    const dayAhead = readDayAheadPrices(dayAheadSensor);
    const forecast = readPrices(forecastSensor);
    const homeBatterySoc = readSoc(homeBatterySocSensor, this._homeBatterySocEntity, "Home battery");
    const carSoc = readSoc(carSocSensor, this._carSocEntity, "Car");
    const homeBatteryPower = readChargingPower(
      this._hass.states?.[this._homeBatteryChargingPowerEntity],
      this._homeBatteryChargingPowerEntity,
      "Home battery"
    );
    const carBatteryPower = readChargingPower(
      this._hass.states?.[this._carBatteryChargingPowerEntity],
      this._carBatteryChargingPowerEntity,
      "Car"
    );
    this._status([
      dayAhead.warning, forecast.warning, homeBatterySoc.warning, carSoc.warning,
      homeBatteryPower.warning, carBatteryPower.warning,
      this._historyWarning,
      this._historyLoading ? "Loading past SOC history…" : "",
      this._planWarning,
    ].filter(Boolean).join(" "));
    const container = this.shadowRoot.querySelector(".days");
    container.replaceChildren();
    const now = Date.now();
    const currentHourStart = this._days.flatMap(({ slots }) => slots)
      .find((slot) => slot.start <= now && now < slot.start + HOUR_MS)?.start ?? now;
    let projectedHomeSoc = homeBatterySoc.percent;
    let projectedCarSoc = carSoc.percent;

    for (const day of this._days) {
      const section = document.createElement("section");
      section.className = "day";
      const heading = document.createElement("h3");
      heading.textContent = new Intl.DateTimeFormat("en-GB", {
        timeZone: "UTC", weekday: "short", day: "numeric", month: "short", year: "numeric",
      }).format(new Date(`${day.key}T00:00:00Z`));
      section.append(heading);
      const card = document.createElement("flex-cells-card");
      const rows = [];
      const tableRows = [];

      for (const slot of day.slots) {
        const current = slot.start <= now && now < slot.start + HOUR_MS;
        const key = slot.start / 1000;
        const isForecast = !dayAhead.prices.has(key);
        const price = isForecast ? forecast.prices.get(key) : dayAhead.prices.get(key);
        const timeCell = { type: "string", value: current ? `▶ ${slot.label}` : slot.label };
        if (current) timeCell.style = { background: "var(--primary-color)", color: "var(--text-primary-color, white)" };
        const cells = [
          timeCell,
          { type: "string", value: price === undefined ? "—" : `${price.toFixed(2)}${isForecast ? "*" : ""}` },
        ];
        const row = rows.length + 1;
        const homeHistory = slot.start < currentHourStart
          ? readHistoricalSoc(this._history.get(this._homeBatterySocEntity), this._homeBatterySocEntity, "Home battery", slot.start)
          : null;
        const carHistory = slot.start < currentHourStart
          ? readHistoricalSoc(this._history.get(this._carSocEntity), this._carSocEntity, "Car", slot.start)
          : null;
        const buttons = [
          ["sbh", homeHistory ?? homeBatterySoc],
          ["car", carHistory ?? carSoc],
        ].map(([device, soc], index) => {
          const selected = this._selected.has(`${device}:${slot.start}`);
          let display;
          if (slot.start < currentHourStart) {
            const capacity = device === "sbh"
              ? this._homeBatteryCapacityKwh
              : this._carBatteryCapacityKwh;
            display = formatSoc(soc.percent, capacity);
          } else {
            const isHome = device === "sbh";
            const capacity = isHome
              ? this._homeBatteryCapacityKwh
              : this._carBatteryCapacityKwh;
            const power = isHome ? homeBatteryPower.watts : carBatteryPower.watts;
            const projected = isHome ? projectedHomeSoc : projectedCarSoc;
            const charge = projectChargingHour(projected, capacity, power, selected);
            display = formatSoc(projected, capacity, charge.gainKwh);
            if (isHome) projectedHomeSoc = charge.endPercent;
            else projectedCarSoc = charge.endPercent;
          }
          cells.push({ type: "string", value: display });
          return chargeButton(device, slot.start, selected, day.key, slot.label, display, row, index + 3);
        });
        rows.push({ cells });
        tableRows.push(`<tr><td><fcc row="${row}" col="1" /></td><td><fcc row="${row}" col="2" /></td><td>${buttons[0]}</td><td>${buttons[1]}</td></tr>`);
      }

      if (!day.slots.length) {
        const message = document.createElement("p");
        message.textContent = "No local hours exist for this date.";
        section.append(message);
      } else {
        card.setConfig({
          type: "custom:flex-cells-card",
          column_count: 4,
          overflow_x: true,
          custom_template_enabled: true,
          custom_template_html: `<style>
            .charging-schedule-table { width: 100%; border-collapse: collapse; }
            .charging-schedule-table th, .charging-schedule-table td { padding: 2px; text-align: center; }
          </style>
          <table class="charging-schedule-table">
            <thead><tr><th scope="col">Hour</th><th scope="col">ct/kWh</th><th scope="col">${this._homeBatteryCapacityKwh === null ? "Home SOC" : "Home SOC / stored kWh"}</th><th scope="col">${this._carBatteryCapacityKwh === null ? "Car SOC" : "Car SOC / stored kWh"}</th></tr></thead>
            <tbody>${tableRows.join("")}</tbody>
          </table>`,
          rows,
        });
        card.hass = this._hass;
        section.append(card);
      }
      container.append(section);
    }
  }

  _onClick(event) {
    const button = event.composedPath().find((node) =>
      node instanceof HTMLButtonElement && node.dataset.chargeDevice && node.dataset.chargeStart
    );
    if (!button) return;
    const device = button.dataset.chargeDevice;
    const start = Number(button.dataset.chargeStart);
    if (!["sbh", "car"].includes(device) || !Number.isSafeInteger(start)) return;
    if (!this._planValid) {
      this._status(this._planWarning || `Persistent plan helper ${this._planEntity} is unavailable.`);
      return;
    }
    const key = `${device}:${start}`;
    const selected = !this._selected.has(key);
    if (selected) this._selected.add(key);
    else this._selected.delete(key);
    button.setAttribute("aria-pressed", String(selected));
    button.style.background = selected ? "#176b37" : "transparent";
    button.style.color = selected ? "#fff" : "var(--primary-text-color)";
    const generation = ++this._planSaveGeneration;
    this._planWritePending = true;
    let value;
    try {
      value = serializePlan(this._days, this._selected);
    } catch (error) {
      this._selected = parseSavedPlan(this._hass.states?.[this._planEntity]?.state ?? "", this._days).selected;
      this._planWarning = error.message;
      this._planWritePending = false;
      this._render(
        this._hass.states?.[DAY_AHEAD_ENTITY],
        this._hass.states?.[FORECAST_ENTITY],
        this._hass.states?.[this._homeBatterySocEntity],
        this._hass.states?.[this._carSocEntity]
      );
      return;
    }
    this._render(
      this._hass.states?.[DAY_AHEAD_ENTITY],
      this._hass.states?.[FORECAST_ENTITY],
      this._hass.states?.[this._homeBatterySocEntity],
      this._hass.states?.[this._carSocEntity]
    );
    try {
      Promise.resolve(this._hass.callService("input_text", "set_value", {
        entity_id: this._planEntity,
        value,
      })).then(() => {
        if (generation !== this._planSaveGeneration) return;
        this._planWritePending = false;
        this._planWarning = "";
        this._status([
          readDayAheadPrices(this._hass.states?.[DAY_AHEAD_ENTITY]).warning,
          readPrices(this._hass.states?.[FORECAST_ENTITY]).warning,
          this._historyWarning,
        ].filter(Boolean).join(" "));
      }).catch((error) => this._planSaveFailed(error, generation, key, selected));
    } catch (error) {
      this._planSaveFailed(error, generation, key, selected);
    }
  }

  _planSaveFailed(error, generation, key, selected) {
    console.error("Charging schedule prototype: cannot save plan", error);
    if (generation !== this._planSaveGeneration || !this.isConnected) return;
    this._planWritePending = false;
    const plan = parseSavedPlan(this._hass.states?.[this._planEntity]?.state ?? "", this._days);
    if (plan.valid) this._selected = plan.selected;
    else if (selected) this._selected.delete(key);
    else this._selected.add(key);
    this._planWarning = `Could not save charging plan to ${this._planEntity}.`;
    this._render(
      this._hass.states?.[DAY_AHEAD_ENTITY],
      this._hass.states?.[FORECAST_ENTITY],
      this._hass.states?.[this._homeBatterySocEntity],
      this._hass.states?.[this._carSocEntity]
    );
  }
}

if (!customElements.get("charging-schedule-prototype")) {
  customElements.define("charging-schedule-prototype", ChargingSchedulePrototype);
}
