"""When the charger actually charged (Claude AI, 2026-12-05): the time its power sensor read above a threshold, for
learning the charging power from the time energy flowed, not from the whole session (which also counts waiting for
the planned start, the breaks between plan periods and the car sitting full on the cable)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

# Above this the charger is charging (W); below it the car waits, sleeps or only keeps itself warm.
ENERGIZED_MIN_W = 1000.0
# How far back periods are kept (a session is closed in the ledger when the cable comes out).
KEEP_DAYS = 14
KEEP_PERIODS = 300

Period = tuple[datetime, datetime]


def _parse(value: Any) -> datetime | None:
    return dt_util.parse_datetime(value) if isinstance(value, str) else None


def _overlap(periods: list[Period], start: datetime, end: datetime) -> float:
    return sum(max(0.0, (min(b, end) - max(a, start)).total_seconds()) for a, b in periods)


class EnergizedTracker:
    """Periods the charger's power was above ENERGIZED_MIN_W, and the "blind" periods we cannot vouch for (the sensor
    had no number, or Home Assistant was down while charging). A session touching a blind period is not measured."""

    def __init__(self) -> None:
        self.since: datetime | None = None  # when tracking began (sessions that started before are not measured)
        self.periods: list[Period] = []
        self.blind: list[Period] = []
        self.open: datetime | None = None  # charging since
        self.blind_open: datetime | None = None  # no reading since
        self._first = True  # the first reading after a start

    # -- readings ---------------------------------------------------------------------------------

    def update(self, now: datetime, watts: float | None) -> bool:
        """A reading of the charger's power (None: no number). True when the periods changed."""
        first, self._first = self._first, False
        if self.since is None:
            self.since = now
        changed = False
        if watts is None:
            if self.open is not None:
                self.periods.append((self.open, now))
                self.open = None
                changed = True
            if self.blind_open is None:
                self.blind_open = now
                changed = True
            return changed
        if self.blind_open is not None:
            self.blind.append((self.blind_open, now))
            self.blind_open = None
            changed = True
        charging = watts > ENERGIZED_MIN_W
        if charging and self.open is None:
            if first:
                # Already charging at the start: it may have begun while Home Assistant was down.
                self.blind.append((now, now))
            self.open = now
            changed = True
        elif not charging and self.open is not None:
            self.periods.append((self.open, now))
            self.open = None
            changed = True
        if changed:
            self._prune(now)
        return changed

    def _prune(self, now: datetime) -> None:
        cutoff = now - timedelta(days=KEEP_DAYS)
        self.periods = [p for p in self.periods if p[1] >= cutoff][-KEEP_PERIODS:]
        self.blind = [p for p in self.blind if p[1] >= cutoff][-KEEP_PERIODS:]

    # -- a session --------------------------------------------------------------------------------

    def hours(self, start: datetime, end: datetime) -> float | None:
        """The hours the charger charged between start and end; None when that cannot be told."""
        if self.since is None or start < self.since:
            return None
        blind = list(self.blind)
        if self.blind_open is not None:
            blind.append((self.blind_open, max(end, self.blind_open)))
        if any(a <= end and b >= start for a, b in blind):
            return None
        periods = list(self.periods)
        if self.open is not None and self.open < end:
            periods.append((self.open, end))
        return _overlap(periods, start, end) / 3600

    # -- kept across a restart --------------------------------------------------------------------

    def as_dict(self) -> dict[str, Any]:
        def pairs(periods: list[Period]) -> list[list[str]]:
            return [[a.isoformat(), b.isoformat()] for a, b in periods]
        return {"since": self.since.isoformat() if self.since else None, "periods": pairs(self.periods),
                "blind": pairs(self.blind), "open": self.open.isoformat() if self.open else None,
                "blind_open": self.blind_open.isoformat() if self.blind_open else None}

    def restore(self, data: Any, now: datetime) -> None:
        """What was kept before a restart. Charging (or no reading) at the stop: blind until the first reading now."""
        if not isinstance(data, dict):
            return

        def pairs(items: Any) -> list[Period]:
            found = []
            for item in items if isinstance(items, list) else []:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    a, b = _parse(item[0]), _parse(item[1])
                    if a and b and a <= b:
                        found.append((a, b))
            return found

        since = _parse(data.get("since"))
        if since is not None and (self.since is None or since < self.since):
            self.since = since
        self.periods = sorted(pairs(data.get("periods")) + self.periods)
        self.blind = sorted(pairs(data.get("blind")) + self.blind)
        # When it stopped charging (or the reading came back) while we were down is unknown.
        unknown = [t for t in (_parse(data.get("open")), _parse(data.get("blind_open"))) if t is not None]
        if unknown:
            self.blind.append((min(unknown), now))
        self._prune(now)
