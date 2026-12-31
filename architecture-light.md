# Operations Schedule architecture at a glance

Operations Schedule stores **which mode is planned for each device and time slot**.
Home Assistant sensors, templates and automations supply the information used
to make those choices and decide how to act on them.

## Architecture overview

| Component | Responsibility |
| --- | --- |
| `config.py` | Validates YAML definitions for schedules, devices and modes. |
| `config_flow.py` | Imports the integration entry and handles confirmed schedule resets. |
| `time_model.py` | Builds time slots and local days, including daylight saving transitions. |
| `plan.py` | Stores and validates plans and preserves overlapping selections at rollover. |
| `coordinator.py` | Serializes changes, tracks slot boundaries and coordinates persistence, publication and recovery. |
| `updates.py` | Validates manual and algorithmic updates and protects manual choices and completed slots from algorithms. |
| `sensor.py` | Publishes one complete plan snapshot per schedule and the current mode of each device. |
| `card.py` | Serves the bundled card and loads it in the frontend. |
| `frontend/operations-schedule-card.js` | Displays the plan and external data in Lovelace and submits manual edits. |

## Core design principles

- **Backend ownership.** Slot transitions, rollover and sensor updates continue
  even when every dashboard is closed.
- **One shared plan.** Cards, automations and external planners read the same
  snapshot and submit changes through `operations_schedule.update_slots`.
- **Concurrency protection.** Each update must match the snapshot revision
  and, when present, its generation token. A confirmed reset creates a new
  generation so edits based on the previous plan cannot overwrite it.
- **Manual priority.** Manual edits can target individual slots. Algorithms
  submit a complete plan, and the backend preserves manual selections and
  completed slots. An explicit off mode is a choice. An unset slot is open
  for planning.
- **Consistent time.** UTC instants identify slots. Home Assistant's time zone
  determines local day boundaries, including shorter and longer days during
  daylight saving transitions.
- **Separation of responsibilities.** Pricing, forecasts, optimization and
  physical device control stay outside the integration. Display templates
  can change independently of stored selections.
- **Save before publishing.** The backend saves a changed plan before updating
  its sensors. It emits a plan-change event after successful publication.

## How Home Assistant fits in

For example, an EV charging dashboard can use a price sensor and a helper
for the target battery level. A Jinja template can combine those inputs with
the plan to display a forecast. A separate automation can read the car's
current-mode sensor and decide whether to start or stop charging.

Some setups need additional helpers or template sensors. Once the inputs
are available, you can edit card templates directly and update reloadable
Home Assistant templates and automations without changing the integration
code or restarting Home Assistant.

See the [README](README.md) for configuration examples and the
[full architecture](operations-schedule-architecture.md) for design details.
