# Operations Schedule development scaffold

This repository is licensed under the [MIT License](LICENSE). Separately
obtained third-party dependencies retain their own licenses.

This is an isolated, **non-operational** development scaffold. Configured
schedules have persistent plans, a snapshot sensor and current-mode sensors.
The update action supports revision-checked manual and algorithmic changes.
It includes a development Lovelace card but does not control devices. Do not
install it in a running Home Assistant configuration.

## HACS / Marketplace packaging

The repository is laid out as a HACS custom integration and declares
Home Assistant 2026.12.3 as its minimum version. The integration is still a
prototype; test it only in a separate Home Assistant instance with synthetic
entities and no device-control automations.

HACS currently supports **public** GitHub repositories only. This repository
must be committed, pushed and made public before HACS can retrieve it; none of
those steps is performed automatically. After that, in HACS select the
three-dot menu, **Custom repositories**, add
`https://github.com/vimu86/ha-operations-schedule` with type **Integration**,
and download it. HACS can use the default branch without a release.

The [development Lovelace card](custom_components/operations_schedule/frontend/operations-schedule-card.js)
is part of the integration, which serves it and loads it in the frontend; no
dashboard resource is needed. If you installed the card separately before,
delete its `/local/operations-schedule-card.js` resource and the file in
`www/`; otherwise the outdated copy can be used instead. Merge the schedule YAML below into the test
configuration, check it, then restart Home Assistant. YAML remains the source
of schedule definitions; Home Assistant imports one integration entry for
managing reload and reset.

## Isolated installation and removal

The lifecycle below is for a **separate test instance**, not the existing
Home Assistant configuration. Use synthetic entities and do not connect its
schedule sensors or actions to devices or real charging automations. The
integration schedules intent only; it does not calculate real prices or SOC,
optimize charging, or control equipment.

1. Back up the test configuration, including `.storage`, dashboards and any
   Recorder database, and verify that the backup can be restored. Use the
   Home Assistant backup/restore procedure appropriate to the installation.
2. Verify the test instance's Home Assistant and Python versions. The
   automated suite uses Home Assistant 2026.12.3 and Python 3.14; other
   versions are not established by these tests.
3. With the test instance stopped, copy
   [`custom_components/operations_schedule/`](custom_components/operations_schedule/)
   into its `custom_components/operations_schedule/`. Add the YAML configuration shown below, merging it with
   any existing configuration rather than duplicating keys.
4. Run Home Assistant's configuration check against that test configuration,
   start it, and verify the snapshot and current-mode sensors. Add the development card shown below to a test dashboard.
5. Test edits, a restart and a slot boundary with no dashboard open. Confirm
   the snapshot revision and device mode; do not assume a missing display
   provider supplies prices or SOC.

For removal, remove the card from the test dashboard. Stop the test instance, remove its
`operations_schedule` YAML and the component directory installed above, and restart. In the isolated test, Home Assistant retained the former
entity-registry entries as **unavailable**, and the integration's plan file
under `.storage` remained. Removing the integration does not erase the plan
or necessarily remove stale registry entries. Preserve them for reinstall;
only remove unwanted entries or plan files deliberately, after a verified
backup and with Home Assistant stopped where filesystem changes are needed.

For rollback, stop the instance and restore a verified compatible backup
using the installation's normal restore procedure, including matching
configuration and integration files. Do not edit plan storage while Home
Assistant is running. The automated test separately restores a saved plan
with unchanged configuration; it is not a test of every backup mechanism.

## Schedule configuration

The following YAML is supported in an isolated configuration:

```yaml
operations_schedule:
  schedules:
    - id: household
      name: Household
      resolution_minutes: 30
      days: 3
      devices:
        - id: car
          name: Car
          modes:
            - id: charging
              name: Charging
            - id: "off"
              name: "Off"
```

Multiple schedules are supported. IDs must be valid Home Assistant slugs and
unique within their respective schedule, device or mode scope. Each schedule
requires 1–5 days, a resolution of 15, 30 or 60 minutes and 1–9 devices;
each device requires 1–9 modes. An off mode is optional and is an ordinary
user-defined mode, distinct from an unset slot.
Mode IDs are limited to 255 characters; `not_selected`, `unknown` and
`unavailable` are reserved and cannot be mode IDs. Quote `"off"`: Home
Assistant's YAML parser can otherwise interpret it as a boolean.
An empty `operations_schedule: {}` creates no entities and raises a warning
in **Settings → System → Repairs**. Add a schedule and reload the integration
to clear the warning. An explicit empty `schedules` list is invalid.

## Reload and reset

In **Settings → Devices & services → Operations Schedule**, use the entry's
**Reload** menu to reread YAML without intentionally clearing selections.
After a configuration change, a selection is kept while its device ID, mode ID
and slot still exist, so renaming, reordering, adding a device or extending
`days` loses nothing. Selections of removed devices, modes or days are dropped
and the number kept is logged. Changing `resolution_minutes` or the Home
Assistant time zone resets the plan. Invalid or missing YAML is reported and
plans are left on disk.

To discard one schedule's selections, open **Configure** on the entry, select
the schedule, and explicitly confirm the reset. Only an administrator can use
this workflow. The stored plan is replaced and the previous selections cannot
be recovered from the integration. Reset also handles invalid stored plans.
Cancel leaves the plan untouched.

If reset reports an error, inspect the logs: an atomic write can have completed
even when an error was reported. Do not retry blindly.

Slots are internally identified by UTC instants and grouped by local day in
Home Assistant's time zone. Matching accepts Unix seconds, offset-bearing ISO
timestamps or `YYYY-MM-DD HH:MM` in that time zone. Ambiguous and nonexistent
local times and timestamps that are not exact slot starts are rejected. ISO
offset minutes must be between 00 and 59. ISO fractions with nonzero digits
beyond microseconds, and Unix floats that do not round-trip through timestamp
conversion, are rejected instead of being rounded onto a slot; additional
trailing zero digits are accepted. The coordinator refreshes the model at slot
boundaries and time-zone changes and periodically checks for missed boundaries
or clock changes.

If a local day cannot be divided into whole slots at the configured resolution
(for example, a 23.5-hour day with 60-minute slots), the affected schedule's
sensors become unavailable and an error is logged. Other schedules continue
and the coordinator retries.

## Plans, sensors and Recorder

Each configured schedule creates one snapshot sensor, one current-mode
sensor per device, one switch for the card's touch protection and nine
[buttons to save, load and reset selections](#save-load-and-reset-buttons). The
snapshot contains the revision, a shared UTC start and all device slots;
each slot contains a mode and source (`manual`, `algorithm` or `unset`).
A snapshot also includes the schedule's `name`, `time_zone` and
`resolution_minutes`; each device includes its `id`, `name`
and `modes` list of `{id, name}` mappings. The card reads these and the
revision from the same snapshot. Slot `i` of every device starts at the shared
UTC `start` plus `i * resolution_minutes` minutes; devices have equal-length
slot arrays. Convert the resulting instant to `time_zone` when displaying local
time, including on DST transition days.
After a confirmed reset the snapshot also contains a `generation` token.
Read it together with the revision and pass it as `expected_generation` in
every update; the action rejects missing or stale tokens for such plans.
Older plans without a generation continue to accept requests without one.
Update custom cards and automations before resetting; the bundled card handles
both formats.
A current-mode sensor shows `not_selected` for an unselected slot, which is
distinct from any user-defined off mode. Entity IDs are managed by Home
Assistant and can differ from examples or be renamed.

Individual update actions use absolute slot timestamps.

Plans are stored privately under the isolated configuration's `.storage`
directory using Home Assistant's atomic JSON helper. Rollover retains
overlapping selections and initializes new slots as unset. Resolution or
time-zone changes reset the affected plan and are logged; other configuration
changes keep the selections that still apply (see [Reload and reset](#reload-and-reset)).
Unreadable or malformed storage is left untouched and the sensors become
unavailable; resolve the storage problem or restore a backup instead of
assuming the plan was empty. Alternatively, reset the plan if losing its
selections is acceptable.

A failed atomic write can have replaced the storage file before the failure
was reported. The affected sensors become unavailable; the coordinator
reloads storage and requires a successful write before publishing again. It
does not assume the failure rolled back. After a crash or power loss, either
the previous state (including no file on an initial write) or the new file
may survive. A restart loads and validates the file that exists.

## Save, load and reset buttons

Each schedule has nine buttons, here for a schedule named "Household":

| Button | Press |
| --- | --- |
| `button.operations_schedule_household_save_to_slot1` … `slot4` | Saves all selections, replacing what the slot contained |
| `button.operations_schedule_household_load_from_slot1` … `slot4` | Replaces the selections by the saved ones |
| `button.operations_schedule_household_reset` | Removes all selections; the saved slots stay |

- A slot stores the day's position (today, tomorrow, …) and the local time, not
  the date. A plan saved on Monday and loaded on Thursday starts on Thursday;
  a plan saved before midnight and loaded after it therefore moves by one day.
- Loading replaces the running and all later slots, also with "not selected".
  Completed slots do not change. Each selection keeps its origin (`manual` or
  `algorithm`).
- Selections of devices, modes or days that no longer exist are left out. A
  slot saved with another `resolution_minutes` cannot be loaded.
- Loading an empty slot reports an error and changes nothing. The attribute
  `saved_at` of the save and load buttons shows when a slot was last saved.
- Buttons act at once without asking. To confirm first, use the `confirmation`
  option of the dashboard's tap action.
- Loading and resetting are ordinary plan changes: they increase the revision
  and fire `operations_schedule_plan_changed` with source `manual`. Unlike the
  reset under **Configure**, the reset button does not create a `generation`
  and cannot repair invalid stored plans.

The slots are stored in `.storage/operations_schedule_saved.<schedule ID>` and
survive restarts and both kinds of reset. An unreadable file is left untouched,
and saving and loading report an error until it is repaired or removed.

## Column snapshots

A snapshot is a numeric copy of a column. It shows later what the schedule
expected, to compare it with the recorded history. List the columns under the
schedule:

```yaml
operations_schedule:
  schedules:
    - id: household
      # name, resolution_minutes, days and devices as above
      snapshot_time: "00:06"              # optional, local time; keep the quotes
      snapshots:
        - id: battery
          name: OSP Snapshot Battery      # creates sensor.osp_snapshot_battery
          device: home_battery            # optional: also stores the planned modes
          template: >
            {{ {'start': state_attr('sensor.battery_forecast', 'data').start,
                'resolution_minutes': 30,
                'unit': '%',
                'values': state_attr('sensor.battery_forecast', 'numbers')} }}
```

The template returns a mapping, or its JSON, with `start`,
`resolution_minutes`, `values` and optionally `unit`. It can use the same data
as a card column, but the values must be numbers, numeric strings or null;
labels such as `82 %` are rejected. `start` must be the start of the schedule's
first day. Values after its last day are left out. The template is evaluated
only when a snapshot is taken.

Snapshots are taken every day within a minute after `snapshot_time`. The
default of 00:06 gives forecasts time to move to the new day. If that fails or Home Assistant is not running, the integration tries
again every minute and logs a warning after 10 failures. The button
`button.operations_schedule_<schedule name>_take_snapshot` takes all snapshots
of a schedule at once. If a column fails, the button reports it and that
column keeps its previous snapshot.

The state of the sensor is the time of the snapshot. Its attributes are
`unit`, `reason` (`daily` or `manual`) and `data`:

```yaml
data:
  - timestamp: "2026-12-29T00:00:00+01:00"   # start of the slot
    value: 82
    mode: charging                           # only with device; null if unset
```

A snapshot contains the whole column, including slots that had already passed
when it was taken. Each sensor holds only the latest snapshot, also after a
restart. Recorder keeps the earlier ones for its usual time, as long as the
attributes are smaller than its limit of 16 KiB. That is enough for three days
with 30-minute slots, but not for three days with 15-minute slots.

## Updating a plan

Read `revision`, `generation` (when present), and `devices` from the same live snapshot before
calling `operations_schedule.update_slots`. For example, this manual patch
uses an illustrative revision and slot; substitute the current values:

```yaml
action: operations_schedule.update_slots
data:
  schedule_id: household
  source: manual
  expected_revision: 0
  # Include expected_generation when the snapshot has a generation:
  # expected_generation: "replace-with-current-generation"
  changes:
    - id: car
      slots:
        - start: "2026-12-29T14:00:00Z"
          mode: charging
response_variable: result
```

Manual patches list one or more distinct devices and one or more distinct
slots per device. A mode must belong to that device; `null` clears its
selection and origin. Manual edits can target current and future slots only.
If any requested slot has ended, the action rejects the entire manual patch,
including attempts to clear a completed slot. An eligible edit can replace
algorithmic or manual selections. Selecting an algorithmic mode manually,
even the same mode, changes its origin to `manual`.

An `algorithm` request uses the same structure but must include **every**
configured device and every slot in the snapshot, including past and unset
slots. Use `null` for an intended unset slot. The integration protects manual
choices and completed slots, reporting attempted changes to them as skipped;
the current slot remains eligible unless manually selected. A slot is past
when its end is at or before the single decision instant captured after
validation and immediately before persistence. A skipped item has reason
`past` or `manual`; `past` takes precedence when both apply. Unchanged
protected entries are not reported as skipped.

Successful response shape:

```yaml
revision: 1
applied: 1
skipped:
  - id: car
    start: "2026-12-29T12:00:00Z"
    reason: past
```

For a plan with a generation, successful responses also contain `generation`.
`applied` counts changed device-slots, including origin changes. A no-op keeps
the revision and emits no event. Malformed requests and stale revisions fail
as a whole; a conflict error includes the current revision. The action
requires the snapshot sensor to be active and available.

There is no idempotency key or automatic retry. On conflict, reread the
snapshot and deliberately reapply or recompute the change. After a write
error, wait for the sensor to recover and reread the plan and revision before
deciding whether to retry: the failed write may have reached disk. A lost
success response must be handled the same way. Blocking calls and WebSocket
calls requesting a response receive errors; a non-blocking call returns
before a later failure, which Home Assistant logs instead.

After a write completes, the integration refreshes the current slot and
horizon before publishing. If midnight passes during the write, rollover can
advance the response revision again and remove slots that have expired. The
event's affected range covers both horizons in that case. If a configuration
or time-zone change resets the just-saved plan, the action reports the reset
instead of claiming that its changes remain applied; reread the snapshot.

If a sensor notification fails after a successful save, the action reports
that the plan was saved but publication failed. The integration logs the
failure, attempts to make the sensors unavailable, suppresses the event and
retries publication. Once all notifications succeed, it publishes the
recovered revision before sending a reconciliation event. If Home
Assistant's state machine itself cannot mark an entity unavailable, its
displayed state cannot be guaranteed; check the logs. Sensor states are
published individually, not as a single atomic Home Assistant state change.

After a committed change and updated sensor states, the integration fires
`operations_schedule_plan_changed` with `schedule_id`, `revision`, `source`
(`manual`, `algorithm`, `reconcile`, or `reset`) and an affected UTC range `start`
(inclusive) and `end` (exclusive). Reconciliation events use the whole new
horizon, including recovery of a previously unannounced revision. Events do
not include the complete plan; they include `generation` when present.
Initial startup and no-op updates do not emit
an event. The integration never triggers an external planner.

Snapshot plan attributes are automatically excluded from Recorder; their
live attributes remain available. The snapshot's short state and standard
metadata may still be recorded, and current-mode sensors follow normal Recorder
settings. Optionally exclude the entire snapshot sensor by merging its actual
entity ID into your existing `recorder.exclude.entities` list, taking existing
include/exclude filters and entity renames into account. For example:

```yaml
recorder:
  exclude:
    entities:
      - sensor.operations_schedule_household_plan
```

This is an example, not a request to add a second `recorder` section or change
the running configuration.

To enable optional integration debug messages, merge the following into the
existing Home Assistant `logger.logs` configuration:

```yaml
logger:
  logs:
    custom_components.operations_schedule: debug
```

Remove that entry and restart the test instance to return to the previous
configured log level. Messages may include schedule IDs, timestamps and error
details; review logs before sharing them. Card errors are displayed in the
card and are not controlled by this Python logger setting.

## Development card

The integration loads the card automatically. After installing or updating,
restart Home Assistant and reload the browser page, then add a manual card.
Use the **actual** snapshot and data entity IDs; the example data sensors
below are external providers and are not created by this integration:

```yaml
type: custom:operations-schedule-card
schedule_id: household
snapshot_entity: sensor.operations_schedule_household_plan
days: 3
layout: side_by_side
start_at_current_hour: false
columns:
  - type: data
    name: Price
    entity: sensor.example_prices
    attribute: series
  - type: device
    id: car
    name: Car
    entity: sensor.example_car_forecast
    attribute: series
mode_styles:
  car:
    charging:
      color: "#ffffff"
      background_color: "#245aa8"
      font_size: "16px"
```

Set `hide_unset: true` to leave out the word "Unset" in empty cells. They then
show only the text of their `entity`, if any. Screen readers still announce
"Unset".

### Card-local templates

Define a Jinja `template` directly on a data or device column. For example:

```yaml
type: custom:operations-schedule-card
schedule_id: household
snapshot_entity: sensor.operations_schedule_household_plan
days: 1
columns:
  - type: data
    name: Slot start
    template: "{{ slot.start }}"
  - type: data
    name: Forecast
    template_mode: series
    template: >-
      {{ {'start': plan.start, 'resolution_minutes': plan.resolution_minutes,
          'values': state_attr('sensor.example_prices', 'values') or []} | to_json }}
  - type: device
    id: car
    template: "{{ slot.mode or 'Not planned' }}"
```

Replace the snapshot and example price sensor IDs with actual entities. The
default `template_mode` is `slot`: it renders once for each slot. `slot.index`
is zero-based and `slot.start` is the UTC ISO start instant; on a device
column, `slot.mode` and `slot.source` describe the committed selection.
`plan` contains the complete snapshot attributes, and `device` contains the
snapshot device on device columns. All columns in a row share a start instant.

With `template_mode: series`, the template renders once and returns a compact
series object with `start`, `resolution_minutes`, `values` and optional
`styles` and `day_summaries`, as described below. Use `to_json` for JSON output. `plan` and (on a device
column) `device` are available, but `slot` is not. Values align by start
instant; a missing or null value leaves a data cell blank or uses the default
device label. An empty string deliberately hides the label. Numeric and text
values are rendered as text, never HTML.

On a device column, template text replaces the mode label; origin, pending
status and the edit button remain. Pending edits use the pending mode label
until confirmed. A failed template displays a warning and falls back to blank
data cells or the normal device label. Home Assistant's normal Jinja handling
of missing entities applies, so use an explicit fallback where appropriate.

Templates use Home Assistant's live template subscriptions and update when
their referenced entities change; no restart is needed after editing a card.
Each card supports up to nine templates, each at most 32,768 UTF-8 bytes.
Rendered series are limited to 131,072 UTF-8 bytes, 512 entries and 512 UTF-8
bytes per value. A column cannot combine `template` with `entity` or
`attribute`. To test a slot template in Developer Tools > Template, first
define representative `plan`, `device` and `slot` variables; the editor does
not supply card variables automatically.

Set `start_at_current_hour: true` to hide previous hours in either layout.
For example, at 14:45 with 30-minute slots, the table starts at 14:00.
The 14:00 slot is read-only and the 14:30 slot is still editable. The card
uses the schedule time zone and advances at hour boundaries. By default
(`false`) it shows the full day. Completed slots are always read-only.
Filtering leaves the plan, template indices and forecast series unchanged.

`days` is optional and defaults to the full 1–5-day horizon; it cannot exceed
that horizon. `layout` is `side_by_side` (default) or `consecutive`. Date
headings include the weekday in the Home Assistant language, and table
contents are centered. Columns are ordered as listed. A `data` column needs an
`entity` or `template`; a `device` column needs a configured device `id` and
may additionally specify an external `entity` or `template`. `attribute`
defaults to `series`. Names are optional. Clicking a
device button cycles through unset and all configured modes in their
configured order (in this example: Unset, Charging, Off, Unset). An unset
cell shows only `Unset`. Selected cells show **M** (manual) or **A**
(algorithm) in the upper-left corner. Hover over the letter for its full
meaning. Pending edits show `Pending`. Device labels preserve line breaks.
For example, use `{{ '12%\n19%' }}` in a YAML block template to display two
lines. HTML such as `<br>` is displayed literally.

Click anywhere in a device cell to change its mode. Widths are optional:

```yaml
time_width: 70px       # Time column
column_width: 110px    # default for all other columns
table_width: auto      # fit the columns instead of filling the card
row_height: 36px       # lower, more compact rows
columns:
  - type: device
    id: car
    width: 160px       # overrides column_width
```

`row_height` sets the height of the slot rows and reduces the space around the
text. A row still grows if its text needs more room, so use a smaller
`font_size` or fewer lines for very low rows. It accepts the same values as the
column widths. Low rows are harder to hit on a touch screen; without
`row_height`, buttons are at least 40 pixels high.

Column widths accept a number (pixels) or a `px`, `em`, `rem` or `ch` value;
`table_width` also accepts a percentage or `auto`, and applies to each day's
table in the `side_by_side` layout. By default the table fills the card and
columns without a width share the remaining space. If every column, including
Time, has a width, the table uses exactly those widths. Setting a wider
`table_width` stretches the columns; text wraps in narrower ones.

On a touch screen the table is locked, so touching it while scrolling does not
change the plan. Hold a cell for about half a second until it has filled up:
this changes its mode and unlocks the table, shown by a frame around it. Then
single taps change the mode of any cell. The table locks again 5 seconds after
the last change. Mouse and keyboard always change the mode directly.

To let every tap change the mode instead, turn off the switch
`switch.operations_schedule_<schedule name>_first_tap_needs_long`. The
integration creates one for each schedule. It is on by default, keeps its
position across restarts and applies to all devices. The card finds it by
itself, even if you rename it.

Click a column header to hide the column. It shrinks to a thin strip that keeps
its cell colors; click anywhere on the strip to show it again. This never
changes a mode. The Time column stays visible. Each browser remembers its
hidden columns for each schedule.

The dashboard determines the width of the card itself. In a **sections** view,
use the card's **Layout** tab or `grid_options: {columns: full}`, and increase
the section's width for more than one section column. In a **masonry** view the
column width is fixed; use a sections or panel view for a wider card.

Style keys are configured device and mode IDs. Optional `color` and
`background_color` must be valid CSS colors (not CSS variables); `font_size`
accepts positive `px` up to 48, `em`/`rem` up to 3, or `%` up to 300. Omitted
properties use theme-aware defaults. Invalid styles or IDs are reported.
The current-slot outline is separate from the mode color. Each day table can
scroll horizontally on a narrow screen; the scroll region is keyboard
focusable. Large schedules still contain many keyboard tab stops.

External attributes use the same compact object as template sensors:

```yaml
start: '2026-12-29T00:00:00Z'
resolution_minutes: 60
values: [29.16, null, 28.58]
```

`start` is Unix seconds, an offset-bearing ISO 8601 timestamp, or an
unambiguous local `YYYY-MM-DD HH:MM` in the schedule time zone.
`resolution_minutes` is 15, 30 or 60. Each of up to 512 values is a string,
finite JavaScript-safe number, `null` for missing data, or an object with a
named style (see [Cell styles](#cell-styles)). Index `i` means
`start + i * resolution_minutes` in real elapsed time. Values match slot
starts exactly, without interpolation; missing values do not clear selections.
Invalid or misaligned data is reported. An unavailable entity or invalid
attribute is shown as a warning. External text is rendered as text, not HTML.
The producer handles price blending, SOC calculation and forecast freshness.

### Cell styles

External attributes and `series` templates can style individual cells. Define
each style once under `styles` and refer to it by name:

```yaml
start: "2026-12-31T00:00:00Z"
resolution_minutes: 30
styles:
  low:  {color: "#ffffff", background_color: "#b00020"}
  high: {color: "#ffffff", background_color: "#2e7d32", font_size: "14px"}
values:
  - "38 %"                        # only text
  - {value: "12 %", style: low}
  - {value: "95 %", style: high}
  - {style: low}                  # only the color
  - null
```

In a Jinja template, only the entries that need a style have to be objects:

```jinja
{% set result.values = result.values + [{'value': label, 'style': 'low'} if low else label] %}
```

To style a whole column, set `style` on the card column instead:

```yaml
columns:
  - type: data
    name: Price
    entity: sensor.example_prices
    style:
      color: "#666666"
      font_size: 12px
```

Both accept `color`, `background_color` and `font_size` with the same limits as
`mode_styles`. Each property is taken from the cell style, then `mode_styles`,
then the column `style`, then the theme. A pending edit does not use the cell
style. An unknown or invalid cell style shows a warning and the unstyled text.
Templates in the default `slot` mode return text only; use
`template_mode: series` for cell styles.

### Day summary rows

Set `day_summary_rows: true` on the card to show one extra row per day, for
example with the average price or the expected solar energy. It is off by
default. The row is labeled `Day` and stands above the slots of its day: below
the date heading in the `consecutive` layout, below the column headers in the
`side_by_side` layout.

The card does not calculate anything. Each column shows the text that its
attribute or `series` template supplies under `day_summaries`, by local date
(`YYYY-MM-DD`) in the schedule time zone:

```yaml
start: "2026-12-31T00:00:00Z"
resolution_minutes: 30
styles:
  low: {color: "#ffffff", background_color: "#b00020"}
values: ["38 %", "12 %"]
day_summaries:
  "2026-12-31": "Min 12 %"                      # only text
  "2027-01-01": {value: "Min 8 %", style: low}  # with a cell style
```

A card that uses such an attribute for the car and adds today's summary to the
prices with a template:

```yaml
type: custom:operations-schedule-card
schedule_id: household
snapshot_entity: sensor.operations_schedule_household_plan
day_summary_rows: true
columns:
  - type: device
    id: car
    entity: sensor.example_car_forecast
    attribute: series
  - type: data
    name: Price
    template_mode: series
    template: >-
      {{ dict(state_attr('sensor.example_prices', 'series'),
              day_summaries={now().date() | string: 'Ø ' ~ states('sensor.example_average_price')})
         | to_json }}
```

- Summaries accept the same entries as `values`: text, numbers, line breaks
  and named styles. The column `style` applies as well, `mode_styles` do not.
- Dates without a summary and columns without `day_summaries` stay blank;
  dates that are not displayed are ignored. An invalid summary shows a warning
  and leaves the slots unchanged.
- Templates in the default `slot` mode have no summaries; use
  `template_mode: series`.
- The row is read-only and its cells are hidden together with their column.
- With `start_at_current_hour: true` the supplied text is unchanged, so it can
  still describe the whole day.

Update the card on every installation before adding `day_summaries` to a
sensor: older versions reject the whole series.

Recorder does not store state attributes above 16,384 bytes. If a long styled
series exceeds this, the card still works, but consider excluding the sensor
from Recorder if its history is not needed.

Edits use the revision-checked Home Assistant WebSocket action. A click in the
running slot is saved 1 second after the last click, so cycling past other
modes does not switch the device. Clicking another cell or leaving the
dashboard view saves it at once; closing or reloading the browser page within
that time can lose it. Clicks in other slots are saved immediately, so
intermediate modes can be saved too. Edits are queued; they are not considered
committed until the snapshot confirms the response. On a conflict or error the
pending queue is discarded and the card refreshes the snapshot; review it
before retrying. If refresh fails, editing remains blocked and a refresh button
is offered. Action and snapshot requests time out after 15 seconds. A timed-out
action may still complete: unsent edits are cleared and editing stays blocked
until its request settles. You may refresh to inspect the snapshot while
waiting, but an early snapshot does not prove the action failed. If the
eventual response identifies a saved revision, the card will not unblock on an
older snapshot. A rejected request can also have an uncertain outcome; reread
the plan and revision before deliberately retrying. Reloading the dashboard
does not cancel an in-flight action and can clear the card's temporary block.

Horizontal scroll is retained through card refreshes, and ordinary selection
changes and new template results update their cells without rebuilding the
entire table. Template text stays visible until the new result arrives. Closing the
card does not stop the backend. The card is still an isolated development feature.

## Testing

The test environment targets Home Assistant 2026.12.3 and Python 3.14.2 or
newer. From this directory, create a separate virtual environment and install
the pinned Home Assistant test package:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest
```

Check the integration's Python code separately:

```sh
.venv/bin/ruff check custom_components/operations_schedule
.venv/bin/mypy --follow-imports=silent custom_components/operations_schedule
```

These commands use Ruff's default rules and mypy's default checks, with
diagnostics from imported dependencies suppressed. They do not run hassfest.
The [GitHub workflow](.github/workflows/validate.yml) runs these checks, the
tests, hassfest and HACS validation. It omits the prototype parity tests, which
need the separately licensed Flex Cells bundle described below.
Hassfest from the matching Home Assistant 2026.12.3 source was also run
locally against the custom integration. The official custom-integration
hassfest GitHub Action uses Docker; its image was not run locally.

Alternatively set `OPERATIONS_SCHEDULE_CHROMIUM` to the absolute path of an
existing compatible Chrome/Chromium executable when running pytest. Browser
tests run local synthetic cases, the actual Home Assistant frontend and its
real WebSocket action; they never connect to the live instance. The frontend
test uses two independently authenticated browser contexts, disconnects one
while the other edits, then checks reconnect and reload. Keyboard, focus and
accessibility-tree semantics are tested automatically.

Isolated Orca 50.3 and Chrome tests with synthetic data confirmed spoken
control labels, table headers, a pending edit and a simulated conflict.
After changing the live region, a further run also spoke the saved state;
the pending state was spoken twice in that run. Speech output was inspected
in Orca's logs and routed to a silent device; no human listening or
assistive-technology usability test was done, and other combinations have not
been verified.

The maximum-horizon test measures initial rendering, click handling and a
single-slot snapshot update for 4,320 device cells on a 390-pixel viewport.
Its 250 ms limits apply to the synchronous click and snapshot-update portions,
not network latency or frame presentation; results vary by machine.

Tests copy this scaffold and a separate test-only feasibility integration into
temporary Home Assistant configuration directories. They do not use or alter
the existing Home Assistant database or configuration. Each test documents
its objective; the pytest summary lists those objectives with their outcomes,
including failures. Recorder is tested against an isolated SQLite database;
the restart tests use separately bootstrapped processes with real isolated
plan and entity-registry files and a fixed clock, including a failed
post-replacement directory sync.

The [prototype parity test](tests/test_prototype_parity.py) runs the original
prototype, the local Flex Cells bundle and this card side by side in the
isolated frontend. It checks the source hash and recorded baseline, every
displayed row, real selections, reload, midnight rollover and a full-process
restart on synthetic inputs. It covers ordinary and Berlin DST days, optional
car settings, both power-entity domains, history and the charging cap. Run it
from this directory with:

```sh
OPERATIONS_SCHEDULE_CHROMIUM=/path/to/chrome .venv/bin/python -m pytest -q tests/test_prototype_parity.py
```

The frozen prototype fixture is included in this repository. Flex Cells is a
separately licensed third-party dependency and is not included: place its
`flex-cells-card.js` bundle at `tests/fixtures/flex-cells-card.js` (ignored by
Git), or set `OPERATIONS_SCHEDULE_FLEX_CELLS` to its absolute path. The bundle
used for the recorded parity run had SHA-256
`e4948b4fef0eaee205047dcce96775b9cd7843bd5a0a7ae1edf858276c3317b9`.
Observe the [Flex Cells license](https://github.com/michalowskil/flex-cells-card/blob/main/LICENSE)
when obtaining or sharing it. Its [comparison provider](tests/fixtures/operations_parity/__init__.py)
is test-only: it uses separately seeded synthetic history equivalent to the
isolated Recorder data and is not a validated charging algorithm or a
production integration. The [helper and rollover fixture](tests/fixtures/prototype_parity.yaml)
models the live prototype's valid-plan behavior; its error notification text
is intentionally synthetic. Neither the live configuration nor devices are
used. The new current-mode sensors are multi-state rather than binary, and
the plans have different internal storage. Invalid provider inputs make its
series unavailable instead of preserving stale results.

The API feasibility tests use synthetic states and handlers;
the separate update tests exercise the real action. To show the measured
compact JSON sizes as well as the objectives:

```sh
.venv/bin/python -m pytest -q -s tests/test_feasibility.py
```

In Home Assistant 2026.12.3, the tested maximum-size snapshots exceeded
Recorder's 16,384-byte attribute limit, even though state and WebSocket
transport succeeded. See the [implementation plan](operations-schedule-implementation-plan.md)
for the measurements, Recorder guidance and scope of the tests.

The `config` directory contains an example Home Assistant configuration.
Once the test dependencies are installed, copy it and the integration to a
temporary directory before checking it:

```sh
test_config="$(mktemp -d)"
cp config/configuration.yaml "$test_config/"
cp -R custom_components "$test_config/"
.venv/bin/hass --script check_config --config "$test_config"
printf 'Temporary configuration: %s\n' "$test_config"
```

The example restricts Home Assistant's HTTP server to `127.0.0.1:18173`.
Home Assistant may load additional built-in components and install their
dependencies on first startup. Any manually started instance must use an
isolated configuration and must not load the real user's integrations or
automations.

For a browser UI, add `frontend:` in a
**temporary configuration** as above. The minimal example does not enable the
frontend. Home Assistant may install frontend and other built-in dependencies
and set up additional integrations during onboarding. Do not connect the
isolated instance to real devices or automations. Ensure the port is free,
then start the copy:

```sh
.venv/bin/hass --config /absolute/path/to/temporary/config
```

Open `http://127.0.0.1:18173/` locally and complete Home Assistant's initial
setup. The empty example creates no schedule entities and raises a Repairs
warning. Add a schedule as shown above and restart the temporary instance to
create schedule sensors. Stop the example with Ctrl+C. Home Assistant writes
runtime files under the temporary copy; it does not modify the existing Home
Assistant database or configuration.
