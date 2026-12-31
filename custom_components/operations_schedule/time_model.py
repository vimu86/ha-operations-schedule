"""Absolute schedule slots grouped by Home Assistant local calendar days."""

import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .config import ScheduleConfig

_LOCAL_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
_ISO_TIMESTAMP = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}|\d{8}|\d{4}-?W\d{2}(?:-?\d)?)"
    r"[Tt ]\d{2}(?::?\d{2})"
    r"(?::?\d{2}(?:[.,](?P<fraction>\d+))?)?"
    r"(?:Z|[+-](?P<offset_hour>\d{2})(?::?(?P<offset_minute>\d{2}))?)$"
)


@dataclass(frozen=True, slots=True)
class Slot:
    """A half-open interval with a local display label."""

    start: datetime
    end: datetime
    label: str


@dataclass(frozen=True, slots=True)
class Day:
    """All slots belonging to one local calendar day."""

    date: date
    slots: tuple[Slot, ...]


@dataclass(frozen=True, slots=True)
class TimeState:
    """The current horizon and active slot."""

    time_zone: str
    days: tuple[Day, ...]
    current_slot: Slot

    def match(self, timestamp: float | str) -> Slot:
        """Return the exact slot for a supported external timestamp."""
        instant = parse_timestamp(timestamp, ZoneInfo(self.time_zone))
        for day in self.days:
            for slot in day.slots:
                if slot.start == instant:
                    return slot
        raise ValueError("Timestamp is not a slot start in the current horizon")


def _local_candidates(value: datetime, zone: ZoneInfo) -> set[datetime]:
    """Find real UTC instants corresponding to a naive local datetime."""
    candidates = set()
    for fold in (0, 1):
        instant = value.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == value:
            candidates.add(instant)
    return candidates


def parse_timestamp(value: float | str, zone: ZoneInfo) -> datetime:
    """Interpret a supported timestamp as an unambiguous UTC instant."""
    if isinstance(value, bool):
        raise ValueError("Timestamp must not be a boolean")  # noqa: TRY004
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Unix timestamp must be finite")
        try:
            instant = datetime.fromtimestamp(value, UTC)
        except (OverflowError, OSError, ValueError) as err:
            raise ValueError("Unix timestamp is out of range") from err
        if isinstance(value, float) and instant.timestamp() != value:
            raise ValueError("Unix timestamp precision cannot be represented")
        return instant
    if not isinstance(value, str):
        raise ValueError("Timestamp must be Unix seconds or a timestamp string")  # noqa: TRY004
    if _LOCAL_TIMESTAMP.fullmatch(value):
        try:
            local = datetime.strptime(value, "%Y-%m-%d %H:%M")
        except ValueError as err:
            raise ValueError("Invalid local timestamp") from err
        try:
            candidates = _local_candidates(local, zone)
        except OverflowError as err:
            raise ValueError("Local timestamp is out of range") from err
        if not candidates:
            raise ValueError("Local timestamp does not exist in the time zone")
        if len(candidates) != 1:
            raise ValueError("Local timestamp is ambiguous in the time zone")
        return next(iter(candidates))
    match = _ISO_TIMESTAMP.fullmatch(value)
    if not match:
        raise ValueError("Timestamp must include an ISO offset or use local YYYY-MM-DD HH:MM")
    offset_hour = match.group("offset_hour")
    offset_minute = match.group("offset_minute")
    if offset_hour is not None and (
        int(offset_hour) > 23 or (offset_minute is not None and int(offset_minute) > 59)
    ):
        raise ValueError("Invalid offset-bearing ISO timestamp")
    fraction = match.group("fraction")
    if fraction is not None and fraction[6:].strip("0"):
        raise ValueError("ISO timestamp precision cannot be represented")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError) as err:
        raise ValueError("Invalid offset-bearing ISO timestamp") from err


def _day_start(day: date, zone: ZoneInfo) -> datetime:
    """Find the first instant of a local date, including midnight gaps."""
    local_midnight = datetime.combine(day, time.min)
    candidates = _local_candidates(local_midnight, zone)
    if candidates:
        return min(candidates)

    guesses = sorted(
        local_midnight.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        for fold in (0, 1)
    )
    before, after = guesses
    if before.astimezone(zone).date() >= day or after.astimezone(zone).date() != day:
        raise ValueError(f"Local date {day} has no supported start in {zone.key}")
    while after - before > timedelta(seconds=1):
        middle = before + timedelta(seconds=int((after - before).total_seconds()) // 2)
        if middle.astimezone(zone).date() < day:
            before = middle
        else:
            after = middle
    return after


def generate_days(
    first_day: date, count: int, resolution_minutes: int, zone: ZoneInfo
) -> tuple[Day, ...]:
    """Generate whole real-duration slots for each local day."""
    if (
        type(count) is not int
        or not 1 <= count <= 5
        or type(resolution_minutes) is not int
        or resolution_minutes not in (15, 30, 60)
    ):
        raise ValueError("Unsupported horizon or resolution")
    duration = timedelta(minutes=resolution_minutes)
    dates = [first_day + timedelta(days=index) for index in range(count + 1)]
    boundaries = [_day_start(day, zone) for day in dates]
    days = []
    for index, local_day in enumerate(dates[:-1]):
        start, end = boundaries[index : index + 2]
        if end <= start or (end - start) % duration:
            raise ValueError(
                f"Local date {local_day} cannot be divided into "
                f"{resolution_minutes}-minute slots in {zone.key}"
            )
        instants = []
        instant = start
        while instant < end:
            if (
                instant.astimezone(zone).date() != local_day
                or (instant + duration - timedelta(microseconds=1)).astimezone(zone).date()
                != local_day
            ):
                raise ValueError(f"Local date {local_day} is not contiguous in {zone.key}")
            instants.append(instant)
            instant += duration
        labels = [instant.astimezone(zone).strftime("%H:%M") for instant in instants]
        counts = Counter(labels)
        slots = []
        for instant, label in zip(instants, labels, strict=True):
            if counts[label] > 1:
                offset = instant.astimezone(zone).strftime("%z")
                formatted_offset = f"{offset[:3]}:{offset[3:5]}"
                if len(offset) > 5:
                    formatted_offset += f":{offset[5:]}"
                label = f"{label} {formatted_offset}"
            slots.append(Slot(start=instant, end=instant + duration, label=label))
        days.append(Day(date=local_day, slots=tuple(slots)))
    return tuple(days)


class TimeModel:
    """Reconcile a schedule's horizon and current slot against an injected time."""

    def __init__(self, config: ScheduleConfig) -> None:
        self.config = config
        self._key: tuple[date, str] | None = None
        self._days: tuple[Day, ...] = ()

    def reconcile(self, now: datetime, zone: ZoneInfo) -> TimeState:
        """Rebuild the horizon when local date or configured time zone changes."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Current time must include a time zone")
        now = now.astimezone(UTC)
        key = (now.astimezone(zone).date(), zone.key)
        if key != self._key:
            days = generate_days(key[0], self.config.days, self.config.resolution_minutes, zone)
            self._key = key
            self._days = days
        for day in self._days:
            for slot in day.slots:
                if slot.start <= now < slot.end:
                    return TimeState(time_zone=zone.key, days=self._days, current_slot=slot)
        raise ValueError("Current time does not belong to the generated horizon")
