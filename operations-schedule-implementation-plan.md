# Operations Schedule: implementation plan

Status: Steps 0–7 are implemented in an isolated development scaffold;
Step 8 acceptance is in progress. Physical control is not implemented.
This document records historical implementation stages and test results.
Its Step 6 shared display-sensor design has since been removed and replaced
by the card-local templates described in the current README and architecture.
The [architecture](./operations-schedule-architecture.md) defines the
intended behavior; this document describes a staged way to build and test it.
The first end-to-end integration acceptance test is the prototype comparison
described below. Smaller unit, framework and smoke tests should run throughout
development.

The [development scaffold](./) targets Home Assistant
2026.12.3 and provides validated configuration, persistent plans, schedule
sensors, revision-checked updates and a development card. Empty configuration
raises a Repairs warning and creates no demo sensors; legacy demo registry
entries are removed at startup. An isolated configured example passed Home
Assistant's configuration check. Stage 0's
baseline and API feasibility checks have been completed; Step 7's full
isolated run passed 213 cases. An isolated Developer Tools session also showed
the dummy sensors and their attributes.

## Scope and safeguards

- Build a YAML-configured Home Assistant custom integration and a separate
  Lovelace card. They manage schedule intent, not physical equipment.
- Develop in an isolated Home Assistant configuration and test database.
  The current folder is an existing Home Assistant configuration containing
  real integrations and a database; do not use it as the development test
  instance, restart it, alter its Recorder settings or connect test actions to
  real devices.
- Keep the existing prototype card (represented by the
  [frozen parity fixture](./tests/fixtures/charging-schedule-prototype.js)),
  its helper, templates and rollover automation unchanged until an explicit
  cutover. No automatic import of its existing plan is required.
- Use synthetic entity states, prices and history for automated tests; do not
  copy private production data or secrets into fixtures.
- Price blending, SOC forecasting and optimization are external to the generic
  integration and card. A comparison provider is needed for prototype parity,
  but the scheduler itself must not hardcode these calculations.

## Proposed toolchain

| Purpose | Proposed tools and approach |
| --- | --- |
| Integration runtime | A Home Assistant **custom integration** in a separate development config, using the Python version supported by the selected Home Assistant release. Pin a compatible Home Assistant/Python combination for repeatable tests. |
| Python tests | `pytest` and the official [`pytest-homeassistant`](https://github.com/home-assistant/core/tree/dev/packages/pytest-homeassistant) fixtures. The current [test requirements](./requirements-test.txt) pin `pytest-homeassistant[bluetooth]==2026.12.3`, matching Home Assistant; the extra supplies compatible dependencies required by its test fixtures, not a Bluetooth integration in this project. The formerly recommended `pytest-homeassistant-custom-component` is marked broken by its maintainers and should not be installed alongside the official package. |
| Python checks | Ruff and a type checker such as mypy, scoped to the new integration. Use the chosen Home Assistant version's APIs and existing tooling conventions; add configuration and development dependencies when implementation starts. |
| Manifest and integration checks | Check the custom integration manifest and Home Assistant configuration. Consider the [custom-integration hassfest action](https://github.com/home-assistant/actions/tree/master/hassfest) for CI; the Core `script.hassfest` command requires an appropriate Core checkout and is not assumed to exist in this config directory. |
| Card development | JavaScript ES modules and a browser. Use Node.js and a lightweight test runner if needed for repeatable frontend unit tests; choose supported versions and add a package manifest only as implementation requires. Flex Cells is optional, not a backend dependency. |
| Browser tests | Playwright or an equivalent browser runner for card interactions, rendering and the prototype comparison; a real browser and an isolated running Home Assistant instance are needed for the full acceptance test. |
| Manual inspection | Home Assistant Developer Tools: States, Actions, Events and Template editor; browser developer tools for the card. Use these against the isolated instance. |
| CI | Once the project has its own repository or CI setup, run the focused Python and card tests, lint/type checks and manifest validation. Add browser/Home Assistant integration tests when their environment is reproducible. |

The local check for this plan found Python 3.14.4, but `node` and `docker`
were not in `PATH`, and the existing Home Assistant virtual environment did not
contain `pytest`. This is a point-in-time observation, not a compatibility
guarantee. Do not install development packages into the existing Home
Assistant environment: create a separate environment and verify version
compatibility before installing anything. Docker is optional, not a
requirement; an isolated Home Assistant instance can also run in a separate
virtual environment/config directory. Do not assume Docker is available.

The initial scaffold exists under
the repository root. The expected layout
as development continues is:

```text
custom_components/operations_schedule/
  manifest.json             # custom integration metadata
  __init__.py               # YAML setup and lifecycle
  sensor.py                 # device-mode and snapshot sensors
  services.yaml             # action descriptions
  ...                       # scheduling, storage and template code as needed
www/operations-schedule-card.js
tests/operations_schedule/  # Python tests and synthetic fixtures
tests/frontend/             # card tests if introduced
```

The integration files are under `custom_components/`; the isolated example
configuration is under `config/` and tests are under `tests/`. Paths are relative to the
**isolated development project/config**, not a request to write directly into
the running configuration. Final module boundaries, action names, manifest
metadata and installation method should follow the supported Home Assistant
release.

## Logging strategy for later stages

During each remaining stage, review the new and affected code for actionable
errors and whether optional `DEBUG` messages would help diagnose its behavior.
Use Home Assistant's standard Python logging levels and the
`custom_components.operations_schedule` logger hierarchy, not a separate
verbose-mode setting.

- Report operational failures with enough context to identify the affected
  schedule and cause; make action failures visible to callers as well. Choose
  levels appropriate to the situation and avoid logging the same persistent
  failure on every retry. Recovery can be logged at `INFO`.
- Add `DEBUG` messages where they are useful, for example for startup,
  rollover, availability changes, storage and update decisions. Avoid logging
  every timer tick or every slot. Do not log full plans, raw payloads, secrets
  or other unnecessary private data.
- Review logging for the card separately: use appropriate browser diagnostics
  and visible errors rather than assuming backend logger settings control
  browser output.
- Document how to enable and disable integration debug logging by merging a
  `custom_components.operations_schedule: debug` entry into Home Assistant's
  existing `logger.logs` configuration. Do not modify the user's running
  configuration.
- Add focused tests for meaningful error context and representative debug
  messages, including their absence at normal log levels and avoidance of
  repeated-error spam or sensitive payloads. Do not require a debug message
  for code where it adds no diagnostic value.

## Implementation stages

### 0. Establish the baseline and resolve feasibility

1. Select the target Home Assistant release, compatible Python and test
   dependencies. Create an isolated development configuration and verify
   that it starts without the user's real devices or automations.
2. Record deterministic prototype cases: local clock/time zone, prices,
   sensor/number states, capacities, selected slots and Recorder history.
   Include normal and DST days. These are comparison fixtures, not a new
   source of production data.
3. Before committing to the public API, verify with a small local spike that
   the targeted Home Assistant release supports:
   - YAML-only integration setup with multiple schedules and sensor creation;
   - a shared snapshot sensor with the required structured attributes, a
     service/action returning useful success/conflict/skipped-change responses
     to both automations and the card, and snapshot-before-event ordering;
   - user-supplied Home Assistant templates, dependency tracking and the same
     template text in Developer Tools;
   - realistically sized attributes and action payloads for a supported
     maximum-size plan, plus practical Recorder exclusion guidance;
   - a test-only snapshot entity whose plan attributes are automatically
     excluded by Recorder serialization while its live data and current-mode
     sensor attributes remain available. A real Recorder database test remains
     required in Stage 3.
4. If an assumption fails, record the observed limit and revise the design
   before building against it. Do not silently truncate plans, weaken
   consistency or pretend the dummy integration is production-ready.

For the action spike, distinguish blocking calls, non-blocking calls and the
actual dashboard/WebSocket and automation paths. A queued non-blocking call
can return before a handler fails: verify which errors and response data each
caller actually receives, and determine how clients can reliably present
failure instead of assuming every invocation reports it synchronously.

**Exit:** isolated environment works; target versions and API feasibility are
documented; no live Home Assistant files or services were changed.

#### Stage 0 results

- **Baseline:** [synthetic prototype cases](./tests/fixtures/prototype_baseline.json)
  record inputs and observed output from the existing JavaScript for an
  ordinary day and both Berlin DST transitions. They include selected slots,
  historical/live SOC, pricing precedence and four displayed rows. The
  fixture records the prototype's source hash. Step 7 subsequently uses this
  baseline in an automated side-by-side browser comparison.
- **YAML and sensors:** a separate, test-only integration loaded two
  independently configured schedules and created their sensors. This proves
  the Home Assistant setup mechanism, not production schedule support.
- **Action and ordering:** test handlers returned revision and skipped-slot
  data through blocking calls, a real automation's `response_variable`, and
  the Home Assistant WebSocket `call_service` path. A conflict raised an error
  to blocking and WebSocket callers and stopped the test automation before
  its next action. A non-blocking call returned before its handler failed;
  that failure was logged, not returned to the caller. Home Assistant rejects
  requesting a response with a non-blocking call. A test event listener read
  the new snapshot revision when notified after its publication. The real
  scheduler must implement and test the same guarantees, including storage
  failures and concurrency.
- **Templates:** the same timestamped-series Jinja text produced matching
  results through Home Assistant's template tracker and its WebSocket
  `render_template` command. In an isolated Developer Tools Template editor,
  the same text displayed `24.13`, then updated to `22.23` after its
  synthetic input changed. The editor identified the input entity as a
  dependency. This checks one representative template, not every possible
  template or future scheduler integration.
- **Payload size and Recorder:** synthetic nine-device, five-day plans at
  15-minute resolution were read from Home Assistant's state machine and
  transported both as a WebSocket state response and as an action input.
  The ordinary plan had 4,320 device-slots and a compact JSON plan size of
  319,994 bytes; the fall-transition plan had 4,356 and 322,658 bytes.
  These are serialized plan sizes, not measured wire sizes or a general
  capacity/performance guarantee. The test directly exercised Recorder's
  attribute serialization: in Home Assistant 2026.12.3, attributes larger
  than 16,384 bytes are warned about and **not stored**. Thus snapshots of
  this size are available live, but cannot be recovered from Recorder
  history. Integration-owned persistent storage remains necessary.
- **Automatic attribute exclusion:** a test-only snapshot entity used
  `_unrecorded_attributes` and `MATCH_ALL`. Recorder's attribute serializer
  omitted its small plan and revision attributes, retained standard friendly
  name metadata, and left the live snapshot unchanged. A current-mode test
  sensor's attributes were not excluded. This tests serialization, not a
  Recorder database; the database test remains part of Stage 3.
- **Recorder guidance:** the integration must automatically exclude snapshot
  plan attributes from Recorder using Home Assistant's
  [unrecorded attributes](https://contributors.home-assistant.io/core/entities/state-attributes/#keep-attributes-out-of-the-history)
  mechanism. The live snapshot remains available; its small entity state and
  certain standard metadata may still be recorded. To exclude the entire
  snapshot sensor, users can merge an explicit `recorder: exclude: entities:`
  list into their existing Recorder configuration, or choose a suitably
  narrow `entity_globs` filter. Do not change Recorder settings automatically.
  Check the [Recorder filter precedence](https://www.home-assistant.io/integrations/recorder/#configure-filter):
  an explicitly included entity can override an exclusion. Review exclusions
  after entity renames. Excluding a snapshot removes its Recorder history;
  keep independently useful current-mode sensors included if their history
  is wanted. This guidance has not been tested with a live Recorder database.

The feasibility spike uses synthetic inputs and does not implement plan
storage, mutation, rollover, the card or device control. The full-process
restart, maximum-size performance under load, and prototype parity remain
later-stage work. The test run reported 11 upstream warnings: five existing
deprecations and six aiohttp application/request-key warnings from the new
WebSocket tests.

#### Step 0 and Step 1 baseline tests

These 15 cases also passed in the latest full run. Parameterized cases are
listed separately. The
[feasibility tests](./tests/test_feasibility.py) use
test-only entities and handlers; the remaining cases test the scaffold.

1. **Multiple schedules:** create independent sensors from YAML-style configuration.
2. **Recorder attribute exclusion:** omit snapshot plan attributes during
   serialization while preserving the live snapshot and current-mode attributes.
3. **Ordinary maximum-size plan:** transport a 4,320-entry snapshot and action
   payload through Home Assistant and WebSocket.
4. **Fall-DST maximum-size plan:** repeat the transport check with 4,356 entries.
5. **Blocking and non-blocking actions:** check response, conflict and queued
   error behavior.
6. **WebSocket action and event ordering:** return success/conflict results and
   observe the published snapshot when the plan-change event fires.
7. **Automation action:** consume a response and stop the automation on conflict.
8. **Template tracking:** render the same series through the tracker and
   Template WebSocket, including an input update.
9. **Dummy entities and template:** load the two demo sensors and read the
   snapshot revision in a template.
10. **Demo update:** reject an update to the demo-only schedule without altering
    the dummy snapshot.
11. **Missing schedule ID:** reject an update with no schedule ID.
12. **Invalid schedule ID type:** reject malformed update data without altering
    the dummy snapshot.
13. **Unexpected update field:** reject malformed update data without altering
    the dummy snapshot.
14. **Unknown configuration option:** reject invalid configuration without
    creating entities or an action.
15. **Mocked-storage restart:** restart Home Assistant test instances without
    duplicating demo sensors or their registry entries.

### 1. Minimal integration framework with dummy inputs and outputs

Start with the user's proposed small vertical slice, entirely in the isolated
environment:

1. Add the custom integration manifest, domain, YAML setup/validation and
   sensor platform. Verify startup, shutdown and useful configuration errors.
2. Provide clearly identified, deterministic **test-only** data for one
   schedule: a dummy current-mode sensor and a small dummy snapshot sensor.
   Inspect their state/attributes in Developer Tools and from a test template.
3. Exercise an input path with a test-only echo action, or have the intended
   update action explicitly report “not implemented” until real mutations
   exist. Do not return a success response for a change that was not applied.
   Remove or isolate the dummy action/data before any usable release.
4. Add focused setup/action/sensor tests and a short smoke-test guide. Confirm
   setup does not create controls for or send commands to real equipment.

The automated tests cover dummy states, template access, invalid configuration,
rejected action inputs and a restart using mocked Home Assistant storage. They
do not establish real plan persistence. In a separate temporary Home Assistant
instance, Developer Tools displayed both dummy sensors and the plan's
attributes; its Template editor returned revision `0`.

**Status:** the Step 1 scaffold and its exit criteria are already satisfied
in the isolated development environment. The scaffold remains
non-operational; real configuration and time modeling belong to Step 2.

#### Step 1 test cases

These seven cases passed as part of the latest isolated run:

1. `test_demo_entities_and_template` — load the dummy sensors and read the
   snapshot in a template.
2. `test_update_action_rejects_changes` — reject a well-formed update to the
   demo-only schedule without changing its snapshot.
3. `test_update_action_requires_schedule_id` — reject a missing schedule ID.
4. `test_update_action_rejects_malformed_data[invalid-id-type]` — reject an
   invalid schedule ID type without changing the snapshot.
5. `test_update_action_rejects_malformed_data[unexpected-field]` — reject an
   unexpected update field without changing the snapshot.
6. `test_configuration_rejects_unknown_option` — reject an unknown
   configuration option without creating entities or an action.
7. `test_restart_restores_demo_sensors_without_duplicates` — restart test
   instances using mocked storage without duplicating the dummy sensors.

   The original Step 1 demo behavior was subsequently retired. Current tests
   cover:

   1. **Empty configuration:** show a translated Repairs warning without creating
      demo entities, and reject updates to unknown schedules.
   2. **Legacy cleanup:** remove only the two former demo registry entries,
      including renamed and disabled entries, with or without real schedules.
   3. **Restart and recovery:** remove persisted demo entries and clear the warning
      after a valid schedule is configured.

**Exit:** the isolated integration loads and exposes observable dummy data;
the input path handles valid and invalid calls explicitly. At the end of
Step 1, persistence, rollover and real scheduling were not yet implemented.

### 2. Configuration and time model

1. Implement validated schedule/device/mode configuration, stable IDs,
   optional off modes and a distinct `not_selected` state. Support multiple
   independent schedules, 1–5 local days, 15/30/60-minute slots, and at most
   nine devices and nine modes per device.
2. Generate slots from local day boundaries in Home Assistant's time zone,
   identified by absolute instants. Support exact matching of Unix seconds,
   offset-bearing ISO timestamps and `YYYY-MM-DD HH:MM` local timestamps;
   reject ambiguous/nonexistent local times and invalid or misaligned input.
3. Introduce injectable time for deterministic tests; reconcile slot
   boundaries, startup, midnight rollover and time-zone changes.

**Exit:** slot and validation tests pass, including normal and DST days,
without relying on an open dashboard.

#### Step 2 results

The isolated scaffold validates and normalizes YAML schedules and maintains
independent internal time models. It reconciles slot boundaries, local-day
rollover, clock changes and Home Assistant time-zone changes without an open
dashboard. A periodic one-minute check provides recovery from missed
boundaries. A separately isolated schedule configuration passed Home
Assistant's configuration check. The supported YAML and limits are documented
in the [development README](./README.md).
Timestamp validation rejects invalid offset minutes and prevents sub-microsecond
input from being rounded or truncated onto a slot boundary.

The time model rejects a horizon containing a local day that cannot be divided
into whole slots, such as a 23.5-hour day with hourly slots, and rejects skipped
local dates. The affected internal schedule becomes unavailable, an error is
logged and reconciliation is retried; independent schedules continue. Step 3
exposes the availability of the real schedule sensors.

At the end of Step 2, plan storage, real sensors and plan selections were not
implemented. Step 3 adds the first two; plan updates, a card, automatic
planning and device control remain future work.

#### Step 2 test objectives

The following 64 cases passed in the latest isolated run. Counts include each
parameterized case; the pytest report prints an objective and outcome for each.

1. **Multiple schedules** (1): normalize independent schedules, stable IDs,
   configured modes and equivalent key ordering.
2. **Maximum configuration** (1): accept nine devices, nine modes, five days
   and 15-minute slots.
3. **Invalid configuration** (23): report errors for invalid or floating
   resolution; zero, six or boolean days; invalid ID; empty name; missing
   devices; unknown field; zero or ten devices; duplicate device; zero or ten
   modes; duplicate mode; the removed `disabled_mode` field; `not_selected`, `unknown`
   and `unavailable` mode IDs; an overlong mode ID; boolean ID; empty schedule
   list; and duplicate schedule.
4. **Configured setup** (1): create independent live internal time models and
   real snapshot sensors for multiple schedules.
5. **Real YAML parsing** (1): load a schedule using Home Assistant's YAML
   parser, including a quoted off-mode ID.
6. **Invalid setup** (1): reject a bad schedule before creating demo entities
   or registering the update action.
7. **Normal and DST local days** (9): verify contiguous 15-, 30- and
   60-minute slots on ordinary, Berlin spring-forward and fall-back days,
   including distinct labels for repeated times.
8. **Unusual transitions** (1): handle a half-hour DST change and midnight
   gap; reject an indivisible day and a skipped date.
9. **Five-day horizons** (2): preserve distinct, contiguous 15-minute slots
   on ordinary and fall-DST horizons.
10. **Timestamp formats** (1): match Unix seconds, supported offset ISO
    forms and local time to the same exact slot.
11. **Repeated local time** (1): reject ambiguous local input and distinguish
    the two offset-bearing instants.
12. **Invalid timestamps** (11): reject a nonexistent local time, missing
    offset, invalid local value, invalid offset hour, invalid offset minutes
    in basic and extended forms, out-of-range ISO and local values, boolean
    input, infinite Unix value and out-of-range Unix value.
13. **Slot matching** (1): reject misaligned and outside-horizon instants.
14. **Model reconciliation** (1): update current slot and horizon across
    boundaries, missed days, time-zone changes and clock rewinds.
15. **Home Assistant events** (1): refresh the time model at a slot boundary
    and after a time-zone change.
16. **Injected clock** (1): reconcile deterministically using an injected
    clock rather than the system clock.
17. **Missed midnight** (1): recover the horizon from the actual clock after
    a missed rollover.
18. **Unsupported time-zone change** (1): report an unsupported day without
    blocking another schedule, and recover after a supported zone change.
19. **Unsupported startup** (1): report an unsupported initial day without
    blocking another schedule, and recover when the horizon advances.
20. **Sub-microsecond slot mismatches** (4): reject Unix floats immediately
    before and after a boundary and ISO timestamps with dot or comma
    fractions that would otherwise round or truncate onto that boundary.

Together with the 15 earlier cases, 33 Step 3 cases and 49 Step 4 cases, the
Step 4 full suite passed **161 tests** with 13 upstream warnings.

### 3. Persistent plan, snapshot and current-mode sensors

1. Replace dummy data with the real device-grouped plan and selection origin
   (`manual`, `algorithm`, `unset`). Use integration-owned Home Assistant
   storage; preserve a coherent plan/revision snapshot and report malformed
   or unreadable storage rather than silently clearing it.
2. Restore the plan after restart; rebase at local midnight and after missed
   rollover. Preserve overlapping absolute slots, retain earlier slots only
   for today and initialize new slots as unselected.
3. Expose one current-mode sensor per device and one shared snapshot sensor
   per schedule. Update current modes at boundaries, startup and relevant
   changes, even with no dashboard open.
4. Implement the architecture's reset rules for normalized plan-defining
   configuration or time-zone changes, and preserve the plan for
   display-only/template changes. Exclude snapshot plan attributes from
   Recorder automatically using the snapshot entity class's
   `_unrecorded_attributes` and `MATCH_ALL`; Home Assistant may still record
   the entity state and standard metadata. Document optional exclusion of the
   entire snapshot entity without changing the user's Recorder configuration.
5. Add an isolated **full Home Assistant process restart** test with real
   integration storage and entity-registry files. Keep the existing faster
   mocked-storage restart test as a complementary check; neither test should
   use the live Home Assistant database or configuration.
6. Add lifecycle and integration tests that:
   - Verify configured-schedule timers and listeners are removed on shutdown
     and do not produce duplicate callbacks after restart.
   - Make every schedule unavailable, then verify the periodic retry recovers
     them even when no schedule has an active slot-boundary timer.
   - Exercise actual coordinator callbacks and current-mode sensor updates
     through spring-forward and fall-back transitions, including both
     occurrences of repeated times and all supported slot resolutions.
   - Verify coordinator changes, including error and recovery, reach the
     appropriate real sensors without an open dashboard.
7. Recheck the existing time-model and coordinator logging when connecting
   persistence and real sensors, and apply the logging strategy above to
   startup, rollover, storage and availability transitions.

**Exit:** restart/rollover and sensor-state tests pass; the full snapshot can
be read consistently with its revision and selections. An isolated Recorder
test confirms snapshot plan attributes are absent from history while live
attributes remain available and current-mode history is recorded.

#### Step 3 results

The isolated scaffold now creates a snapshot sensor per configured schedule
and a current-mode sensor per device. Plans include a revision, UTC slot
starts and sparse manual/algorithm selections; new slots are unset.
Rollover and missed-rollover recovery preserve overlapping selections.
Effective schedule or time-zone changes reset the affected plan and are
reported; if the new horizon is unavailable, the reset is persisted before
recovery. Sensor updates do not require an open dashboard.

Each schedule has a separate private file in the isolated configuration's
`.storage` directory. The implementation uses Home Assistant's atomic JSON
helper and strict validation rather than `Store`: in the tested Home
Assistant version, `Store` may start empty after corrupt JSON and may log a
write failure without propagating it. Invalid or unreadable files are left
untouched. A failed atomic write can already have replaced the file: affected
sensors become unavailable, the in-memory plan is discarded, and the file is
reloaded and successfully rewritten before publication resumes. An error is
not a rollback guarantee: after a crash or power loss, the previous state
(including no file on initial creation) or the replacement file may survive.
The [development README](./README.md) documents
recovery, mode ID limits and Recorder behavior.

An isolated SQLite Recorder test confirmed snapshot plan attributes are
excluded while live attributes and current-mode history remain available.
Two separately bootstrapped Home Assistant processes, using real isolated
plan and entity-registry files and a fixed clock, confirmed restart
persistence without duplicate entities after a real integration-written
rollover, including after a reported post-replacement write failure. The update
action and plan-change events were not yet implemented at the end of Step 3;
synthetic selections were seeded for those tests. There is still no card or
physical device control.

#### Step 3 test objectives

The following 33 cases passed as part of the latest full run. Counts
include parameterized cases; the test report prints each objective and result.

1. **Restore and rollover** (1): retain overlapping manual and algorithmic
   choices, discard previous-day choices and persist the new revision.
2. **Configuration and time-zone reset** (1): clear choices and report both
   types of effective change.
3. **Unsupported-zone reset** (1): durably clear choices even if the changed
   time zone cannot generate the current horizon.
4. **Malformed storage** (5): preserve invalid JSON, null, an empty object,
   an unsupported version and duplicate JSON keys; expose unavailability.
5. **Out-of-range storage** (1): reject an impossible stored horizon without
   replacing it.
6. **Independent failure** (1): reject an invalid stored selection while a
   different schedule stays available.
7. **Entity identity** (1): avoid registry collisions between schedule and
   device IDs containing underscores.
8. **Maximum snapshots** (2): expose all 4,320 ordinary and 4,356 fall-DST
   device-slot entries without truncation.
9. **Pre-replacement write failure** (1): keep the previous file, make sensors
   unavailable, avoid repeated error messages and recover.
10. **All schedules unavailable** (1): recover by periodic retry even without
    an active slot-boundary timer.
11. **DST sensor callbacks** (6): update current modes over both Berlin DST
    transitions at 15-, 30- and 60-minute resolutions.
12. **Shutdown** (1): unsubscribe timers/listeners and ignore late callbacks.
13. **Debug logging** (1): verify opt-in transition diagnostics without
    logging plan contents.
14. **Recorder database** (1): keep the live snapshot while excluding its
    plan attributes from history and recording the current-mode sensor.
15. **Real-process restart** (2): restore an integration-written rollover
    and stable registry normally and after a post-replacement write failure.
16. **Maximum mode ID** (1): publish a selected 255-character mode.
17. **Uncertain write recovery** (1): reload a replaced file, remain
    unavailable on repeated sync failure, then publish the recovered revision.
18. **Unreadable recovery** (1): remain unavailable without overwriting
    storage when a failed write is followed by a read error.
19. **Pending-reset recovery** (1): preserve the reset after a post-replacement
    failure even if the original time zone is restored.
20. **Legacy invalid mode storage** (2): preserve plans containing a reserved
    or overlong mode ID instead of silently resetting them.
21. **Recorder transition** (1): record an actual selected-mode change.

### 4. Safe updates and external planner interface

1. Register the real update action and define its YAML metadata. Accept
   device-grouped manual patches and complete algorithm plans. Validate the
   complete request, including every device/slot in algorithm submissions.
2. Serialize updates and check the expected revision. Preserve manual choices
   and completed slots during algorithmic updates; report skipped changes and
   apply remaining valid changes atomically. Use a single commit-time instant
   when deciding which slots are past.
3. Persist successful updates, publish the coherent snapshot and sensor
   updates, then emit the plan-change event and acknowledge the request.
   Specify retry/idempotency and error reporting. A failed validation or write
   must not look successful; a write error may still have replaced the file,
   so reconcile its uncertain outcome without assuming rollback.
4. Exercise the API from an automation and card-compatible client, using the
   Stage 0 findings to verify successful responses and visible errors for
   blocking and non-blocking invocation paths. The integration does not
   trigger or implement the external planner.

**Exit:** conflicting writes cannot overwrite one another; observers see the
committed snapshot before the event; protected entries and failures are
reported as specified.

#### Step 4 results

The isolated scaffold now supports revision-checked manual patches and
complete external algorithm plans through `operations_schedule.update_slots`.
Changes are validated in full, serialized with rollover, persisted and
published before an `operations_schedule_plan_changed` event. Completed and
manual selections are protected from algorithmic changes; the response
reports applied and skipped device-slots. No-op requests leave the revision
unchanged. The integration does not run or trigger a planner.

Stale revisions and malformed requests fail explicitly. A storage error or
cancelled write has an uncertain outcome: the sensor becomes unavailable
until storage is reloaded and successfully synchronized. Clients must reread
the recovered snapshot before deciding whether to retry; no idempotency key
is provided. A single decision instant is captured after validation,
immediately before persistence, for classifying completed slots. See the
[development README](./README.md) for request,
response, event and blocking-call details.

After the Step 4 review, publication was hardened for slow writes and failed
sensor callbacks. The coordinator refreshes the time model after storage I/O
and persists any required rollover before publishing. Notification failures
leave the saved plan in place, attempt to mark sensors unavailable and
withhold the event until publication succeeds on retry. A successful response
after a midnight rollover reports the final revision; its event range covers
both old and new horizons. Home Assistant entity state updates are separate,
so transient partial state changes remain possible if a callback fails. If a
configuration or time-zone change resets the just-saved plan, the action
reports the reset instead of claiming the lost selection remains applied.

#### Step 4 test objectives

The 49 cases include each parameterized case:

1. **Manual update and publication** (1): persist a patch, update both
   sensors before the compact event, handle no-op and clear.
2. **Algorithm protection** (1): preserve and report past/manual slots,
   apply current changes and clear algorithmic choices.
3. **Manual origin** (1): convert an equal algorithmic choice to manual.
4. **Invalid input and conflict** (17): reject unknown schedules, devices and
   modes; invalid source/revision, empty inputs, duplicate groups/instants,
   extra fields, invalid or misaligned/outside timestamps and incomplete
   algorithm plans without changing storage.
5. **Missing algorithm device** (1): reject a complete device column when
   another configured device is omitted.
6. **DST action matching** (1): reject ambiguous local time and address both
   repeated instants using offsets.
7. **Concurrent revisions** (1): allow only one competing write.
8. **Commit-time boundary** (1): protect a slot ending during validation.
9. **Midnight conflict** (1): rebase and reject a stale previous-day request.
10. **Rollover event** (1): publish the new snapshot before its event.
11. **Write failures** (2): recover safely from failures before and after
    atomic replacement without claiming rollback.
12. **Cancelled write** (1): wait for the in-flight write and recover safely,
    including repeated cancellation.
13. **WebSocket action** (1): return success and revision conflict.
14. **Non-blocking failure** (1): log a queued conflict.
15. **Action metadata and logging** (1): expose fields and log a commit
    without its full payload.
16. **Automation** (1): consume a response and stop on conflict.
17. **Maximum complete plans** (2): apply 4,320 ordinary and 4,356 fall-DST
    device-slots; transport the ordinary request through WebSocket.
18. **Full-process action restart** (1): restore a real action-written plan
    and stable registry in a separate Home Assistant process.
19. **Shutdown race** (1): do not perform an update after shutdown interrupts
    its preliminary rollover.
20. **Snapshot removal** (1): report and recover an uncertain write if the
    snapshot disappears during persistence.
21. **Boundary during action write** (2): publish the correct current mode
    and final revision across a slot boundary or midnight.
22. **Boundary during rollover write** (1): refresh the current slot before
    announcing the persisted rollover.
23. **Multiple-schedule timing** (1): sample the clock for a later schedule
    after an earlier schedule's delayed write.
24. **Post-write rollover failure** (1): remain unavailable and recover
    without announcing an uncommitted rollover.
25. **Entity notification failure** (2): suppress events and keep sensors
    unavailable until failed snapshot or mode callbacks recover.
26. **Subscriber failure** (1): report a saved plan, suppress its event and
    retry publication after the failing listener is removed.
27. **DST boundary during write** (1): publish the correct repeated local
    hour using its absolute instant.
28. **Independent notification recovery** (1): keep another schedule working
    and withhold the failed schedule's event until recovery.
29. **Time-zone reset during write** (1): report a reset instead of claiming
    the overwritten action remains applied.

### 5. Card and external display data

1. Build the card against the snapshot/update contract: configurable device
   and read-only columns, 1–5 planned days, shorter view ranges, both day
   layouts, current-slot indicator and mode cycling.
   A click cycles unset and all configured modes in configured order. (An
   earlier two-state shortcut and direct-selection dropdown were removed.)
2. Render compact external series with exact slot matching. Partial series
   leave text empty without erasing the selection; surface invalid or
   misaligned data. Render external text safely.
3. Add per-device/mode YAML styles for font color, background color and font
   size, with theme defaults, configuration validation and accessible
   indicators that do not depend on color.
4. Handle pending edits, rejected/stale revisions, multiple open dashboards,
   rapid clicks, keyboard access and narrow screens.

**Exit:** card tests pass against the real backend contract; the card does not
own schedule storage or perform device-specific calculations.

#### Step 5 results

The isolated scaffold includes a custom Lovelace card with configurable
columns, both day layouts, mode cycling and direct selection, accessible
status and current-slot indicators, per-mode styles, exact timestamp matching
and visible provider errors. It queues rapid edits, uses revision-checked
WebSocket actions, waits for snapshot confirmation and refreshes on errors.
The snapshot now also exposes schedule time zone/name and device mode
metadata, without removing its existing fields. The card does not store a
plan or calculate prices, SOC, charging or other device-specific data.
Configuration and limitations are documented in the
[development README](./README.md).

The Step 5 follow-up preserves scroll/focus, reports bounded request timeouts
without treating uncertain writes as rollbacks, and updates selection cells
incrementally. It also exercises two actual Lovelace views against the
isolated Home Assistant test fixture, including an offline edit, reconnection
and reload. The full isolated suite passed **166 tests** with 15 upstream
warnings; the final focused browser/frontend checks also passed. At that
point shared templates remained for Step 6 and the end-to-end prototype
comparison for Step 7; the card is not yet a production-ready release.

An isolated Orca 50.3/Chrome test with synthetic data confirmed announcements
for table headers, control labels, a pending edit and a simulated conflict.
In two runs, Orca did not announce the subsequent pending-to-saved transition
even though the accessible status changed. The Step 8 follow-up investigated
and addressed that specific issue; see its results below. Speech was inspected
in Orca's logs and routed to a silent device, not assessed by a human listener.

#### Step 5 test objectives

The Step 5 baseline had five pytest cases: one snapshot-metadata check, one
browser case with 22 focused subchecks, one real-backend bridge case, one
performance and accessibility case, and one actual Home Assistant frontend
case. Step 6 adds a browser subcheck for template errors:

1. **Snapshot metadata:** expose the time zone, names and mode definitions
   together with the existing coherent plan.
2. **Layouts and range:** render ordered columns and a shorter horizon in
   side-by-side tables or one consecutive table.
3. **Repeated hour:** label both fall-DST instants and reject ambiguous local
   display timestamps.
4. **Full DST days:** render 23 spring and 25 fall hourly slots and report
   nonexistent or ambiguous local timestamps.
5. **Exact data and safe text:** reject malformed and misaligned
   entries, retain exact matches and render external text without HTML.
6. **Timestamp formats:** accept Unix seconds, offset ISO, ISO week dates and
   unambiguous local timestamps.
7. **Partial data:** preserve an algorithmic selection when its display value
   is missing and expose the absence to screen readers.
8. **Mode selection:** cycle from unset through all configured modes,
   including any user-defined off mode, and back.
9. **Rapid edits:** queue repeated clicks and use the confirmed revision for
   each action.
10. **Conflict recovery:** report stale revisions, discard pending edits and
    reread the snapshot.
11. **Refresh failure:** block edits when rereading fails and allow a
    deliberate refresh retry.
12. **Data refresh:** update external display text without mutating the plan.
13. **Maximum horizon:** render 4,320 device cells across five quarter-hour
    days without stretching an hourly data point.
14. **Mode styles:** apply validated styles, preserve accessible labels and
    reject unsafe CSS or unknown IDs.
15. **Invalid input:** report unavailable snapshots and reject invalid card
    configuration.
16. **Real backend:** use keyboard interaction at a narrow viewport to submit
    an edit and reject a stale second card through the real Home Assistant
    WebSocket action.
17. **Scroll and focus:** preserve horizontal position and keyboard focus,
    including scroll recovery after temporary unavailability.
18. **Uncertain action timeout:** discard unsent edits, remain blocked while
    the request is unsettled and recover after its late response.
19. **Recovery race:** issue a fresh snapshot read when an action settles
    during a previous refresh.
20. **Late rejection:** report the outcome as uncertain and do not retry.
21. **Late success:** wait for the returned revision before unblocking.
22. **Stalled refresh:** offer a retry and ignore a late refresh response.
23. **Acknowledged write:** do not accept a snapshot older than the returned
    revision after a snapshot-notification timeout.
24. **Incremental updates:** update changed cells in place and rebuild after
    horizon or metadata changes; report malformed snapshots.
25. **Performance and accessibility:** measure a 4,320-cell card at a
    390-pixel viewport and check keyboard interaction and scrolling, focus,
    live status and accessible control names. Synchronous click and single-slot snapshot
    update each have a 250 ms test budget.
26. **Actual Lovelace frontend:** synchronize two browser contexts, edit
    while one is offline, reconnect it and reload the other.
27. **No mode selector:** render no dropdown; one button per cell reaches
    every configured mode.

On the local test machine, a representative maximum-size synchronous click
changed from approximately 564 ms before incremental updates to under 1 ms
afterward; a single-slot snapshot update also took under 1 ms in that run.
These measurements exclude network and frame presentation and are not
guarantees on other hardware. Automated checks and the isolated Orca run do
not replace usability testing with assistive-technology users.

### 6. Shared Jinja display templates

1. Implement schedule-shared whole-column templates using supported Home
   Assistant template facilities. Define and document the series output
   format and snapshot attribute schema.
2. Track relevant entity/plan dependencies and refresh safely. A template
   reads the plan and revision from one snapshot and produces display data
   only; display refreshes must not create plan-change feedback loops.
3. Verify that exactly the same user template text works in the Home Assistant
   Template editor and in the integration. Report template errors and
   unavailable dependencies visibly.

**Exit:** templates respond to relevant sensor and schedule changes, support
partial series and do not reset or modify the plan.

#### Step 6 results

At this stage, the isolated integration evaluated schedule-shared,
whole-column templates using Home Assistant's template engine and exposed
separate display sensors. It tracked individually referenced entities and
time dependencies, validated bounded compact series, reported and recovered
from errors, and excluded
computed attributes from Recorder. Broad state/domain scans and dependencies
on display sensors were rejected to limit feedback and unbounded tracking.
Template changes did not enter persisted plan configuration. This
implementation has since been removed; the [development README](./README.md)
documents the current card-local design.

Isolated tests cover Template-editor WebSocket parity, sensor and plan
updates and rollover, unchanged results with changing dependencies, dynamic
dependencies, errors and recovery, DST, limits, lifecycle, card warnings,
Recorder and a full process restart after editing the template. The display
work does not implement Step 7's price blending, SOC calculations or
prototype parity. A follow-up fixed the normalized-series size limit and
added lifecycle, real-frontend and load checks. A subsequent prototype change
replaced per-slot timestamps with a shared start and resolution in snapshots
and display series; persisted plans and timestamp-based edits remain unchanged.
The complete isolated suite passed **208 tests** with 16 upstream warnings.

#### Step 6 test objectives

The display tests at the time included parameterized cases; they were removed
with the display-sensor implementation. Step 6 also added a restart
scenario, extended the real-backend card case and added a browser subcheck.

1. **Template editor parity:** render the same template through the editor
   WebSocket and the display sensor; update it for price and plan changes
   without creating extra plan-change events.
2. **Unavailable input:** report an error and recover when a dependency
   changes availability, even if the template result is unchanged.
3. **Unavailable snapshot:** hide derived values while the plan snapshot is
   unavailable and restore them when it recovers.
4. **Schedule isolation:** update one schedule's display without changing
   another schedule or either plan.
5. **Documented example:** run the README's YAML template and update its
   partial series after a plan edit.
6. **Dynamic dependencies:** replace conditional input subscriptions even
   when switching branches does not change the rendered output.
7. **Malformed output and removal:** recover after invalid output becomes
   valid and stop tracking when the display entity is removed.
8. **Log privacy:** report template failures without logging the template
   text or its input values.
9. **Time and time-zone changes:** refresh a time-dependent template and
   reinterpret local timestamps when the Home Assistant time zone changes.
10. **Plan rollover:** recompute a plan-dependent series and revision when
    the schedule horizon advances.
11. **Invalid templates:** expose errors for undefined functions, invalid
    syntax, broad domain scans and display-sensor dependencies without making
    the plan unavailable.
12. **Stored-plan isolation:** preserve selections and revision when adding
    display configuration, and omit it from stored plan configuration.
13. **Recorder exclusion:** exclude computed display attributes from
    Recorder serialization while retaining live values.
14. **Configuration bounds:** reject duplicate IDs, excess templates, empty
    or invalid UTF-8 templates and oversized text; accept the tested limits.
15. **Invalid series:** reject malformed JSON, legacy structures, oversized
    results, invalid starts or resolutions, boolean or non-finite values,
    unsafe integers, extra fields, oversized text and excess entries.
16. **Valid bounds and DST:** accept bounded and partial series, including
    both distinct instances of a repeated fall-DST hour.
17. **Full-process restart:** edit a template between isolated restarts and
    confirm the new output, preserved selections and revision, and stable
    entity registry.
18. **Card error and recovery:** show a template error without treating its
    data as valid, then show the recovered value.
19. **Backend-to-card update:** submit a real WebSocket plan edit and show
    the resulting template sensor update in the card.
20. **Initially missing dependency:** report an error despite a template
    fallback and recover automatically when the entity appears.
21. **Minute-timer cleanup:** verify that entity removal and Home Assistant
    shutdown each unsubscribe the timer and stop subsequent time updates.
22. **Normalized size bound:** accept a 131,072-byte published series,
    reject a larger series created by timestamp normalization, and recover
    when the data returns within the limit.
23. **Representative template load:** update nine display sensors, each
    rendering 480 quarter-hour slots across five days, for three input
    changes; check every result and that the plan revision remains unchanged.
24. **Real frontend template propagation:** observe input changes, errors,
    recovery and plan edits in two actual Lovelace views, followed by
    reconnection and reload, without injecting display states into the cards.
25. **Compact contract:** reject obsolete per-slot display and snapshot
    structures and unequal device horizons; reconstruct both repeated DST
    hours and retain exact matching without stretching hourly values.

The compact-format follow-up also measures snapshot and display payload sizes
against equivalent per-slot-timestamped data, checks both DST instances and
retains the maximum-horizon card performance regression. The representative
load measurement includes all nine series updates but excludes browser
presentation; it is not a latency guarantee for other hardware or templates.
In one synthetic run, compact JSON for a nine-device, five-day quarter-hour
snapshot was 135,432 bytes versus 269,321 with repeated timestamps; a
480-value display series was 3,377 bytes versus 19,151. The nine 480-slot
template sensors settled in approximately 15–16 ms per input update in that
run. Payload and timing results depend on values, templates and hardware.

### 7. First end-to-end integration acceptance test: prototype parity

Run the architecture's prototype comparison before declaring the integration
usable or moving on to final generic acceptance. With a fixed clock, matching
time zone, selections and synthetic data/history, run the existing prototype
and new integration/card side by side in the isolated instance.

Provide a **runnable external comparison provider/templates**, not just
precomputed cell-text mocks. They reproduce the prototype's day-ahead price
precedence, forecast markers and SOC/history/energy projections outside the
generic scheduler. Set up synthetic Recorder history or an equivalent
isolated history source for the past-SOC comparison.

Compare all relevant rows and both devices: day/hour labels and current
highlight; click cycling; prices and missing values; SOC, kWh and
charging gains including full-hour/100% efficiency and 100% cap; reload,
restart and rollover persistence; and equivalent current charging intent.
Include a case with a `sensor` power entity and one with a `number` power
entity. Use equivalent independently seeded plans; importing the helper is
not necessary. Test normal and DST days. Document intentional differences
such as multi-state rather than binary sensors, stronger error handling and
non-identical internal storage.

**Exit:** the documented prototype behavior and calculated results agree for
equivalent valid inputs. Investigate discrepancies rather than changing the
generic architecture to embed battery- or price-specific rules.

#### Step 7 results and test objectives

The [isolated parity test](./tests/test_prototype_parity.py)
uses the real frontend, original prototype and local Flex Cells bundle alongside
the new card. Its external, test-only provider calculates compact series from
synthetic states and an independently seeded history equivalent to isolated
Recorder history. It is not a production energy algorithm. The copied
[helper/automation fixture](./tests/fixtures/prototype_parity.yaml)
models the live valid-plan behavior; its error notification text differs.
The prototype source hash is checked against the captured baseline.

The five pytest cases comprise four parameterized frontend scenarios and one
separate restart test. Their numbered objectives are:

1. **Baseline and source:** verify the prototype source hash and captured
   expected rows for ordinary and DST days.
2. **Day and slot rendering:** compare every date, hour, current highlight,
   selected state and absolute slot instant, including the missing spring hour
   and both distinct fall-DST hours and offsets.
3. **Prices:** compare day-ahead precedence, forecast formatting and markers,
   and missing-price cells.
4. **SOC projections:** compare synthetic Recorder history and live SOC,
   stored kWh and full-hour charging gains for both devices, using a
   `number` home-power entity and a `sensor` car-power entity.
5. **Optional car settings:** compare the frontend with car capacity and
   power omitted.
6. **Charging cap:** verify both displayed gains are capped at 100% and the
   next home-battery slot shows 100%.
7. **Real card clicks and intent:** toggle both devices in both cards and
   compare the prototype's binary intent with the new current-mode sensors.
8. **Browser reload:** verify both cards retain the changed selections after
   reloading the frontend.
9. **Midnight rollover:** carry selections in both plans into the next local
   day and verify their saved starts and current charging intent.
10. **Full-process restart:** persist equivalent helper and scheduler
    selections across two separately bootstrapped Home Assistant processes.
11. **Invalid provider input:** log the failure, make all series unavailable
    instead of retaining stale results, and recover after correction.
12. **Parity dependency location:** accept a separately supplied Flex Cells
    bundle and explain how to provide it when missing after relocation.

The scheduler's multi-state sensors and private storage intentionally differ
from the prototype's binary sensors and helper. Its error handling is more
explicit. The existing prototype, live automations and devices remain
unchanged; no cutover or real-device control is implied. The Orca
pending-to-saved announcement issue remained open at the end of Step 7.

The full isolated suite passed **213 tests** with 20 upstream warnings,
including five Step 7 scenarios. Reproduction instructions and limitations
are in the [development README](./README.md).

### 8. Generic acceptance, documentation and optional cutover

Run the broader matrix below, document YAML, actions, snapshot shape, template
format, Recorder exclusion, debug logging, limitations and installation.
Recheck the logging strategy across the integration and card, including useful
diagnostic context, log levels, privacy and repeated failures. Verify operation
with all dashboards closed. Only after explicit user approval, decide whether
to retire the old helper, automation and card; never remove them as part of
the initial development or parity test.

#### Step 8 progress and test objectives

The existing time-model, configuration, action, storage, Recorder, template,
browser and real-frontend tests cover the matrix below. Step 8 adds these
focused checks:

1. **Installation and restart:** copy the integration and card into a
   temporary configuration, start a separate Home Assistant process, edit a
   plan and verify the edit after a full restart.
2. **No open dashboard:** allow an actual slot-boundary timer to fire in a
   separate process without a frontend and verify the current-mode change.
3. **Removal and reinstall:** remove the test YAML and copied files; verify
   that the action is absent, old registry entities are unavailable and the
   plan file remains. Reinstall and check the same plan and entity IDs.
4. **Plan rollback:** save another change, restore the prior plan while the
   isolated instance is stopped, and verify it after restart with unchanged
   configuration.
5. **Recorder exclusion:** exclude the whole snapshot sensor from an isolated
   Recorder database while keeping its live attributes, durable plan and
   current-mode recording available.
6. **Repeated failures and recovery:** retry an injected storage failure,
   verify one contextual error rather than repeated logging, and confirm a
   single recovery message. Existing checks cover debug opt-in and avoiding
   plan payloads and template input in diagnostic logs.
7. **Pending-to-saved accessibility:** check that a focused edit updates a
   polite atomic live region from pending to the saved origin without losing
   focus, and verify speech in an isolated Orca/Chrome run.
8. **Python static checks:** run Ruff and mypy against the integration and
   resolve reported issues without changing validation or recovery behavior.
9. **Hassfest:** validate the custom integration with the matching Home
   Assistant release's Hassfest runner.

The installation, removal, backup and logging guidance is documented in the
[development README](./README.md). The accessible
configuration's Home Assistant version marker says 2026.12.3, the same
release used by the isolated suite; this does not verify the currently
running instance or establish compatibility with other versions. The full
isolated suite passed **215 tests** with 20 upstream warnings. A later pass
installed Ruff 0.17.8 and mypy 2.5.0 in the isolated environment and passed
both checks on the integration. Their commands and scope are documented in
the development README. Hassfest from the matching Home Assistant 2026.12.3
source validated the custom integration with no errors. The local run used
the same custom-integration plugin selection as the official action; Docker
and the action image itself were not used.

The retried isolated Orca test reproduced the missing saved announcement.
Orca classified the former status-bar role as a UI update and ignored the
similar focused-button name change. With an explicitly polite, atomic live
region without that role, a subsequent run spoke both pending and saved;
pending was spoken twice. The browser regression checks the live-region
attributes, text transitions and focus, not speech. Other screen readers and
human usability remain unverified.

**Open:** A real price/SOC provider has not been implemented or validated: the
Step 7 provider uses only synthetic data. The scaffold still must not be
installed in the existing running configuration, and no cutover or device
control has been performed.

#### HACS packaging

The integration is packaged under the HACS custom-integration directory, with
repository metadata and a local brand icon. A packaging check verifies the
layout, manifest URLs and icon; the existing isolated install and restart
tests exercise the relocated integration. The isolated suite passed 218 tests,
the temporary configuration check passed, and Ruff, mypy and Hassfest passed.
The current repository is private and unpushed, so HACS installation has not
been verified. HACS documents
public GitHub repositories as a requirement. The separate development card
still requires manual installation and resource registration.

## Potential test cases

Use focused unit tests for pure time/validation logic, Home Assistant fixture
tests for lifecycle/actions/storage/templates, and browser tests for actual
card behavior. The following is a minimum planning checklist, not a mandate to
test framework internals or duplicate identical cases at every layer.

Each test should state its objective. The existing pytest summary reports the
objectives and outcomes of executed tests, including failures; preserve this
behavior as the suite grows.

### Setup and configuration

- YAML load, restart, clean shutdown, multiple independent schedules and
  deterministic entity unique IDs; invalid configuration reports errors.
- Allowed and invalid resolutions/horizons; nine devices and nine modes work,
  ten are rejected; duplicate/reserved IDs and the removed `disabled_mode` field fail.
- Formatting-only edits preserve plans; effective plan configuration/time-zone
  changes reset and report; card style and display-template edits preserve.
- The temporary dummy action never claims to save a plan and is unavailable
  or isolated in the real implementation.
- Distinguish the existing mocked-storage restart test from a full isolated
  process restart with real storage after persistence is implemented.

### Logging and diagnostics

- Operational errors provide useful context at normal log levels; repeated
  retries do not flood logs, and recovery is reported appropriately.
- Representative debug messages appear when enabled and not at normal log
  levels; logs do not expose full plans, raw payloads or secrets. Verify that
  callers and card users receive relevant errors independently of debug logging.

### Time and rollover

- For 60/30/15-minute resolutions, normal days have 24/48/96 slots; one-hour
  spring transitions have 23/46/92 and fall transitions 25/50/100.
- Repeated local labels have distinct offsets; nonexistent times are not
  invented; test unusual transitions rather than assuming one-hour changes.
- ISO offset, Unix-second and simple local timestamps match the same instant;
  ambiguous, nonexistent, malformed and misaligned inputs report errors.
- Midnight, DST boundaries, startup after missed rollover, clock/time-zone
  change, and slot-boundary current-mode updates with no browser connected.

### Plans, actions and failures

- Manual selection, an optional off mode, unset mode, clearing an
  algorithmic selection, and independent devices/schedules.
- Device-grouped patches and full algorithm plans; duplicate/missing entries,
  invalid modes, stale revisions and out-of-range slots are rejected as
  specified. Manual and completed slots are preserved and skipped changes
  reported, including a slot ending between read and commit.
- Concurrent dashboards/algorithms, rapid clicks, rollover during an update,
  retry behavior, storage write failure, unreadable storage and restart.
  No stale or failed request causes partial state or false success.
- Verify action results and errors through the actual dashboard/WebSocket and
  automation call paths, including blocking versus non-blocking behavior.
- Snapshot and revision are coherent; snapshot is updated before the plan
  event; event does not contain the full plan. Verify in an isolated Recorder
  database that snapshot plan attributes are excluded automatically, the
  live snapshot and durable integration storage remain intact, and
  current-mode sensor history is recorded. Also test optional exclusion of
  the entire snapshot sensor.
- Exercise the supported maximum: five normal 15-minute days and nine devices
  produce 4,320 slot entries; a single one-hour fall transition produces 4,356.
  Verify full snapshot and update payloads, with no silent truncation.

### Templates, data and card

- All three start timestamp formats, exact matches and partial/empty series;
  malformed and misaligned entries; no implicit stretching of an
  hourly value into quarter hours.
- Template editor parity, sensor/snapshot dependencies, refresh on plan
  changes, unavailable inputs and invalid templates, without feedback loops.
- Per-mode/device font color, background and font size, omitted style
  defaults, invalid CSS/device/mode configuration and style edits preserving
  the plan. Current-slot and selection indicators remain visible.
- Mode cycling, accessible labels/keyboard
  interaction, screen-reader indication for empty data, mobile layout, stale
  revision/pending states, multiple views and safe rendering of external text.
- Compare prototype price, SOC, energy, history, formatting and persistence
  results using the runnable provider, as specified in stage 7.

## References

- [Operations Schedule architecture](./operations-schedule-architecture.md)
- The charging schedule prototype guide remains in the original Home Assistant configuration.
- [Home Assistant integration file structure](https://contributors.home-assistant.io/core/integrations/file-structure/)
- [Home Assistant integration manifests](https://contributors.home-assistant.io/core/integrations/manifest/)
- [Home Assistant integration actions](https://contributors.home-assistant.io/core/integrations/actions/)
- [Home Assistant testing](https://contributors.home-assistant.io/core/development/testing/)
- [Home Assistant Recorder filters](https://www.home-assistant.io/integrations/recorder/#configure-filter)
