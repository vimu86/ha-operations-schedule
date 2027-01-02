"""Reconcile committed schedule plans with Home Assistant's clock."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from homeassistant.const import EVENT_CORE_CONFIG_UPDATE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .config import ScheduleConfig
from .plan import (
    InvalidPlanStorageError,
    Plan,
    PlanStorage,
    PlanStorageError,
    pending_reset,
    reconcile_plan,
    same_grid,
    slot_key,
)
from .saved import SavedPlan, SavedPlanStorage, capture, clear, restore
from .time_model import Slot, TimeModel, TimeState
from .updates import apply_changes, validate_changes

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class ScheduleRuntime:
    """The configuration, committed plan, and current time state."""

    config: ScheduleConfig
    model: TimeModel
    storage: PlanStorage
    saved_storage: SavedPlanStorage
    state: TimeState | None = None
    plan: Plan | None = None
    error: str | None = None
    loaded: bool = False
    needs_resync: bool = False
    saved: dict[int, SavedPlan] | None = None
    snapshot_ready: bool = False
    published_revision: int | None = None
    listeners: set[Callable[[], None]] = field(default_factory=set)
    failed_listeners: set[Callable[[], None]] = field(default_factory=set)


class ScheduleCoordinator:
    """Keep independent persisted schedule horizons current without a dashboard."""

    def __init__(
        self,
        hass: HomeAssistant,
        schedules: tuple[ScheduleConfig, ...],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.hass = hass
        self.clock = clock or dt_util.utcnow
        self.schedules = {
            config.id: ScheduleRuntime(
                config, TimeModel(config), PlanStorage(hass, config.id),
                SavedPlanStorage(hass, config.id),
            )
            for config in schedules
        }
        self._lock = asyncio.Lock()
        self._point_unsub: CALLBACK_TYPE | None = None
        self._interval_unsub: CALLBACK_TYPE | None = None
        self._config_unsub: CALLBACK_TYPE | None = None
        self._stop_unsub: CALLBACK_TYPE | None = None
        self._stopped = False
        self._started = False

    async def async_start(self) -> None:
        """Restore plans and subscribe to time and configuration changes."""
        self._stopped = False
        self._started = True
        for item in self.schedules.values():
            await self._async_load_saved(item)
        await self.async_reconcile()
        if not self.schedules:
            return
        self._config_unsub = self.hass.bus.async_listen(
            EVENT_CORE_CONFIG_UPDATE, self._config_changed
        )
        self._interval_unsub = async_track_time_interval(
            self.hass, self._time_changed, timedelta(minutes=1)
        )
        self._stop_unsub = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._home_assistant_stopping
        )
        self._schedule_boundary()

    @callback
    def async_subscribe(self, schedule_id: str, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Subscribe a sensor to changes of its schedule."""
        listeners = self.schedules[schedule_id].listeners
        listeners.add(listener)

        @callback
        def unsubscribe() -> None:
            listeners.discard(listener)
            self.schedules[schedule_id].failed_listeners.discard(listener)

        return unsubscribe

    async def async_reconcile(self) -> None:
        """Commit a coherent plan before publishing each refreshed state."""
        async with self._lock:
            if self._stopped:
                return
            for item in self.schedules.values():
                await self._async_reconcile_item(item, self.clock())
                if self._stopped:
                    return
            self._schedule_boundary()

    async def _async_reconcile_item(
        self, item: ScheduleRuntime, now: datetime, *, publish: bool = True
    ) -> None:
        previous = (item.state, item.plan, item.error)
        recovered = False
        try:
            if not item.loaded:
                item.plan = await item.storage.async_load()
                item.loaded = True
                now = self.clock()
            if item.needs_resync and item.plan is not None:
                await self._async_save(item, item.plan)
                now = self.clock()
            while True:
                zone = ZoneInfo(self.hass.config.time_zone)
                try:
                    state = item.model.reconcile(now, zone)
                except ValueError:
                    if (
                        item.plan is not None
                        and not item.plan.reset_pending
                        and not same_grid(item.plan, item.config, zone.key)
                    ):
                        reset = pending_reset(item.plan)
                        await self._async_save(item, reset)
                        item.plan = reset
                        _LOGGER.warning(
                            "Schedule %s reset after resolution or time-zone change",
                            item.config.id,
                        )
                    raise
                plan = reconcile_plan(item.config, state, item.plan)
                if plan is item.plan:
                    break
                old_plan = item.plan
                await self._async_save(item, plan)
                item.plan = plan
                if old_plan is not None:
                    if not same_grid(old_plan, item.config, state.time_zone):
                        _LOGGER.warning(
                            "Schedule %s reset after resolution or time-zone change",
                            item.config.id,
                        )
                    elif old_plan.config != item.config:
                        before = sum(map(len, old_plan.selections.values()))
                        kept = sum(map(len, plan.selections.values()))
                        _LOGGER.log(
                            logging.WARNING if kept < before else logging.INFO,
                            "Schedule %s configuration changed; kept %s of %s selections",
                            item.config.id, kept, before,
                        )
                    else:
                        _LOGGER.debug(
                            "Schedule %s horizon rebased to revision %s", item.config.id, plan.revision
                        )
                now = self.clock()
        except (ValueError, ZoneInfoNotFoundError, PlanStorageError) as err:
            self._set_error(item, str(err))
        except asyncio.CancelledError:
            item.plan = None
            item.loaded = False
            item.needs_resync = True
            self._set_error(item, "Reconciliation interrupted; storage outcome uncertain")
            if not self._stopped:
                self._notify(item)
            raise
        else:
            recovered = item.error is not None
            item.plan = plan
            item.state = state
            if previous[0] is None or previous[0].current_slot != state.current_slot:
                _LOGGER.debug("Schedule %s entered slot %s", item.config.id, state.current_slot.start)
        if self._stopped or not publish:
            if not publish and item.state is not None:
                item.error = None
            return
        if (item.state, item.plan, item.error) != previous and not self._publish(item):
            return
        if item.state is not None and item.plan is not None:
            if recovered:
                item.error = None
                _LOGGER.info("Schedule %s recovered", item.config.id)
            if item.published_revision is not None and item.published_revision != item.plan.revision:
                self._fire_change(item, "reconcile", item.state.days[0].slots[0].start,
                                  item.state.days[-1].slots[-1].end)
            item.published_revision = item.plan.revision

    def _set_error(self, item: ScheduleRuntime, error: str) -> None:
        if item.error != error:
            _LOGGER.error("Schedule %s unavailable: %s", item.config.id, error)
        item.state = None
        item.error = error

    @callback
    def _notify(self, item: ScheduleRuntime) -> bool:
        success = True
        for listener in tuple(item.listeners):
            try:
                listener()
            except Exception as err:  # noqa: BLE001 - isolate failing sensor callbacks
                success = False
                if listener not in item.failed_listeners:
                    _LOGGER.error(
                        "Schedule %s sensor notification failed: %s", item.config.id, err
                    )
                item.failed_listeners.add(listener)
            else:
                item.failed_listeners.discard(listener)
        return success

    @callback
    def _publish(self, item: ScheduleRuntime) -> bool:
        if self._notify(item):
            return True
        self._set_error(item, "Sensor notification failed")
        self._notify(item)
        return False

    @callback
    def _fire_change(
        self, item: ScheduleRuntime, source: str, start: datetime, end: datetime,
        context: Context | None = None,
    ) -> None:
        if item.snapshot_ready and item.plan is not None:
            data = {"schedule_id": item.config.id, "revision": item.plan.revision,
                    "source": source, "start": slot_key(start), "end": slot_key(end)}
            if item.plan.generation is not None:
                data["generation"] = item.plan.generation
            self.hass.bus.async_fire(
                "operations_schedule_plan_changed", data, context=context,
            )

    async def async_reset(self, schedule_id: str) -> None:
        """Reset one plan, waiting for completion even if cancelled."""
        task = asyncio.create_task(self._async_reset(schedule_id))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except HomeAssistantError:
                    break
            if not task.cancelled() and (error := task.exception()) is not None:
                _LOGGER.error("Schedule %s interrupted reset failed: %s", schedule_id, error)
            raise

    async def _async_reset(self, schedule_id: str) -> None:
        async with self._lock:
            if self._stopped:
                raise HomeAssistantError("Operations Schedule is stopped")
            item = self.schedules.get(schedule_id)
            if item is None:
                raise ServiceValidationError(f"Unknown schedule: {schedule_id}")
            try:
                state = item.model.reconcile(self.clock(), ZoneInfo(self.hass.config.time_zone))
                try:
                    old = await item.storage.async_load()
                except InvalidPlanStorageError:
                    old = None
                plan = replace(
                    reconcile_plan(item.config, state, None),
                    revision=old.revision + 1 if old is not None else 0,
                    generation=uuid.uuid4().hex,
                )
                await self._async_save(item, plan)
            except (ValueError, ZoneInfoNotFoundError, PlanStorageError) as err:
                self._set_error(item, f"Reset failed: {err}")
                self._notify(item)
                raise HomeAssistantError(f"Cannot reset schedule {schedule_id}: {err}") from err
            if self._stopped:
                item.plan = None
                item.loaded = False
                item.needs_resync = True
                raise HomeAssistantError("Stopped during reset; reread the snapshot")
            item.plan = plan
            item.loaded = True
            item.state = state
            item.error = None
            await self._async_reconcile_item(item, self.clock(), publish=False)
            if self._stopped:
                raise HomeAssistantError("Stopped after reset; reread the snapshot")
            if item.state is None or item.plan is None or not item.snapshot_ready:
                if not item.snapshot_ready:
                    self._set_error(item, "Snapshot removed after reset")
                self._notify(item)
                raise HomeAssistantError("Reset saved but publication failed; reread the snapshot")
            if not self._publish(item):
                raise HomeAssistantError("Reset saved but publication failed; reread the snapshot")
            item.published_revision = item.plan.revision
            self._schedule_boundary()
            self._fire_change(item, "reset", item.state.days[0].slots[0].start,
                              item.state.days[-1].slots[-1].end)

    async def async_update(
        self, schedule_id: str, source: str, expected_revision: int,
        changes: list[Any], context: Context, expected_generation: str | None = None,
    ) -> dict[str, Any]:
        """Validate, persist and publish one revision-checked plan update."""
        async with self._lock:
            item, plan, state = await self._async_current(schedule_id)
            if plan.revision != expected_revision or plan.generation != expected_generation:
                raise ServiceValidationError(
                    f"Revision conflict for {schedule_id}: current revision is {plan.revision}"
                )
            try:
                updates = validate_changes(plan, state, source, changes)
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
            now = self.clock()
            await self._async_reconcile_item(item, now)
            if self._stopped:
                raise HomeAssistantError("Operations Schedule is stopped")
            self._schedule_boundary()
            if item.state is None or item.plan is None or not item.snapshot_ready:
                raise HomeAssistantError(f"Schedule {schedule_id} is unavailable")
            if item.plan.revision != expected_revision or item.plan.generation != expected_generation:
                raise ServiceValidationError(
                    f"Revision conflict for {schedule_id}: current revision is {item.plan.revision}"
                )
            if source == "manual" and any(slot.end <= now for _, slot, _ in updates):
                raise ServiceValidationError("Manual updates cannot target completed slots")
            plan, skipped, changed = apply_changes(item.plan, source, updates, now)
            if changed:
                plan = await self._async_commit(item, item.state, plan, changed, source, context)
            result = {"revision": plan.revision, "applied": len(changed), "skipped": skipped}
            if plan.generation is not None:
                result["generation"] = plan.generation
            return result

    async def _async_commit(
        self, item: ScheduleRuntime, previous_state: TimeState, plan: Plan, changed: list[Slot],
        source: str, context: Context | None,
    ) -> Plan:
        """Persist and publish a changed plan while the caller holds the lock."""
        schedule_id = item.config.id
        try:
            await self._async_save(item, plan)
        except PlanStorageError as err:
            self._set_error(item, str(err))
            self._notify(item)
            self._schedule_boundary()
            raise HomeAssistantError(
                f"Schedule {schedule_id} write failed; outcome uncertain; "
                "wait for recovery and reread the snapshot"
            ) from err
        except asyncio.CancelledError:
            self._set_error(item, "Update interrupted; storage outcome uncertain")
            if not self._stopped:
                self._notify(item)
                self._schedule_boundary()
            raise
        if self._stopped:
            item.plan = None
            item.loaded = False
            item.needs_resync = True
            item.state = None
            raise HomeAssistantError(
                f"Schedule {schedule_id} stopped during write; outcome uncertain"
            )
        if not item.snapshot_ready:
            item.plan = None
            item.loaded = False
            item.needs_resync = True
            self._set_error(item, "Snapshot removed during write; outcome uncertain")
            self._notify(item)
            self._schedule_boundary()
            raise HomeAssistantError(
                f"Schedule {schedule_id} snapshot removed during write; outcome uncertain"
            )
        item.plan = plan
        await self._async_reconcile_item(item, self.clock(), publish=False)
        if self._stopped:
            raise HomeAssistantError(
                f"Schedule {schedule_id} stopped after write; reread the snapshot"
            )
        if item.state is None or item.plan is None or not item.snapshot_ready:
            if not item.snapshot_ready:
                self._set_error(item, "Snapshot removed after write")
            self._notify(item)
            self._schedule_boundary()
            raise HomeAssistantError(
                f"Schedule {schedule_id} was saved but could not be refreshed; "
                "wait for recovery and reread the snapshot"
            )
        start = min(slot.start for slot in changed)
        end = max(slot.end for slot in changed)
        if item.plan.revision != plan.revision:
            start = min(start, previous_state.days[0].slots[0].start,
                        item.state.days[0].slots[0].start)
            end = max(end, previous_state.days[-1].slots[-1].end,
                      item.state.days[-1].slots[-1].end)
        reset_during_write = (
            item.plan.config != plan.config or item.plan.time_zone != plan.time_zone
        )
        plan = item.plan
        if not self._publish(item):
            self._schedule_boundary()
            raise HomeAssistantError(
                f"Schedule {schedule_id} was saved but publication failed; "
                "wait for recovery and reread the snapshot"
            )
        item.published_revision = plan.revision
        self._schedule_boundary()
        self._fire_change(
            item, "reconcile" if reset_during_write else source, start, end, context
        )
        _LOGGER.debug("Schedule %s committed revision %s", schedule_id, plan.revision)
        if reset_during_write:
            raise HomeAssistantError(
                f"Schedule {schedule_id} was saved but reset after a configuration "
                "or time-zone change; reread the snapshot"
            )
        return plan

    async def _async_current(self, schedule_id: str) -> tuple[ScheduleRuntime, Plan, TimeState]:
        """Return an up-to-date schedule while the caller holds the lock."""
        if self._stopped:
            raise HomeAssistantError("Operations Schedule is stopped")
        item = self.schedules.get(schedule_id)
        if item is None:
            raise ServiceValidationError(f"Unknown schedule: {schedule_id}")
        await self._async_reconcile_item(item, self.clock())
        if self._stopped:
            raise HomeAssistantError("Operations Schedule is stopped")
        self._schedule_boundary()
        if item.state is None or item.plan is None or not item.snapshot_ready:
            raise HomeAssistantError(f"Schedule {schedule_id} is unavailable")
        return item, item.plan, item.state

    async def _async_load_saved(self, item: ScheduleRuntime) -> None:
        try:
            item.saved = await item.saved_storage.async_load()
        except PlanStorageError as err:
            item.saved = None
            _LOGGER.error("Saved slots of schedule %s are unusable: %s", item.config.id, err)

    async def _async_saved(self, item: ScheduleRuntime) -> dict[int, SavedPlan]:
        """Return the saved slots, retrying a failed read instead of replacing the file."""
        if item.saved is None:
            await self._async_load_saved(item)
        if item.saved is None:
            raise HomeAssistantError(
                f"The saved slots of schedule {item.config.id} cannot be read; see the log"
            )
        return item.saved

    async def async_save_slot(self, schedule_id: str, slot: int) -> None:
        """Save all selections of a schedule in a numbered slot."""
        async with self._lock:
            item, plan, state = await self._async_current(schedule_id)
            saved = {**await self._async_saved(item), slot: capture(plan, state, self.clock())}
            try:
                await item.saved_storage.async_save(saved)
            except PlanStorageError as err:
                item.saved = None
                raise HomeAssistantError(
                    f"Cannot save schedule {schedule_id} to slot {slot}: {err}"
                ) from err
            item.saved = saved
            self._publish(item)

    async def async_load_slot(
        self, schedule_id: str, slot: int, context: Context | None = None
    ) -> None:
        """Replace the running and later selections by those of a numbered slot."""
        async with self._lock:
            item, _, _ = await self._async_current(schedule_id)
            saved = (await self._async_saved(item)).get(slot)
            if saved is None:
                raise ServiceValidationError(f"Slot {slot} of schedule {schedule_id} is empty")
            item, plan, state = await self._async_current(schedule_id)
            try:
                plan, changed = restore(plan, state, saved, self.clock())
            except ValueError as err:
                raise ServiceValidationError(
                    f"Cannot load slot {slot} of schedule {schedule_id}: {err}"
                ) from err
            if changed:
                await self._async_commit(item, state, plan, changed, "manual", context)

    async def async_clear(self, schedule_id: str, context: Context | None = None) -> None:
        """Remove all selections as an ordinary change, without a new generation."""
        async with self._lock:
            item, plan, state = await self._async_current(schedule_id)
            plan, changed = clear(plan, state)
            if changed:
                await self._async_commit(item, state, plan, changed, "manual", context)

    async def _async_save(self, item: ScheduleRuntime, plan: Plan) -> None:
        """Require a reload and successful write after an uncertain failure."""
        write = asyncio.create_task(item.storage.async_save(plan))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            while not write.done():
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    continue
                except PlanStorageError:
                    break
            if not write.cancelled() and (error := write.exception()) is not None:
                _LOGGER.error("Schedule %s interrupted write failed: %s", item.config.id, error)
            item.plan = None
            item.loaded = False
            item.needs_resync = True
            raise
        except PlanStorageError:
            item.plan = None
            item.loaded = False
            item.needs_resync = True
            raise
        item.needs_resync = False

    @callback
    def _schedule_boundary(self) -> None:
        if self._point_unsub is not None:
            self._point_unsub()
            self._point_unsub = None
        ends = [
            item.state.current_slot.end
            for item in self.schedules.values()
            if item.state is not None
        ]
        if ends and self._started and not self._stopped:
            self._point_unsub = async_track_point_in_utc_time(
                self.hass, self._time_changed, min(ends)
            )

    @callback
    def _time_changed(self, _: datetime) -> None:
        self.hass.async_create_task(self.async_reconcile())

    @callback
    def _config_changed(self, _: Event) -> None:
        self.hass.async_create_task(self.async_reconcile())

    @callback
    def _home_assistant_stopping(self, event: Event) -> None:
        # Home Assistant removes a one-time listener before calling it.
        self._stop_unsub = None
        self._stop(event)

    @callback
    def _stop(self, _: Event) -> None:
        self._stopped = True
        for unsubscribe in (
            self._point_unsub, self._interval_unsub, self._config_unsub, self._stop_unsub
        ):
            if unsubscribe is not None:
                unsubscribe()
        self._point_unsub = self._interval_unsub = self._config_unsub = None
        self._stop_unsub = None

    async def async_stop(self) -> None:
        """Stop listeners and wait for any active write before unloading."""
        self._stop(Event(EVENT_HOMEASSISTANT_STOP))
        async with self._lock:
            pass
