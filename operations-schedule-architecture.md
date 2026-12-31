# Operations Schedule: proposed architecture

Status: architecture proposal with an isolated development scaffold.
Configuration validation, the time model, persistent plans, schedule sensors,
revision-checked plan updates, card-local Jinja display templates and a
development card are implemented there. Physical control is not. It is not ready for use
in a running Home Assistant configuration.
Recommendations and open questions are identified as such; other names and
API shapes are illustrative.
This design does not change the running charging schedule or control any
physical equipment.

## Goals

- Display a timetable aligned to local calendar days, with configurable
  60-, 30- or 15-minute slots and a highlighted current slot.
- Support multiple independent schedules and configurable numbers of days.
- Allow days to appear side by side or in one continuous table, per view.
- Support configurable read-only data columns and interactive device
  columns. Device IDs, labels, modes and mode labels are not tied
  to batteries or cars.
- Configure each device mode's cell text color, background color and font size
  through dashboard YAML.
- Cycle a cell through `not selected` and all its configured modes in their
  configured order, including an optional off mode.
- Let Home Assistant automations and external algorithms read and change the
  same persistent schedule, independently of any open dashboard.
- Expose the current mode through a multi-state sensor for each device.
- Obtain cell text and optional values from external data sources rather than
  embedding price, SOC or battery-specific calculations in the generic card.
- Support card-local Jinja display templates.
- Keep external display-data algorithms separate from algorithms that edit
  schedule modes.

Non-goals for the first implementation: controlling devices, automatic
optimization, defining a universal battery model, and executing arbitrary
host-language code or HTML inside the card. Home Assistant/Jinja display
templates are a separate, controlled mechanism.

## Boundaries

```text
 Planning automation <--> actions / snapshot sensor / change event
                                      |
                    Operations Schedule integration <--> Lovelace card
                 validation / concurrency / persistence     |
                 slots / sensors                            |
                                     |                      |
                           durable HA storage               |
                                                            |
 External entities / automations --> compact series attributes-+
                 (e.g. prices or SOC)  or template inputs
```

The integration is the single authority for schedules and current-mode
entities. The card is an optional presentation and editing client: closing it
must not stop schedules, rollover, API access or entity updates. Two kinds of
external algorithm can read the plan:

1. A **display-data algorithm** publishes a compact column series
   through Home Assistant entity attributes. It does not alter schedule modes.
2. One external **planning algorithm** per schedule writes a complete plan
   through the integration's algorithmic interface, respecting manual
   selections.

The same external application could perform both roles, but its writes must
use the appropriate interface. For example, blending EPEX prices with a
forecast and calculating battery SOC are external display-data responsibilities,
not scheduler logic. Home Assistant automations and templates are the preferred
initial environment for these algorithms. Cards can render user-provided
display templates as described below.

## Schedule configuration

One schedule has a stable ID, display label, Home Assistant time zone,
resolution, visible/planned horizon and a set of device columns. Each
device has a stable, machine-safe ID and a display label. Each of its modes
has a stable ID and display label. Card configuration can provide
presentation metadata such as color and icon. An unplanned slot is `not
selected`; a user can optionally configure an off mode. A manually selected
off mode is a user choice, not an empty slot.

An ID is a machine-readable key saved with the selection, such as `charging`;
a label is the text displayed to people, such as `Charging`. Using IDs rather
than positions in the mode list keeps the meaning of a saved mode independent
of its label or position. For example, changing the label of `charging` to
`Load` does not change what that ID represents, and saved selections are kept.

A **device** is an independently scheduled column, such as `car` or
`home_battery`; it need not correspond to a Home Assistant device registry
entry. A **mode** is one possible state of that device, such as `charging`,
`discharging` or `off`. Support up to nine devices per schedule and up to
nine configured modes per device.
`not selected` is not a mode and does not count toward the limit.

The integration supports multiple independent schedules. Each has its own
settings, stored plan and entities; schedule IDs distinguish otherwise
identically named devices. Configuration is YAML-only initially. A
Home Assistant UI configuration flow may be added after the design matures,
without requiring the card to own schedule definitions.

The following is conceptual YAML, not a complete supported configuration.
The [development README](./README.md) shows the
supported isolated scaffold configuration.

```yaml
schedule:
  id: household
  name: Household devices
  resolution_minutes: 30
  days: 3
  devices:
    - id: car
      name: Car
      modes:
        - id: "off"
          name: Disabled
        - id: charging
          name: Charging
    - id: home_battery
      name: Home battery
      modes:
        - id: "off"
          name: Disabled
        - id: charging
          name: Charging
        - id: discharging
          name: Discharging
```

The proposed ownership of settings is:

| Setting | Owner | Notes |
| --- | --- | --- |
| Schedule ID, name and time zone | Integration | All schedules use Home Assistant's configured time zone; no per-schedule override. |
| Resolution and planned number of days | Integration, per schedule | Allowed resolutions: 60, 30 and 15 minutes. The horizon must be 1–5 local days. |
| Device IDs, names, modes and mode labels | Integration, per schedule | Up to nine devices, each with up to nine modes. |
| Current-mode entities | Integration | One multi-state sensor per device; no generated binary sensors. |
| Manual choices, algorithmic choices and revisions | Integration storage | Shared by all cards and algorithms. |
| Displayed days and day layout | Card/view | View range may be shorter than, but not extend beyond, the plan horizon; days can be side by side or in one continuous table. |
| Column order, optional display labels and appearance | Card/view | YAML can set text color, background color and font size per device mode; does not change stable integration IDs. |
| Cell interaction | Card/view | Each click cycles unset and all configured modes in configured order. |
| Compact entity-attribute sources | Card/view | Sources provide text or values for exact schedule-slot instants. |
| Jinja display templates | Card/view | Each template produces per-slot text or a compact column series. |

This ownership split is a proposal, not a completed configuration schema.
Validate duplicate/reserved IDs and invalid resolution/mode configuration
explicitly.

## Time, horizon and rollover

- Identify each slot by an unambiguous UTC instant plus the schedule ID; use
  half-open intervals `[start, end)`. Labels and day grouping use Home
  Assistant's configured local time zone; it applies to all schedules.
- Generate slots from local day boundaries, with durations of 15, 30 or 60
  real minutes. A typical one-hour DST shift produces respectively 92/100,
  46/50 or 23/25 slots on short/long days. Repeated local labels include an
  offset; nonexistent local times are not invented. Validate unusual time-zone
  transitions explicitly rather than assuming every change is one hour.
- If any local day in a schedule's horizon cannot be represented as whole
  slots, mark that schedule's internal time model unavailable, log the
  error and retry reconciliation; do not generate partial slots or block
  other schedules. For example, a 23.5-hour day cannot be divided into
  60-minute slots. Skipped local dates are likewise rejected. The affected
  schedule's sensors become unavailable, and the scaffold logs and retries.
- Accept Unix seconds, ISO 8601 timestamps with an explicit offset, and the
  local format `YYYY-MM-DD HH:MM` for slot timestamps in external display
  data and update requests. Interpret the local format in Home Assistant's
  configured time zone, never the browser's. Convert to an absolute instant
  before matching, validating or storing. Reject nonexistent local times and
  ambiguous repeated local times instead of guessing; use an explicit-offset
  ISO timestamp or Unix seconds to address either occurrence. Other
  offset-free timestamp formats are not accepted. For example, in
  `Europe/Berlin`, `2026-10-25 02:30` occurs twice: use
  `2026-10-25T02:30:00+02:00` or `2026-10-25T02:30:00+01:00` to select
  the intended occurrence. Reject invalid offset minutes, ISO fractions with
  nonzero digits beyond microseconds, and Unix floats that do not round-trip
  through timestamp conversion rather than accidentally matching them to a slot.
- At each local midnight, rebase the configurable horizon, preserve selections
  at overlapping absolute instants and initialize new slots as not selected.
  Retain past scheduled modes only for the current local day: at midnight,
  remove the preceding day's entries; earlier slots from today remain in the snapshot.
  Reconcile missed rollover and current mode at startup and after time/zone
  changes. This retention applies to the stored per-slot plan only; generated
  sensor state history follows the normal Home Assistant Recorder settings.
- The view range can be shorter than the plan horizon but cannot extend
  beyond it. Validate an oversized dashboard range explicitly. Dashboard view
  settings do not alter the stored plan.
- Store absolute timestamps, not indices that implicitly mean “today”.
  A change of resolution or time zone resets that schedule to empty; other
  configuration changes keep the selections that still apply. Keep card
  display templates separate from plan-defining settings: editing a template
  refreshes display data but does not reset selections. Dashboard-only visual
  changes, including view range and colors, also do not reset the plan. Compare
  normalized plan-defining values so a restart or formatting-only YAML edit
  does not erase the plan. Keep each selection whose device ID, mode ID and
  slot still exist after a change, including label changes, reordering and
  a different horizon length. Drop selections of removed devices, modes or
  days; they are not restored if those return. Reset the whole plan when the
  resolution or time zone changes, because slots then have a different
  meaning. Report dropped selections and resets rather than clearing data
  silently.
- Current-mode sensors update at every slot boundary and after relevant
  changes, including startup; do not rely on an open browser or an automation
  firing several seconds later. State is unavailable rather than a misleading
  `off` if the integration cannot determine the current mode.

## Proposed schedule plan and concurrency

Use Home Assistant's integration storage facilities, not a 255-character
entity state. The isolated scaffold uses Home Assistant's atomic JSON helper
under its own `.storage` files with strict read validation. This avoids
silently starting empty after a corrupt file or treating a logged write error
as a successful commit. The following shows the implemented logical snapshot
shape. It groups entries by device and shows only two slots per device; the
actual snapshot includes every slot in the configured horizon for every
configured device:

```yaml
schedule_id: household
start: "2026-12-29T14:00:00Z"
resolution_minutes: 30
revision: 42
devices:
  - id: car
    slots:
      - {mode: charging, source: manual}
      - {mode: charging, source: manual}
  - id: home_battery
    slots:
      - {mode: null, source: unset}
      - {mode: discharging, source: algorithm}
```

The shared `start` is the first slot's absolute UTC start; subsequent slots
are reached by adding the resolution in real elapsed time. For example,
`14:00Z` is `15:00` local time in Central European Time in December. Each slot
entry records a mode ID and its origin: `manual`, `algorithm`, or `unset` with a
null mode. The human-readable strings in `mode`, such as `charging`, are
stable configured IDs, not mutable display labels. This is a proposed public
snapshot shape, not a mandated physical
storage format; unselected slots may be represented sparsely in storage.
A cell needs both its mode and
whether it was chosen manually, by an algorithm, or is unset: an algorithm
must be able to distinguish user choices from entries it may change.
A revision identifies a committed state within its generation. YAML remains
the source of schedule definitions; a single imported config entry owns the
coordinator, sensors and update action. Entry reload rereads YAML and unload
waits for in-flight work. An administrator-only options flow selects one
schedule and explicitly confirms a destructive reset. Reset atomically
replaces that schedule's plan without keeping a copy.
The backend validates and serializes mutations, persists them durably, then
publishes a coherent snapshot and entity/subscription updates before emitting
the plan-change event and acknowledging success. Reject validation failures
before applying changes. A write failure must be reported without publishing
success, but cannot always be treated as rollback: atomic replacement may
have succeeded before directory synchronization failed. The current
coordinator marks sensors unavailable, discards its in-memory plan, reloads
the file and successfully rewrites it before publishing again. A restart
loads and validates the file that exists; after a crash or power loss, the
previous state (including no file on initial creation) or the replacement
file may survive. Do not silently replace malformed or unreadable storage
with an empty schedule. The full bounded plan is exposed in a snapshot
sensor's attributes, not in an entity state.

Before publishing a saved plan, recheck the clock and time zone; if its
horizon changed during storage I/O, persist the rebased plan first. A
successful action returns the final published revision, which may have
advanced again at midnight, and its event range covers both horizons.
If a configuration or time-zone change resets the just-saved plan, report
the reset to the caller instead of reporting the lost change as applied.

If a sensor callback fails, report the error, attempt to mark schedule sensors
unavailable, and suppress the plan-change event until all notifications
succeed on retry. An action whose write succeeded reports that the plan was
saved but publication failed, rather than claiming rollback. A failed
entity-state callback falls back to Home Assistant's state machine to mark
that entity unavailable; if the state machine itself fails, displayed
availability cannot be guaranteed. Home Assistant publishes individual
entity states separately, so a notification failure may expose transient
partial state changes even though the plan-change event is withheld.

Clients send an expected revision and, when present in the snapshot, an
expected generation when changing a plan. A confirmed reset assigns a new
persisted generation, including when invalid storage prevents trusting the
old revision. Requests lacking a generation are rejected after reset.
If either value is stale,
reject with the current revision so the client can refresh and let the user
or algorithm retry deliberately. This prevents a stale dashboard, concurrent
algorithm or midnight rollover from overwriting unrelated edits. The update
action handles both manual single-slot patches and whole-plan algorithmic
updates. Validate the entire request before applying changes. During an
algorithmic update, preserve manually fixed cells and all completed slots;
report requested changes skipped for either reason, and apply the remaining
valid changes atomically. Stale revisions and malformed requests are rejected
as a whole. Explicitly define retry/idempotency and enforce payload and range
limits. Step 4 must handle uncertain write outcomes: callers must not assume
a failed update was rolled back or blindly retry without reconciling its
revision and contents. Rollover is another serialized mutation.

For compact storage, one possible encoding is digits for algorithm-selected
modes and letters for manually fixed modes, as in the proposed input-text
analogy. This is an encoding option, not the public contract: clients must
work with explicit mode IDs and selection origin, and the backend must validate
the mapping and enforce manual protection. The structured representation above
avoids imposing a 10-mode limit or coupling saved modes to their display order.
The physical representation remains an implementation choice.

### Manual choices and algorithms

User choices always take precedence and persist for the lifetime of the slot
within the retained plan. Each slot records whether it was selected by a user;
all dashboard users may make manual choices. The design assumes one external
planning algorithm per schedule, not separate algorithms for individual
devices. It reads the complete
snapshot, calculates a replacement plan taking manual selections into account,
and submits it with the snapshot revision. The integration preserves manual
choices even if the submitted plan proposes different modes for them. A manual
selection may replace an algorithmic choice.
The backend enforces this rule atomically with revision checking: if a manual
edit happens after an algorithm reads the plan, the stale write fails and the
algorithm must reread and replan. The card also refreshes on conflicts.
For a complete replacement, an algorithm must represent each intended
unselected slot explicitly so previous algorithmic values can be cleared.
Omitting a slot from a manual patch does not change it.

Earlier slots remain in today's snapshot but the planner cannot alter them.
At the update's decision instant, captured after validation and immediately
before persistence, a slot is past if its end is at or before that instant.
For algorithm requests the scheduler ignores and reports proposed changes to
such slots, preserving both mode and origin. This includes earlier
algorithm-selected and unset cells as well as manual cells. The current slot
is not past and remains subject to manual-selection protection; future slots
follow the same protection. Classify slots using one commit-time instant so a
slot that ended after the planner read the snapshot is still protected.
Manual patches that target any completed slot are rejected in full,
including clears. The card disables completed slots. Its optional
`start_at_current_hour` setting hides rows before the current local hour
without changing the snapshot, series alignment or edit permissions.

An unselected slot has no mode and is available to algorithms. Explicitly
selecting an off mode is a mode choice: when selected manually, it is
protected just like any other manual choice. The interface must distinguish
unselected from an explicitly selected off mode. Cycling to `not selected` clears both
the user-selection flag and any previous algorithmic value; the slot is then
available to algorithms. It remains `not selected` until a later algorithm run
selects it; the scheduler does not automatically replan it.

The planner is triggered entirely externally, for example by a dashboard
button or a separate automation. The integration does not trigger or request
planning after manual edits, rollover or any other event. It still publishes
plan-change events for interested consumers; external automations decide
whether to act on them.

The backend must not apply algorithm updates to user-selected slots. The single
update action identifies each request as manual or algorithmic; card edits use
the manual source and planning automations use the algorithmic source. This
prevents accidental overwrites when callers identify their writes correctly.
All dashboard users may make manual choices. A caller that deliberately
claims to be manual can override a manual choice: the source field is not an
authorization mechanism, and protection against deliberate misuse is not a
requirement. Normal Home Assistant permissions still apply. The single-planner
assumption is a usage contract, not identity enforcement: the integration
does not identify an algorithm or prevent another authorized caller from
submitting an algorithmic update. Revision checks still protect against
concurrent writes.

## Interfaces for algorithms and clients

Suggested Home Assistant integration interfaces (exact names and permissions
to be finalized):

1. A snapshot sensor per schedule exposes the bounded complete plan, revision
   and selection origin in its attributes, making it readable from Home
   Assistant templates and automations without calling an action. A range
   query or action returning a snapshot can be added if needed; a custom
   WebSocket API is not required merely to read the plan.
2. One update action allows the card and automations to change one or many
   cells in a single request. It identifies the schedule, source, expected
   revision and device groups containing slot starts and target modes.
   Manual changes are patches: a one-cell click sends one device group with
   one slot entry, and omitted slots stay unchanged. Algorithm updates submit
   the complete replacement plan, with exactly one group per device and one
   entry for every slot within each group, including retained past slots;
   proposed changes to
   past or manually fixed cells are skipped and reported. Other valid changes
   commit together. Unknown modes/devices, duplicate device groups or slot
   entries, missing entries in a complete replacement, misaligned timestamps,
   out-of-range slots and stale revisions reject the request; no partial
   request is applied, although a failed persistence attempt can leave the
   whole old or new plan on disk. Clearing a
   listed slot uses a null mode. Callers that need the response or immediate
   failure must use a blocking/response-capable path: a queued non-blocking
   Home Assistant call can return before the handler fails, with the failure
   logged rather than returned. The isolated feasibility spike verified
   blocking calls, automations and WebSocket `call_service`.
3. Change notifications describe committed plan changes with schedule ID,
   revision and affected range, without copying the complete plan into the
   event. Update the snapshot sensor before firing the event. External
   display-data algorithms can then read the new snapshot and refresh texts
   after user clicks or algorithmic schedule updates.

Implemented update action (the input below is illustrative).
`snapshot` and `updated_plan` are variables obtained and calculated earlier in
the automation. Like the snapshot, `updated_plan.changes` groups entries by
device. Each group contains slot starts and proposed mode IDs across the
entire horizon:

```yaml
action: operations_schedule.update_slots
data:
  schedule_id: household
  source: algorithm
  expected_revision: "{{ snapshot.revision }}"
  # When snapshot.generation exists, include its value as expected_generation.
  changes: "{{ updated_plan.changes }}"
```

The complete submission contains many slot entries: for example, five
normal 24-hour days at 15-minute resolution with nine devices require
5 × 96 × 9 = 4,320 entries in nine device groups, including past and unselected
cells. DST can change the number of slots. Grouping avoids repeating the
device ID on every entry, although each device's list still contains its own
timestamps. A planner generates this structured data programmatically rather
than a user writing every line.

For the two snapshot slots above, the following is a **fragment** of such a
list, not a valid complete-horizon request on its own:

```yaml
changes:
  - id: car
    slots:
      - {start: "2026-12-29T14:00:00Z", mode: charging}
      - {start: "2026-12-29T14:30:00Z", mode: charging}
  - id: home_battery
    slots:
      - {start: "2026-12-29T14:00:00Z", mode: charging}
      - {start: "2026-12-29T14:30:00Z", mode: null}
```

Assuming these two slots are current or future when the update commits, the
manual car selections are preserved, the first battery slot is set to
charging and the second battery slot is cleared. The planner
must produce entries for all remaining slots and devices as well. If it
proposes changing a manually selected slot, that change is skipped and
reported rather than silently overriding it. Any proposed change to an
already completed slot is likewise skipped and reported.

The card may use the same backend mutation contract through WebSocket or an
action; it must not write storage directly. Algorithms calculate externally,
read the revision and manual choices from one consistent snapshot, and submit
the complete plan; the integration does not run optimization. The response
reports `revision`, the count of changed device-slots as `applied`, and
`skipped` entries with device `id`, UTC `start` and `reason`. Plans with a
generation also return that token. If a slot is
both past and manual, the reason is `past`; protected entries whose requested
mode is unchanged are not reported. A no-op does not increment the revision
or emit an event. The snapshot must be active and available for updates.
A plan-change event includes schedule ID, revision, source and an affected UTC
half-open range; rollover and recovery events cover the whole new horizon.
See the [development README](./README.md) for retry,
failure and non-blocking-call behavior.
A regular template reads sensor attributes; it cannot
itself invoke a service action merely by rendering.

## Entities for automations

Expose one multi-state sensor per device, such as a car or home battery; do
not generate per-mode binary sensors. The sensor reports the stable mode ID,
including any configured off mode, or a distinct `not_selected`
state when no mode has been selected for the current slot. It is unavailable
if the current schedule cannot be determined. Reserve `not_selected`,
`unknown` and `unavailable` so configured mode IDs cannot collide with
integration or Home Assistant states. Limit mode IDs to Home Assistant's
255-character state limit.
Entity unique IDs should include stable schedule and device IDs;
friendly names use configurable labels. Home Assistant manages entity IDs, so
an entity ID such as `sensor.operations_schedule_car` is illustrative, not a
guarantee: collisions, multiple schedules and user renames must be handled.
The entities report intent only, not whether equipment is actually operating.

In addition, expose a snapshot sensor per schedule, for example
`sensor.operations_schedule_household_plan`. Its short state can report
readiness or revision; structured attributes contain the complete bounded plan,
its revision, shared start, resolution, device modes and selection origins as in the
proposed plan above. An automation or
template can read these through normal Home Assistant state/attribute access,
such as `state_attr('sensor.operations_schedule_household_plan', 'devices')`.
The isolated scaffold exposes the snapshot shape above. A future consumer that
writes must read the revision and plan from one coherent snapshot and submit
that revision. The sensor is unavailable if no trustworthy snapshot exists.

Keep device sensors focused on the current mode, and expose
the complete plan once in the shared snapshot sensor. The planner can read
all devices together from that sensor, rather than collecting separate device
sensor attributes that might have been read at different revisions. A template
or consumer that needs one device's schedule can filter the snapshot.
Do not duplicate complete device schedules in current-mode sensor attributes;
this avoids the additional state-change traffic and Recorder history.

Entity states are limited to 255 characters, but the structured plan is an
attribute, not the state. Attributes still consume memory, frontend bandwidth
and potentially Recorder storage: enforce the nine-device/nine-mode limits
and define safe payload-size limits rather
than silently truncating the snapshot. Automatically exclude snapshot plan
attributes from Recorder with the entity class's `_unrecorded_attributes`
and `MATCH_ALL`; the sensor's short state and standard metadata may still be
recorded. Current-mode sensors continue to follow the user's normal Recorder
settings. Attribute exclusion affects history, not the live snapshot,
template access or the integration's durable storage.
In Home Assistant 2026.12.3, Recorder discards all attributes of a state
change when their serialized size exceeds 16,384 bytes. The tested
maximum-size synthetic plans exceeded this limit, even though their live
states and WebSocket transport worked; do not rely on Recorder history to
recover complete snapshots. See the [feasibility results](./operations-schedule-implementation-plan.md#stage-0-results).

Home Assistant Recorder filters are configured separately, and entities are
recorded by default. Document the optional exclusion of an entire snapshot
entity under the existing `recorder.exclude.entities` configuration, taking
account of the user's include/exclude filters and entity renames. Do not
silently rewrite the user's Recorder configuration or assume that the
automatic attribute exclusion also excludes the entity's state. Plan-change
events must not contain the full snapshot. No entity is itself the durable
source of truth; the integration's storage is.

## External cell data and rendering

Treat a display cell independently of the scheduled mode. A provider returns
a regular series of values or text. The external provider is responsible for
matching the schedule resolution and
preparing each value for its slot. Source precedence (day-ahead before
forecast), formatting, historical carry-forward and SOC projection are
external concerns, not hardcoded in the scheduler.

The card accepts an entity attribute containing one compact series:

```yaml
start: "2026-12-30T00:00:00Z"
resolution_minutes: 60
values: [21.3, null, "45% (+5%)"]
```

The start accepts Unix seconds, offset-bearing ISO 8601 or an unambiguous
local `YYYY-MM-DD HH:MM`. `resolution_minutes` is 15, 30 or 60; the array
contains at most 512 strings, finite JavaScript-safe numbers or `null`.
Index `i` means the start plus `i` resolutions in real UTC elapsed time.
The existing price entities may use other structures; converting and blending
them into the single compact display format happens externally.

Match each derived entry instant to a slot start by absolute instant. Display
the matching value. Partial series are valid: a slot with no value has an
empty display cell, not a zero or an invented value, and missing entries alone
do not generate a warning. An empty display value does not erase the planned
mode or its visual selection indicator. Make the absence accessible to screen
readers.
Warn on the card about invalid or misaligned timestamps in the
relevant range while still showing unambiguous exact matches. Entries outside
the relevant range need not match visible slots. There is no
implicit stretching, aggregation or interpolation. For a 15-minute schedule,
an external producer must provide values at each desired quarter hour, even
when the original data is hourly.

A display-data algorithm can also generate mode-aware SOC text externally
when the schedule changes. The card reacts to ordinary Home Assistant entity
updates. This does not require a new custom WebSocket/API for external data,
although Home Assistant's frontend may internally use its normal connection.

### User-provided display templates

Cards support user-supplied Home Assistant/Jinja templates configured on data
or device columns. A template returns per-slot text or a compact series with
exact slot matching. Whole-column output supports cumulative calculations;
missing values leave data cells empty or use the default device label.
A series can name a validated style per cell; styles are defined once per
series to keep attributes small.
Templates are presentation only and do not modify the stored schedule.

The card subscribes to Home Assistant's template WebSocket for each configured
template and supplies a coherent plan snapshot and, where applicable, device
and slot variables. Referenced entities and time changes trigger updates.
Errors are visible and device controls remain usable. See the
[development README](./README.md) for variable definitions, limits, behavior
and examples. Developer Tools requires representative values for card-supplied
variables.

Whole-column rendering avoids a separate evaluation for every cell, but
processing several days of data can still be expensive. Consider bounded
ranges, caching, dependency tracking and batching. An external template
sensor/automation publishing an attribute remains an alternative.

When display data depends on a plan, the publisher can include the plan
revision used to calculate it. This lets a client identify stale results after
rapid edits or out-of-order external updates. Whether this metadata is required
and how to display stale results belong to the provider contract.

Other options include a template sensor that converts an existing attribute
into the agreed shape; Recorder history for past values; a separate integration
that publishes derived data as an entity attribute; or, later, a dedicated
provider API for data too large or dynamic for attributes. Template sensors
transform available data; they are not a durable schedule store. The
255-character limit applies to an entity's state, not the combined attribute
payload, but large attributes can still increase frontend traffic and Recorder
storage. Define bounded ranges, size limits and update frequency before
standardizing a provider format.

An adapter that calculates a forecast from schedule selections must subscribe
to plan changes and produce updated timestamped output without creating a
feedback loop: changing display text alone must not count as a plan mutation
or emit another plan-change event. Publishing entity attributes requires a
suitable external integration, template or other publisher; arbitrary existing
entity attributes are not assumed writable. Unknown inputs and stale external
forecasts should be visible as unknown/stale; do not present invented values
as forecasts. Render external text as text, not trusted HTML; validate styles
and avoid injection into HTML attributes. Avoid requiring third-party providers
to publish large time series
as entity states. A concrete provider protocol and update mechanism remain an
open design item.

## Card design

The card consumes configuration and a bounded range of schedule data, renders
configured read-only and device columns, and refreshes on
backend changes and slot boundaries. Each card chooses whether local days
appear side by side or consecutively in one long table, independently of other
cards displaying the same schedule. Keep selected modes distinguishable by
text/icon and accessible labels as well as color; support keyboard use and
mobile layouts. `Not selected` must look different from any configured
off mode, and a user-selected slot must look different from an
algorithm-selected slot. A pending edit should be clearly visible, become
committed only after backend confirmation, and be reverted/refreshed on error
or stale revision. Handle two open dashboards and rapid clicks without losing
updates. Preserve horizontal scrolling and focus across refreshes. Bound
action and snapshot requests; a timed-out action has an uncertain outcome and
may still complete. Do not retry it automatically, and do not unblock on a
snapshot older than an acknowledged revision. The card uses incremental
updates for selection-only changes, rebuilding for structural or external
data changes. Flex Cells is not a backend dependency.

### Per-mode cell appearance

The card's YAML can configure the font color, cell background color and font
size independently for each device and mode. Mode keys refer to the stable
mode IDs, not display labels. For example, see the complete supported card
configuration in the [development README](./README.md):

```yaml
type: custom:operations-schedule-card
schedule_id: household
snapshot_entity: sensor.operations_schedule_household_plan
columns:
  - type: device
    id: home_battery
  - type: device
    id: car
mode_styles:
  home_battery:
    charging:
      color: "#ffffff"
      background_color: "#176b37"
      font_size: "14px"
    discharging:
      color: "#ffffff"
      background_color: "#a64200"
      font_size: "14px"
  car:
    charging:
      color: "#ffffff"
      background_color: "#245aa8"
      font_size: "16px"
```

Each property is optional; omitted properties use the card's theme-aware
defaults. Style changes are presentation-only and must not reset the stored
plan. Validate device IDs, mode IDs and CSS values, and report invalid
configuration rather than silently accepting it. Apply validated values as
individual style properties, not as arbitrary HTML or CSS text.
Use a separate current-slot marker or outline so mode background colors do
not hide the current time. Mode text/icons and selection-origin indicators
remain available independently of color.

## Findings from the current prototype

References below are to the frozen prototype parity fixture
[`tests/fixtures/charging-schedule-prototype.js`](./tests/fixtures/charging-schedule-prototype.js):

- `makeDaySlots` (line 34) fixes three days and hourly rows, scans minute by
  minute and builds hour labels. Replace with shared resolution-aware,
  timezone-tested slot generation; account for repeated local times.
- `readHourlyPrices` (line 67) fixes the price source shape and `_render`
  (line 505) hardcodes price precedence. Move those policies to an external
  provider so other columns can use different data.
- SOC, capacity, power and `projectChargingHour` (line 137) are battery
  specific. Move this projection to an optional provider. Its current full-hour
  and 100% efficiency assumptions are unsuitable as generic slot behavior;
  at shorter resolutions and during the current partial slot, duration and
  data freshness must be explicit.
- `readHistoricalSoc` (line 177) and `_loadHistory` (line 458) use Recorder
  and SOC-specific carry-forward. Preserve the behavior only as an optional
  time-series adapter; do not impose it on all data sources.
- `parseSavedPlan` / `serializePlan` (lines 202 and 231) encode exactly two
  binary bit strings in `input_text`, with an 80-slot validation limit and
  fixed 255-character ceiling. Replace with a backend-owned multi-device,
  multi-mode model; 15-minute horizons already exceed the current slot limit.
- `chargeButton`, `setConfig` and `_onClick` (lines 244, 287 and 622) embed
  device IDs, binary state and labels. Replace with configurable stable
  device/mode IDs and safe mode-aware accessibility semantics.
- `_update` (line 378) uses an hourly change key and a 15-second timer.
  Backend boundary events must work at all supported resolutions without a
  browser; the UI should refresh using slot boundaries and subscriptions.
- `_render` (line 505) creates exactly four columns, reconstructs the day
  cards via `replaceChildren`, and interpolates text into button HTML. Address
  scalability, preserving focus, and safe rendering of external text.
- `_onClick` (line 622) writes the entire shared helper optimistically;
  save-generation bookkeeping is local to one card and does not serialize
  overlapping writes or protect against another card, algorithm or rollover.
  Move serialization and conflict handling to the integration.
- `configuration_templates.yaml` contains two hourly binary templates and
  `automations.yaml` contains the separate midnight rollover. Replace these
  only after equivalent integration entities and rollover are verified.

## Transition and verification

Build the new integration alongside the existing prototype; preserve the
current helper, automation and card until explicitly cut over. Start new
schedules empty; importing the current helper is not required.

### First end-to-end integration test: prototype parity

The first end-to-end test of the integration and its card must compare them
against the existing JavaScript prototype using the same fixed clock, Home
Assistant time zone, price data, SOC/history inputs, capacities, charging
powers and selected slots. Seed equivalent selections independently in both
systems for the test; this does not require automatic migration. Provide a
runnable comparison configuration and the necessary external display-data
templates or provider, not only mocked final cell texts. They must reproduce
the prototype's price blending and SOC calculations outside the generic
integration and card, including access to the history needed for past SOC.

Configure three local days of hourly slots with price, home battery and car
columns. Compare all relevant rows and both devices for:

- Day and hour labels, highlighted current hour, and independent cell
  selections. Each click cycles `not_selected` → configured modes (for the
  prototype case: `charging`, then `off`) → `not_selected`.
- Actual day-ahead prices before forecasts, two-decimal formatting, forecast
  markers and the unavailable-price dash. Where a price is missing, the
  comparison provider can explicitly produce the dash; a genuinely absent
  entry in the generic interface remains an empty cell.
- Past SOC values carried forward from Recorder history, live current SOC,
  displayed percentages and stored kWh, charging gains, their carry-forward
  to later rows and the 100% cap. Match the prototype's full-hour and 100%
  efficiency assumptions for this comparison, including the current hour.
  Exercise both `sensor` and `number` power entities and optional car
  capacity/power settings.
- Equivalent selected slots after dashboard reload, restart and midnight
  rollover, and equivalent current charging intent. Compare the prototype's
  binary sensor `on` with the new device sensor's `charging` state; an
  unselected slot corresponds to `not_selected`. Test ordinary days and DST
  transitions with their actual local-hour counts.

The target is the same user-visible behavior and calculated results for
equivalent valid inputs, not identical storage, binary sensor IDs, markup or
pixel-perfect styling. Document intentional differences, including the
generic integration's additional modes, stricter concurrency and error
handling. Do not copy battery or price policy into the generic scheduler just
to pass this test. Only after this parity test succeeds, continue with the
additional generic integration tests below.

### Additional verification and cutover

1. Test 60/30/15-minute slots, local midnight and DST, startup after missed
   rollover, entity updates at boundaries, restart persistence, invalid data,
   concurrent edits/revision conflicts, protected manual and explicitly
   disabled choices, skipped manual and past entries in whole-plan updates,
   a slot ending between snapshot read and update, and atomic failures. Also
   test snapshot-before-event ordering, card-local templates reading sensors
   and the plan, preservation of the plan after display-template edits,
   matching and mismatched external
   timestamps, partial series, local timestamps at normal, ambiguous and
   nonexistent times, Recorder exclusion, safe text rendering and unavailable
   backend behavior. Test per-device/mode font colors, backgrounds and font
   sizes, defaults, invalid configuration and current-slot visibility. Test
   the nine-device/nine-mode limits and full-horizon
   snapshot and complete-plan updates covering every device, including a
   4,320-entry normal-day case and a longer DST day. Limits must not silently
   truncate data or prevent supported configurations from being updated.
2. Verify card interaction and automation/API access with no dashboard open,
   then explicitly retire the old helper/rollover/templates if desired.

References: Home Assistant's [Template integration](https://www.home-assistant.io/integrations/template/)
[Recorder filters](https://www.home-assistant.io/integrations/recorder/#configure-filter)
and [action response data](https://www.home-assistant.io/docs/automation/action/#action-response-data)
documentation.

