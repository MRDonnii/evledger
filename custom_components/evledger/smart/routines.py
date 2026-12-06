"""Everyday help around the plan: the message when a charge is done, the evening check (plug-in reminder,
charger offline), the car's climate before the ready-by time, and trips from a calendar."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from ..device_resolve import same_car as same_car_devices
from .const import (
    CALENDAR_LEAD_MINUTES,
    CALENDAR_LOOKAHEAD_HOURS,
    CALENDAR_MARGIN_MINUTES,
    CALENDAR_REFRESH_MINUTES,
    CHARGE_RUN_KEEP_HOURS,
    CHARGER_OFFLINE_ALERT_MINUTES,
    CONF_CAR_CLIMATE,
    CONF_TRIP_CALENDAR,
    CONF_TRIP_KEYWORD,
    LEARN_EFFICIENCY_RANGE,
    LEARN_GAP_SHARE,
    LEARN_LATE_READING_MINUTES,
    LEARN_MIN_HOURS,
    LEARN_MIN_SAMPLES,
    LEARN_MIN_SOC_GAIN,
    LEARN_POWER_RANGE,
    LEARN_POWER_VERSION,
    LEARN_READING_MAX_AGE,
    LEARN_TOP_SOC,
    LEARN_WEIGHT,
    LOW_PRICE_EVERY_HOURS,
    LOW_PRICE_FROM,
    LOW_PRICE_UNTIL,
    MONTH_NAMES,
    MONTHLY_AT,
    MONTHLY_DAYS,
    MORNING_CHECK_MINUTES,
    MORNING_SHORT,
    PLUG_SOON_MINUTES,
    PRECONDITION_OFF_AFTER_MINUTES,
    REMINDER_WINDOW_HOURS,
    SAVED_MONTHS_KEPT,
    SAVING_SHOWN,
    STARTED_NOTE_QUIET_MINUTES,
    STATUS_DONE,
    STOP_FAILED_ALERT_MINUTES,
)
from .control import CONNECTED, Action, ChargerState
from .energized import EnergizedTracker
from .plan import MODE_MANUAL, MODE_NOW, MODE_OFF, finite
from .solar import to_watts

# A phone answer with a name and one number up to this is a price per kWh ("Clever 3,95"), above it the charge's total
PER_KWH_MAX = 15.0

if TYPE_CHECKING:
    from .planner import ChargePlanner

_LOGGER = logging.getLogger(__name__)


@dataclass
class ChargeRun:
    """The home charging sessions since the cable went in, summed for the message when the plan is done
    (a plan in several periods is several sessions in the ledger)."""

    kwh: float = 0.0
    price: float = 0.0
    price_known: bool = True
    sessions: int = 0
    start_soc: float | None = None
    end_soc: float | None = None
    started: datetime | None = None
    ended: datetime | None = None
    # What a kWh would have cost charging right away when the car was plugged in ("Charge now"), for the saving.
    now_price: float | None = None
    noted: datetime | None = None

    @property
    def active(self) -> bool:
        return bool(self.sessions) or self.now_price is not None

    def as_dict(self) -> dict[str, Any]:
        """Kept on the done message switch, so periods that ended before a restart still count."""
        return {"kwh": round(self.kwh, 3), "price": round(self.price, 4), "price_known": self.price_known,
                "sessions": self.sessions, "start_soc": self.start_soc, "end_soc": self.end_soc,
                "started": self.started.isoformat() if self.started else None,
                "ended": self.ended.isoformat() if self.ended else None,
                "now_price": round(self.now_price, 4) if self.now_price is not None else None,
                "noted": self.noted.isoformat() if self.noted else None}

    def saving(self) -> float | None:
        """What the plan saved against charging right away at plug-in (negative: it cost more)."""
        if self.now_price is None or not self.price_known or self.kwh <= 0:
            return None
        return self.kwh * self.now_price - self.price

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChargeRun:
        def when(key: str) -> datetime | None:
            return dt_util.parse_datetime(str(data.get(key) or ""))

        def soc(key: str) -> float | None:
            value = data.get(key)
            return float(value) if isinstance(value, (int, float)) else None

        return cls(kwh=float(data.get("kwh") or 0.0), price=float(data.get("price") or 0.0),
                   price_known=bool(data.get("price_known", True)), sessions=int(data.get("sessions") or 0),
                   start_soc=soc("start_soc"), end_soc=soc("end_soc"), started=when("started"), ended=when("ended"),
                   now_price=soc("now_price"), noted=when("noted"))

    def add(self, charge: Any) -> None:
        self.sessions += 1
        self.kwh += charge.kwh or 0.0
        if charge.price is None:
            self.price_known = False
        else:
            self.price += charge.price
        if self.start_soc is None:
            self.start_soc = charge.start_battery_pct
        if charge.end_battery_pct is not None:
            self.end_soc = charge.end_battery_pct
        started = dt_util.parse_datetime(charge.started_at or "")
        ended = dt_util.parse_datetime(charge.ended_at or "")
        if started and (self.started is None or started < self.started):
            self.started = started
        if ended and (self.ended is None or ended > self.ended):
            self.ended = ended


def done_text(run: ChargeRun, unit: str, soc: float | None) -> str:
    """Energy and price of the whole charge, the battery before and after, and when it charged."""

    def number(value: float, digits: int) -> str:
        return f"{value:.{digits}f}".replace(".", ",")

    lines = []
    energy = f"{number(run.kwh, 1)} kWh"
    if run.price_known and run.kwh > 0:
        lines.append(f"{energy} for {number(run.price, 2)} {unit} ({number(run.price / run.kwh, 2)} {unit}/kWh)")
    elif run.price_known:
        lines.append(f"{energy} for {number(run.price, 2)} {unit}")
    else:
        lines.append(f"{energy} (prisen kendes ikke endnu)")
    end_soc = soc if soc is not None else run.end_soc
    if run.start_soc is not None and end_soc is not None:
        lines.append(f"Batteri {run.start_soc:.0f} % → {end_soc:.0f} %")
    if run.started and run.ended:
        begin, end = dt_util.as_local(run.started), dt_util.as_local(run.ended)
        period = f"{begin.strftime('%H:%M')}–{end.strftime('%H:%M')}"
        if run.sessions > 1:
            period += f" ({run.sessions} perioder)"
        lines.append(period)
    saving = run.saving()
    if saving is not None and saving >= SAVING_SHOWN:
        lines.append(f"Sparet {number(saving, 2)} {unit} i forhold til Lad nu ved tilslutning")
    elif saving is not None and saving <= -SAVING_SHOWN:
        lines.append(f"{number(-saving, 2)} {unit} dyrere end Lad nu ved tilslutning")
    return "\n".join(lines)


def _average(old: float | None, sample: float) -> float:
    """A running average that follows new charges without jumping on one odd one."""
    return sample if old is None else old * (1 - LEARN_WEIGHT) + sample * LEARN_WEIGHT


class Routines:
    def __init__(self, planner: ChargePlanner) -> None:
        self.planner = planner
        self.hass = planner.hass
        self.run = ChargeRun()
        # The day the evening check was made (kept across restarts by the reminder switch).
        self.evening_checked: date | None = None
        self._offline_since: datetime | None = None
        # Charging started: whether it charged at the last look (None until the first one, so a charge already running
        # at start-up is not a new start) and when the last "started" message went out.
        self._was_charging: bool | None = None
        self._started_note: datetime | None = None
        self._offline_alerted = False
        # The charger keeps charging although the plan stopped it: since when, and whether the phones were told.
        self._stuck_since: datetime | None = None
        self._stuck_alerted = False
        # The ready-by (or departure) time the phones were asked to precondition for, and whether they said yes
        # (then the climate was turned on by us, and is turned off again if nobody left).
        self.precondition_goal: datetime | None = None
        self.preconditioned = False
        self._climate_id: list[str] | None = None
        self._calendar_checked: datetime | None = None
        self._calendar_busy = False
        # Calendar events whose trip was cleared by hand: not added again.
        self.dismissed: set[str] = set()
        # Learned from the ledger's charges: charging power and efficiency with how many charges they rest on.
        # power_version: how the power was learned (older values are cleared once, see restore_learned).
        self.learned: dict[str, float] = {"power_version": LEARN_POWER_VERSION}
        # When the charger delivered power (the charging power is learned from that time), kept across a restart.
        self.energized = EnergizedTracker()
        # A charge whose battery level at the end was an old reading: waiting for the next reading for the efficiency.
        self._pending_efficiency: dict[str, Any] | None = None
        # The plan start a "plug in soon" reminder was sent for; the low price message: below now, and when sent.
        self.soon_sent: datetime | None = None
        self._was_below = False
        self.low_sent: datetime | None = None
        # The month the last monthly summary was for, and what the plans saved per month.
        self.summary_sent: str | None = None
        self.saved: dict[str, float] = {}
        # The ready-by time the morning check was made for; the public charges asked about (id: estimated kWh).
        self.morning_for: datetime | None = None
        self.public_asked: dict[str, float | None] = {}
        # Public charges asked "which charger?": their candidate stations, for the answer
        self.operator_asked: dict[str, list[dict]] = {}

    # -- the target was not reached --------------------------------------------------------------

    def morning_check(self, now: datetime) -> None:
        """Shortly after the ready-by time: a message when the car is home on the charger below the level the plan
        aimed for (e.g. Home Assistant or the charger was down in the night)."""
        p = self.planner
        passed, target = p.passed_deadline, p.passed_target
        if not (p.flags["morning_check"] and p.notify.targets) or passed is None or target is None:
            return
        if self.morning_for == passed or not passed <= now < passed + timedelta(minutes=MORNING_CHECK_MINUTES):
            return
        self.morning_for = passed
        soc = p._battery_soc()
        if soc is None or soc >= target - MORNING_SHORT or p.car_home() is False or p.car_plugged() is False:
            return
        text = (f"Bilen nåede ikke målet: {soc:.0f} % af {target:.0f} % kl. {dt_util.as_local(passed):%H:%M}. "
                "Tjek laderen, eller tryk Lad nu.")
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("morning", "målet blev ikke nået", text,
                                                [{"action": f"{p.notify.prefix}NOW", "title": "Lad nu"}]),
            "ev_smart_charge_notify_morning")

    # -- the price of a public charge ------------------------------------------------------------

    @staticmethod
    def _kr(value: float, digits: int = 2) -> str:
        return f"{value:.{digits}f}".replace(".", ",")

    def public_kwh(self, charge: Any) -> float | None:
        """About what a public charge put in: the ledger's estimate (the car's own counter, else the battery's gain)."""
        ledger = self.planner.ledger
        if ledger is not None and hasattr(ledger, "public_kwh_estimate"):
            return ledger.public_kwh_estimate(charge)[0]
        start, end = charge.start_battery_pct, charge.end_battery_pct
        if start is None or end is None or end <= start or self.planner.capacity <= 0:
            return None
        return round((end - start) / 100 * self.planner.capacity / 0.95, 1)

    def ask_public_price(self, charge: Any) -> None:
        """A public charge ended without a price: ask the phones, who answer in the message (kWh and price)."""
        p = self.planner
        if not (p.flags["ask_public_price"] and p.notify.targets) or charge.id in self.public_asked:
            return
        kwh = self.public_kwh(charge)
        self.public_asked[charge.id] = kwh
        started = dt_util.parse_datetime(charge.started_at or "")
        ended = dt_util.parse_datetime(charge.ended_at or "")
        when = (f"{dt_util.as_local(started):%H:%M}–{dt_util.as_local(ended):%H:%M}" if started and ended else "")
        battery = (f", {charge.start_battery_pct:.0f} → {charge.end_battery_pct:.0f} %"
                   if charge.start_battery_pct is not None and charge.end_battery_pct is not None else "")
        estimate = f", ca. {self._kr(kwh, 1)} kWh" if kwh else ""
        source = getattr(charge, "price_source", None)
        name = getattr(charge, "location_name", None)
        place = (f" hos {name}" if getattr(charge, "zone", None) else f" ved {name}") if name else " ude"
        priced = source in ("default", "zone", "operator", "place") and charge.price is not None
        if priced:
            # Already priced (a place's, the zone's, the operator's or the default price): say so; a reply replaces it
            amount = f"{self._kr(charge.kwh, 1)} kWh" if charge.kwh else "Ladningen"
            if charge.price == 0:
                saved = f"{amount} er gemt som gratis. Var den ikke gratis, så skriv prisen"
            else:
                per = charge.price / charge.kwh if charge.kwh else 0
                operator = getattr(charge, "operator", None)
                which = {"zone": "zonens pris", "place": "stedets pris",
                         "operator": f"{operator}s pris" if operator else "operatørens pris"}.get(source,
                                                                                                  "standardprisen")
                saved = (f"Gemt med {which} {self._kr(per)} kr/kWh: {amount} = {self._kr(charge.price)} kr. "
                         "Var prisen en anden, så ret kr/kWh, eller skriv prisen")
            text = f"Bilen har ladet{place} {when}{battery}. {saved} i kr, eller kWh og pris (fx 23,4 82,50)."
        else:
            text = (f"Bilen har ladet{place} {when}{battery}{estimate}. Skriv prisen i kr, eller kWh og pris "
                    "(fx 23,4 82,50).")
        if not getattr(charge, "zone", None) and getattr(charge, "price_source", None) != "place":
            text += " Skriv et navn og prisen pr. kWh (fx Clever 3,95), så husker jeg stedet til næste gang."
        actions = [{"action": f"{p.notify.prefix}PUBLIC_{charge.id}", "title": "Skriv pris",
                    "behavior": "textInput", "textInputButtonTitle": "Gem", "textInputPlaceholder": "82,50"}]
        if priced and charge.kwh:
            # A wrong price per kWh is put right with just the right one (Claude AI, 2026-10-27)
            actions.insert(0, {"action": f"{p.notify.prefix}PUBKWH_{charge.id}", "title": "Ret kr/kWh",
                               "behavior": "textInput", "textInputButtonTitle": "Gem",
                               "textInputPlaceholder": self._kr(charge.price / charge.kwh)})
        lat, lon = getattr(charge, "latitude", None), getattr(charge, "longitude", None)
        near = (lat, lon) if lat is not None and lon is not None else None
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("public_price", "offentlig ladning", text, actions, near=near),
            "ev_smart_charge_notify_public")

    @staticmethod
    def _station_label(station: dict) -> str:
        operator = station.get("operator") or station.get("name") or "Ukendt"
        power = station.get("max_kw")
        return f"{operator} · {round(power)} kW" if isinstance(power, (int, float)) else operator

    def ask_operator(self, charge: Any, candidates: list[dict]) -> None:
        """Several operators where the car started charging and none clearly nearest (Claude AI, 2026-10-27; user:
        "hvis den er i tvivl skal den spørge efter de operatører der er på pladsen så jeg kan vælge den korrekte"): a
        button per station. The answer sets place, operator and power, so the price is right; without one the nearest
        stays."""
        p = self.planner
        if not (p.flags["ask_public_price"] and p.notify.targets) or not candidates or charge.id in self.operator_asked:
            return
        self.operator_asked[charge.id] = candidates
        listed = ", ".join(f"{self._station_label(station)} ({station.get('distance_m')} m)" for station in candidates)
        text = (f"Bilen er begyndt at lade, og der er flere ladere her: {listed}. Hvilken holder du ved? "
                "Uden svar bruger jeg den nærmeste.")
        actions = [{"action": f"{p.notify.prefix}PUBOP_{charge.id}_{index}", "title": self._station_label(station)[:40]}
                   for index, station in enumerate(candidates[:4])]
        near = (charge.latitude, charge.longitude) if charge.latitude is not None else None
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("public_operator", "hvilken lader?", text, actions,
                                                icon="mdi:ev-station", near=near), "ev_smart_charge_notify_operator")

    def answer_operator(self, charge_id: str, index: int) -> None:
        """The station picked on the phone."""
        p = self.planner
        candidates = self.operator_asked.pop(charge_id, None) or []
        if p.ledger is None or not 0 <= index < len(candidates):
            return
        station = candidates[index]

        async def save() -> None:
            charge = await p.ledger.async_choose_station(charge_id, station)
            if charge is None:
                return
            if charge.price is not None and charge.kwh:
                text = (f"Gemt: {charge.location_name}, {self._kr(charge.kwh, 1)} kWh = {self._kr(charge.price)} kr "
                        f"({self._kr(charge.price / charge.kwh)} kr/kWh).")
            else:
                text = f"Noteret: {charge.location_name}. Prisen sættes, når opladningen slutter."
            near = (charge.latitude, charge.longitude) if charge.latitude is not None else None
            await p.notify.async_send_note("public_operator", "lader valgt", text, icon="mdi:ev-station", near=near)

        p.entry.async_create_background_task(self.hass, save(), "ev_smart_charge_operator_saved")

    def answer_public(self, charge_id: str, reply: str) -> None:
        """The phone's answer: a price, or kWh and price; with a name ("Clever 3,95") the place is named, and a single
        number up to PER_KWH_MAX (or followed by "kr/kWh") is then the price per kWh."""
        p = self.planner
        tokens = re.findall(r"-?\d+(?:[.,]\d+)?", reply or "")
        numbers = [finite(token.replace(",", ".")) for token in tokens]
        if any(number is None or number < 0 for number in numbers):
            numbers = []  # a number that cannot be read, or a negative one: the answer makes no sense
        # The name is the words before the first number ("Clever 3,95", "Ionity Vejle 120")
        first = re.search(r"-?\d", reply or "")
        name = " ".join((reply or "")[:first.start()].split()).strip(" ,.-:") if first else ""
        name = name or None
        estimate = self.public_asked.get(charge_id)
        if estimate is None and p.ledger is not None and (stored := p.ledger.store.get_charge(charge_id)) is not None:
            # The question's estimate is gone after a restart: the charge's kWh, else the ledger's estimate again
            estimate = stored.kwh or (p.ledger.public_kwh_estimate(stored)[0]
                                      if hasattr(p.ledger, "public_kwh_estimate") else None)
        kwh = numbers[0] if len(numbers) >= 2 else estimate
        price = numbers[1] if len(numbers) >= 2 else (numbers[0] if numbers else None)
        per_kwh = len(numbers) == 1 and price is not None and (
            "kwh" in (reply or "").lower() or (name is not None and price <= PER_KWH_MAX))
        if per_kwh and kwh:
            price = round(price * kwh, 2)
        if price is None or kwh is None or p.ledger is None or not 0 < kwh <= 300 or price > 100_000:
            text = "Prisen kunne ikke læses. Skriv kWh og pris, fx 23,4 82,50."
            p.entry.async_create_background_task(
                self.hass, p.notify.async_send_note("public_price", "offentlig ladning", text),
                "ev_smart_charge_notify_public")
            return

        async def save() -> None:
            await p.ledger.async_log_public_charge(kwh, price, name, charge_id=charge_id)
            per = f" ({self._kr(price / kwh)} kr/kWh)" if kwh else ""
            await p.notify.async_send_note("public_price", "offentlig ladning gemt",
                                           f"Gemt: {self._kr(kwh, 1)} kWh for {self._kr(price)} kr{per}.")

        self.public_asked.pop(charge_id, None)
        p.entry.async_create_background_task(self.hass, save(), "ev_smart_charge_public_saved")

    def answer_per_kwh(self, charge_id: str, reply: str) -> None:
        """The phone's right price per kWh for a charge priced by itself ("3,95", or with a name, "Clever 3,95", the
        place is named and remembered)."""
        p = self.planner
        first = re.search(r"-?\d+(?:[.,]\d+)?", reply or "")
        per_kwh = finite(first.group(0).replace(",", ".")) if first else None
        name = " ".join((reply or "")[:first.start()].split()).strip(" ,.-:") if first else ""
        if per_kwh is None or not 0 <= per_kwh <= 100 or p.ledger is None:
            p.entry.async_create_background_task(
                self.hass, p.notify.async_send_note("public_price", "offentlig ladning",
                                                    "Prisen kunne ikke læses. Skriv prisen pr. kWh, fx 3,95."),
                "ev_smart_charge_notify_public")
            return

        async def save() -> None:
            changes: dict[str, Any] = {"price_per_kwh": per_kwh}
            stored = p.ledger.store.get_charge(charge_id)
            if name and stored is not None and stored.latitude is not None and stored.longitude is not None:
                changes.update(location_name=name, remember="place")
            try:
                charge = await p.ledger.async_update_charge(charge_id, changes)
            except ValueError:
                await p.notify.async_send_note("public_price", "offentlig ladning",
                                               "Ladningen kunne ikke rettes (den mangler kWh). Skriv kWh og pris.")
                return
            await p.notify.async_send_note(
                "public_price", "offentlig ladning rettet",
                f"Rettet: {self._kr(charge.kwh, 1)} kWh × {self._kr(per_kwh)} kr/kWh = {self._kr(charge.price)} kr.")

        self.public_asked.pop(charge_id, None)
        p.entry.async_create_background_task(self.hass, save(), "ev_smart_charge_public_saved")

    # -- the charge is done ---------------------------------------------------------------------

    def charge_finished(self, charge: Any) -> None:
        """A home charging session ended in the ledger (with its kWh and price)."""
        before = self.run.end_soc if self.run.sessions else None  # the level the plug-in's last period ended at
        self.run.add(charge)
        self.learn(charge, before)
        self.planner.async_recalculate()

    def note_plan(self, now: datetime) -> None:
        """At the first plan after a plug-in: what a kWh costs charging right away, for the saving in the done
        message."""
        p = self.planner
        if self.run.now_price is not None or p.charger_state not in CONNECTED or not p.car_present:
            return
        plan = p.alternatives.get(MODE_NOW)
        energy = sum(slot.kwh for slot in plan.slots) if plan is not None else 0.0
        if energy > 0:
            factor = p.settings["price_factor"]
            self.run.now_price = sum(slot.kwh * slot.price * factor for slot in plan.slots) / energy
            self.run.noted = now

    # -- learning the charging power and efficiency ---------------------------------------------

    def charger_power(self, now: datetime, state: Any) -> None:
        """A reading of the charger's power sensor (a state, or None when the sensor is gone)."""
        watts = None
        if state is not None and state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            watts = to_watts(state.state, state.attributes.get("unit_of_measurement"))
        self.energized.update(now, watts)

    def restore_learned(self, learned: Any, energized: Any = None) -> None:
        """What was learned before a restart. Power learned the old way (from the whole session, also the time the
        car waited or paused, so too low) is cleared once and learned again; the efficiency is kept."""
        if isinstance(learned, dict):
            self.learned = {key: value for key, value in learned.items()
                            if isinstance(value, (int, float)) and not isinstance(value, bool)}
        if int(self.learned.get("power_version") or 0) < LEARN_POWER_VERSION:
            self.learned.pop("power_kw", None)
            self.learned.pop("power_samples", None)
            self.learned["power_version"] = LEARN_POWER_VERSION
        self.energized.restore(energized, dt_util.utcnow())
        self.apply_learned()

    def _session_power(self, charge: Any, started: datetime, ended: datetime) -> float | None:
        """The charging power of a session: its kWh over the time the charger delivered power. Without a power
        sensor the whole session, but only when its average does not show waits or breaks."""
        p = self.planner
        entity = p.charger_power_entity
        if entity and self.hass.states.get(entity) is not None:
            hours = self.energized.hours(started, ended)
            if hours is None or hours < LEARN_MIN_HOURS:
                return None  # not measured all through (a restart, no reading) or too short
            return charge.kwh / hours
        hours = (ended - started).total_seconds() / 3600
        if hours < LEARN_MIN_HOURS:
            return None
        power = charge.kwh / hours
        known = (self.learned.get("power_kw") if int(self.learned.get("power_samples") or 0) > 0
                 else p.settings.get("charge_power_kw"))
        if known and power < LEARN_GAP_SHARE * float(known):
            return None  # the car waited or paused during the session: its average is not the charging power
        return power

    def learn(self, charge: Any, before: float | None = None) -> None:
        """Learn the charging power and the efficiency (energy into the battery per kWh from the charger) from the
        ledger's home charges, and plan with them once a couple of charges agree."""
        p = self.planner
        started = dt_util.parse_datetime(charge.started_at or "")
        ended = dt_util.parse_datetime(charge.ended_at or "")
        if not (started and ended and charge.kwh and charge.kwh > 0):
            return
        begin, end = charge.start_battery_pct, charge.end_battery_pct
        learned = self.learned
        # The power from charges below the top, where cars charge slower, and not throttled by solar regulation.
        solar_throttled = bool(getattr(getattr(p, "solar", None), "_solar_used", False))
        if (end is None or end <= LEARN_TOP_SOC) and not solar_throttled:
            power = self._session_power(charge, started, ended)
            if power is not None and LEARN_POWER_RANGE[0] <= power <= LEARN_POWER_RANGE[1]:
                learned["power_kw"] = _average(learned.get("power_kw"), power)
                learned["power_samples"] = int(learned.get("power_samples") or 0) + 1
                learned["power_version"] = LEARN_POWER_VERSION
        # The efficiency from charges that raised the battery level by enough to measure it. The level at the end
        # must be a fresh reading: cloud readings can be up to an hour old while charging, which made the efficiency
        # too low. Else the next reading after the end is used (while the car is still home and not charging).
        self._pending_efficiency = None
        if begin is not None and before is not None and begin < before - 0.5:
            # The level at the start is below where the plug-in's last period ended: an old reading (the car slept
            # between the periods), which made the efficiency too high.
            begin = None
        if begin is not None and end is not None:
            _soc, at = p._reading()
            if at is not None and (ended - at).total_seconds() > LEARN_READING_MAX_AGE:
                self._pending_efficiency = {"begin": begin, "kwh": charge.kwh, "ended": ended, "at": at}
            else:
                self._learn_efficiency(begin, end, charge.kwh)
        self.apply_learned()

    def late_reading(self, now: datetime) -> None:
        """The battery level for a charge that ended on an old reading: the first newer reading."""
        pending = self._pending_efficiency
        if pending is None:
            return
        p = self.planner
        if now - pending["ended"] > timedelta(minutes=LEARN_LATE_READING_MINUTES) or p.car_home() is False:
            self._pending_efficiency = None  # no new reading in time, or the car drove off
            return
        soc, at = p._reading()
        if soc is None or at is None or at <= pending["at"] or at < pending["ended"]:
            return
        self._pending_efficiency = None
        if p.charging_now():
            return  # charging again: the reading has more energy in it
        self._learn_efficiency(pending["begin"], soc, pending["kwh"])
        self.apply_learned()

    def _learn_efficiency(self, begin: float, end: float, kwh: float) -> None:
        p = self.planner
        if end - begin < LEARN_MIN_SOC_GAIN or p.capacity <= 0:
            return
        efficiency = (end - begin) / 100 * p.capacity / kwh
        if LEARN_EFFICIENCY_RANGE[0] <= efficiency <= LEARN_EFFICIENCY_RANGE[1]:
            self.learned["efficiency"] = _average(self.learned.get("efficiency"), efficiency)
            self.learned["efficiency_samples"] = int(self.learned.get("efficiency_samples") or 0) + 1

    def apply_learned(self) -> None:
        """Plan with the learned power and efficiency (when learning is on and enough charges agree)."""
        p = self.planner
        if not p.flags["learn"]:
            return
        learned = self.learned
        if int(learned.get("power_samples") or 0) >= LEARN_MIN_SAMPLES and learned.get("power_kw"):
            p.settings["charge_power_kw"] = round(float(learned["power_kw"]), 1)
        if int(learned.get("efficiency_samples") or 0) >= LEARN_MIN_SAMPLES and learned.get("efficiency"):
            p.settings["efficiency"] = round(float(learned["efficiency"]), 2)

    # -- the monthly summary --------------------------------------------------------------------

    def add_saving(self, run: ChargeRun) -> None:
        saving = run.saving()
        if saving is None or run.ended is None:
            return
        month = dt_util.as_local(run.ended).strftime("%Y-%m")
        self.saved[month] = round(self.saved.get(month, 0.0) + saving, 2)
        for old in sorted(self.saved)[:-SAVED_MONTHS_KEPT]:
            del self.saved[old]

    def monthly(self, now: datetime) -> None:
        """On the first of the month (from 09:00): last month's home charging on the phones, once."""
        p = self.planner
        if not (p.flags["monthly_summary"] and p.notify.targets) or now.day > MONTHLY_DAYS or now.time() < MONTHLY_AT:
            return
        previous = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        if self.summary_sent == previous:
            return
        self.summary_sent = previous
        p.entry.async_create_background_task(
            self.hass, self.async_send_month(previous), "ev_smart_charge_notify_month")

    def month_text(self, month: str) -> str | None:
        """Home charges (kWh, price, price per kWh), the saving from the plans and the public charges of a month."""
        p = self.planner
        unit = p.price_unit or "kr"

        def number(value: float, digits: int) -> str:
            return f"{value:.{digits}f}".replace(".", ",")

        def in_month(charge) -> bool:
            when = dt_util.parse_datetime(charge.ended_at or charge.started_at or "")
            return when is not None and dt_util.as_local(when).strftime("%Y-%m") == month

        charges = [charge for charge in p.charges() if in_month(charge) and charge.ended_at]
        home = [charge for charge in charges if charge.location_kind == "home"]
        public = [charge for charge in charges if charge.location_kind != "home"]
        if not charges:
            return None
        lines = []
        if home:
            kwh = sum(charge.kwh or 0 for charge in home)
            priced = [charge for charge in home if charge.price is not None]
            price = sum(charge.price for charge in priced)
            line = f"Hjemme: {len(home)} ladninger · {number(kwh, 1)} kWh · {number(price, 2)} {unit}"
            priced_kwh = sum(charge.kwh or 0 for charge in priced)
            if priced_kwh > 0:
                line += f" ({number(price / priced_kwh, 2)} {unit}/kWh)"
            lines.append(line)
            if len(priced) < len(home):
                lines.append(f"Uden pris: {len(home) - len(priced)}")
        if (saved := self.saved.get(month)) is not None and abs(saved) >= SAVING_SHOWN:
            lines.append(f"Sparet med ladeplanerne: {number(saved, 2)} {unit}" if saved > 0
                         else f"Ladeplanerne kostede {number(-saved, 2)} {unit} mere end Lad nu")
        if public:
            kwh = sum(charge.kwh or 0 for charge in public)
            price = sum(charge.price or 0 for charge in public)
            lines.append(f"Ude: {len(public)} ladninger · {number(kwh, 1)} kWh · {number(price, 2)} {unit}")
        return "\n".join(lines)

    async def async_send_month(self, month: str, so_far: bool = False) -> None:
        p = self.planner
        text = self.month_text(month)
        if text is None:
            text = "Ingen ladninger."
        year, number = (int(part) for part in month.split("-"))
        name = f"{MONTH_NAMES[number - 1]} {year}" + (" indtil nu" if so_far else "")
        await p.notify.async_send_note("month", f"månedsoversigt {name}", text)

    def new_plug(self) -> None:
        self.run = ChargeRun()

    def restore_run(self, data: Any) -> None:
        """The charge saved before a restart (or a reload of the settings); a run that ended long ago is dropped."""
        if self.run.active or not isinstance(data, dict):
            return
        run = ChargeRun.from_dict(data)
        last = run.ended or run.noted
        if run.active and last and dt_util.utcnow() - last < timedelta(hours=CHARGE_RUN_KEEP_HOURS):
            self.run = run

    def check_done(self, now: datetime) -> None:
        """Send the whole charge once the plan is done (or the cable is out) and the last session is closed."""
        p = self.planner
        run = self.run
        if not run.sessions or p.open_charge():
            return
        # Out for longer than a charger reboot or a lost connection takes.
        unplugged = p.unplugged(now)
        if p.status != STATUS_DONE and not unplugged:
            return
        self.run = ChargeRun()
        self.add_saving(run)
        if not (p.flags["notify_done"] and p.notify.targets):
            return
        title = "opladning færdig" if p.status == STATUS_DONE else "opladning slut"
        text = done_text(run, p.price_unit or "kr", p._battery_soc())
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("done", title, text), "ev_smart_charge_notify_done")

    # -- charging started -----------------------------------------------------------------------

    def check_started(self, now: datetime) -> None:
        """Tell the phones when the charger starts charging this car: plan, expected end, price and target. A short
        stop and start (the car pausing, a charger reboot) does not send it again within half an hour, and the next
        period of a split plan not at all."""
        p = self.planner
        charging = p.charging_now(now) and p.car_present
        was, self._was_charging = self._was_charging, charging
        if not charging or was is not False:
            return
        if self._started_note is not None and now - self._started_note < timedelta(minutes=STARTED_NOTE_QUIET_MINUTES):
            return
        if self.run.sessions:
            # A later period of the same plan (a plan split into several pauses between them): the phones were told
            # when it began, not again for every period (2026-10-15: five periods in one night).
            return
        self._started_note = now
        if not (p.flags["notify_start"] and p.notify.targets):
            return
        text = p.notify.start_text(p, now)
        actions = [{"action": f"{p.notify.prefix}OFF", "title": "Pause"}]
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("start", "ladning startet", text, actions),
            "ev_smart_charge_notify_start")

    # -- charger offline ------------------------------------------------------------------------

    def check_offline(self, now: datetime) -> None:
        """Tell the phones when the charger has been offline for a while (its integration lost its login, the charger or
        its network is down) while the plan wants to charge – or, before the plan's next period, while the car says it
        is plugged in, so there is time to do something about it before the night."""
        p = self.planner
        ahead = next((block for block in p.schedule.blocks if block.end > now), None)
        waiting = p.car_plugged() is True and ahead is not None and p.mode not in (MODE_OFF, MODE_MANUAL)
        if p.backend is None or p.charger_state != ChargerState.UNKNOWN or not (p.charge_desired or waiting):
            self._offline_since = None
            if p.charger_state != ChargerState.UNKNOWN:
                self._offline_alerted = False
            return
        self._offline_since = self._offline_since or now
        if (self._offline_alerted or now - self._offline_since < timedelta(minutes=CHARGER_OFFLINE_ALERT_MINUTES)
                or not (p.info_enabled and p.notify.targets)):
            return
        self._offline_alerted = True
        text = ("Laderen er offline, og opladningen skulle være i gang. Den startes, så snart laderen svarer igen."
                if p.charge_desired else
                f"Laderen er offline. Bilen er sat til, men kan ikke lade efter planen (næste periode "
                f"{p.notify.when(ahead.start)}), før laderen svarer igen. Tjek laderen og dens netværk.")
        p.entry.async_create_background_task(self.hass, p.notify.async_send_alert(text),
                                             "ev_smart_charge_notify_offline")

    def check_outage(self, now: datetime) -> None:
        """After Home Assistant was away while a planned period should have started: once the charger and the prices are
        back, tell the phones what the new plan reaches by the ready-by time (it catches up at once)."""
        p = self.planner
        if p.outage is None or p.backend is None or p.charger_state == ChargerState.UNKNOWN or not p.slot_count:
            return
        away_from, away_until = p.outage
        p.outage = None
        if p.car_plugged() is not True or not (p.notify.targets and p.info_enabled):
            return
        schedule = p.schedule
        target = schedule.target_soc or p.target
        when = f" {p.notify.when(p.deadline)}" if p.deadline else ""
        if schedule.shortfall_kwh >= 0.5:
            soc = p._battery_soc() or p.last_soc or 0.0
            reach = max(target - schedule.shortfall_kwh * p.settings["efficiency"] / p.capacity * 100, soc)
            result = f"bilen når ca. {reach:.0f} % af målet {target:.0f} %{when}"
        else:
            result = f"bilen når stadig {target:.0f} %{when}"
        text = (f"Home Assistant var nede {p.notify.when(away_from)}–{dt_util.as_local(away_until).strftime('%H:%M')}, "
                f"mens bilen skulle lade. Planen er lagt om med det samme: {result}.")
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("outage", "Home Assistant var nede", text, icon="mdi:server-off"),
            "ev_smart_charge_notify_outage")

    def check_stop(self, now: datetime) -> None:
        """Tell the phones once when the charger keeps charging although the plan stopped it (the stop does not take:
        the charger's cloud refuses it, the integration fails) – the car would otherwise charge through the pause at
        the dear price without anyone knowing."""
        p = self.planner
        c = p.controller
        # (Counted from the first stop: an old "charging" just after it lasts a minute, far below the alert time. A full
        # car – 100 % or its own charge limit – cannot charge on, so a "charging" then is nothing to wake anyone for: on
        # 18 Oct 2026 Zaptec's cloud said "charging" for 6.8 minutes after the stop of a car at 100 %.)
        stuck = (p.backend is not None and not p.charge_desired and p.charger_state == ChargerState.CHARGING
                 and p.car_present and not p.car_full
                 and c.last_command == Action.STOP and c.manual_since is None and p.mode not in (MODE_MANUAL, MODE_NOW))
        if not stuck:
            self._stuck_since = None
            if p.charger_state != ChargerState.CHARGING:
                self._stuck_alerted = False
            return
        self._stuck_since = self._stuck_since or now
        if (self._stuck_alerted or now - self._stuck_since < timedelta(minutes=STOP_FAILED_ALERT_MINUTES)
                or not (p.info_enabled and p.notify.targets)):
            return
        self._stuck_alerted = True
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_alert(
                "Laderen lader sig ikke stoppe: bilen lader stadig, selvom planen holder pause. Der prøves igen; "
                "tjek laderen, hvis det fortsætter."),
            "ev_smart_charge_notify_stop_failed")

    # -- the evening check ----------------------------------------------------------------------

    def evening(self, now: datetime) -> None:
        """Once a day at the reminder time: remind to plug in, and warn when the charger is offline."""
        p = self.planner
        at = datetime.combine(now.date(), p.times["reminder_time"], tzinfo=now.tzinfo)
        if self.evening_checked == now.date() or not at <= now < at + timedelta(hours=REMINDER_WINDOW_HOURS):
            return
        if p.notify.in_night() and now - at > timedelta(minutes=15):
            return  # a late catch-up (after a restart) waits for tomorrow rather than waking anyone
        if not p.notify.targets:
            return
        if p._battery_soc() is None and p.last_soc is None and not p._inputs_waited(now):
            return  # just started: wait for the car (the window is long enough)
        self.evening_checked = now.date()
        for key, title, text in (("reminder", "sæt bilen til", self.reminder_text(now)),
                                 ("offline", "laderen er offline", self.offline_text())):
            if text:
                p.entry.async_create_background_task(
                    self.hass, p.notify.async_send_note(key, title, text), f"ev_smart_charge_notify_{key}")
        p.notify_listeners()

    def plug_soon(self, now: datetime) -> None:
        """Half an hour before the plan's cheapest start, while the car is home without the cable and low: a reminder
        to plug in (once per start)."""
        p = self.planner
        block = p.schedule.next_block(now)
        if (block is None or block.start <= now or block.start - now > timedelta(minutes=PLUG_SOON_MINUTES)
                or self.soon_sent == block.start or not (p.flags["plug_reminder"] and p.notify.targets)):
            return
        if p.notify.in_night():
            return  # never at night: a night start is covered by the evening reminder
        if p.car_home() is False or p.car_plugged() is not False:
            return
        soc = p._battery_soc()
        soc = soc if soc is not None else p.last_soc
        trip_need = p.trip_target_soc if p.trip_active else None
        if soc is None or (soc >= p.settings["reminder_soc"] and (trip_need is None or soc >= trip_need)):
            return
        self.soon_sent = block.start
        p.notify_listeners()  # kept on the reminder switch, so a restart does not send it again
        cost = p.schedule.cost
        price = f" ({p.notify.money(p, cost)} for {p.schedule.energy_kwh:.1f} kWh)".replace(".", ",") if cost else ""
        text = (f"Billigste ladning starter {p.notify.when(block.start)}{price}. Batteriet er på {soc:.0f} %; "
                "sæt kablet i, så lader den efter planen.")
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("plug_soon", "sæt bilen til", text), "ev_smart_charge_notify_plug_soon")

    def low_price(self, now: datetime) -> None:
        """When the price drops below the chosen level in the daytime and the car is home without the cable and not
        full: a message with Charge now (at most every few hours)."""
        p = self.planner
        slot = next((item for item in p.timeline if item.start <= now < item.end and not item.estimated), None)
        price = slot.price * p.settings["price_factor"] if slot else None
        below = price is not None and price < p.settings["low_price"]
        was_below, self._was_below = self._was_below, below
        if not below or was_below or not (p.flags["low_price_alert"] and p.notify.targets):
            return
        if not LOW_PRICE_FROM <= now.time() < LOW_PRICE_UNTIL:
            return
        if self.low_sent and now - self.low_sent < timedelta(hours=LOW_PRICE_EVERY_HOURS):
            return
        if p.car_home() is False or p.car_plugged() is True or p.car_full:
            return
        soc = p._battery_soc()
        if soc is not None and soc >= p.target - 5:
            return
        self.low_sent = now
        unit = p.price_unit or "kr"
        def kr(value: float) -> str:
            return f"{value:.2f}".replace(".", ",")

        text = (f"Strømmen er billig nu: {kr(price)} {unit}/kWh (under {kr(p.settings['low_price'])})."
                + (f" Batteriet er på {soc:.0f} %." if soc is not None else "") + " Sæt bilen til og tryk Lad nu.")
        actions = [{"action": f"{p.notify.prefix}NOW", "title": "Lad nu"}]
        p.entry.async_create_background_task(
            self.hass, p.notify.async_send_note("low_price", "strømmen er billig", text, actions),
            "ev_smart_charge_notify_low_price")

    def reminder_text(self, now: datetime) -> str | None:
        p = self.planner
        if not p.flags["plug_reminder"] or p.car_home() is False or p.car_plugged() is not False:
            return None
        soc = p._battery_soc()
        soc = soc if soc is not None else p.last_soc
        if soc is None:
            return None
        trip_need = p.trip_target_soc if p.trip_active else None
        if soc >= p.settings["reminder_soc"] and (trip_need is None or soc >= trip_need):
            return None
        goal = p.goal_time(now)
        by = f" inden {p.notify.when(goal)}" if goal else ""
        why = f"turen kræver {min(trip_need, 100):.0f} %" if trip_need is not None and soc < trip_need else None
        text = f"Bilen er ikke sat til, og batteriet er på {soc:.0f} %"
        text += f" ({why})" if why else ""
        return f"{text}. Sæt kablet i, så lader den billigst{by}."

    def offline_text(self) -> str | None:
        p = self.planner
        if p.backend is None or p.charger_state != ChargerState.UNKNOWN or p.mode in (MODE_OFF, MODE_MANUAL):
            return None
        if p.car_plugged() is False:
            return None  # the car's own plug sensor says it is not plugged in: nothing waits
        return ("Laderen er offline. Bilen kan ikke lade efter planen, før laderen svarer igen. "
                "Tjek laderen og dens netværk.")

    # -- the car's climate before the ready-by time -----------------------------------------------

    def climate_entities(self) -> list[str]:
        """The car's climate entities in order: the one chosen in the setup, else those on this car only – the battery
        sensor's device or another device of the same car – Tesla BLE first (the car over local Bluetooth: at home, no
        cloud), then one that can send commands through Tesla's cloud (Tesla Fleet, Teslemetry, Tessie), Tesla Custom
        last."""
        if chosen := self.planner.options.get(CONF_CAR_CLIMATE):
            return [chosen]
        if self._climate_id is None:
            found: list = []
            registry = er.async_get(self.hass)
            devices = dr.async_get(self.hass)
            battery = registry.async_get(self.planner.battery_entity)
            car = devices.async_get(battery.device_id) if battery is not None and battery.device_id else None
            if car is not None:
                same_car = same_car_devices(devices, car)
                found = [other for device_id in same_car for other in er.async_entries_for_device(registry, device_id)
                         if other.domain == "climate" and not other.disabled_by and "overheat" not in other.unique_id]
                order = ("tesla_ble", "tesla_fleet", "teslemetry", "tessie")
                found.sort(key=lambda other: order.index(other.platform) if other.platform in order else len(order))
            self._climate_id = [other.entity_id for other in found]
        return list(self._climate_id)

    def _climate_ways(self) -> list[str]:
        """Where a climate command goes, in order: the reachable ones (Tesla BLE is unavailable out of Bluetooth
        range, so away from home the cloud integration is first); the first one when none is."""
        ids = self.climate_entities()
        reachable = [entity_id for entity_id in ids
                     if (state := self.hass.states.get(entity_id)) is not None and state.state != STATE_UNAVAILABLE]
        return reachable or ids[:1]

    def climate_entity(self) -> str | None:
        """The car's climate entity now: at home over Bluetooth (Tesla BLE) when it reaches the car, else the cloud."""
        ways = self._climate_ways()
        return ways[0] if ways else None

    def precondition(self, now: datetime) -> None:
        """Before the ready-by (or departure) time the phones are asked whether to warm the car; the climate is only
        turned on after an answer (every control of the car is confirmed), never on its own."""
        p = self.planner
        climate = self.climate_entity()
        if climate is None:
            return
        goal = self.precondition_goal
        if goal is not None and now >= goal + timedelta(minutes=PRECONDITION_OFF_AFTER_MINUTES):
            self.precondition_goal = None
            state = self.hass.states.get(climate)
            # Still plugged in at home: nobody left, so the car does not keep the cabin warm for nothing.
            if (self.preconditioned and state is not None
                    and state.state not in (STATE_OFF, STATE_UNAVAILABLE, STATE_UNKNOWN)
                    and p.car_plugged() and p.car_home() is not False):
                self._climate("turn_off", climate)
            self.preconditioned = False
        target = p.goal_time(now)
        if not p.flags["precondition"] or target is None or self.precondition_goal == target:
            return
        start = target - timedelta(minutes=p.settings["precondition_minutes"])
        if start <= now < target and p.car_home() is not False and p.notify.targets:
            self.precondition_goal = target
            self.preconditioned = False
            p.entry.async_create_background_task(
                self.hass, p.notify.async_send_precondition(target), "ev_smart_charge_precondition")

    def answer_precondition(self, yes: bool) -> None:
        """The phone's answer: warm the car now (only before the time it was asked for)."""
        goal = self.precondition_goal
        if not yes or goal is None or dt_util.now() >= goal or (climate := self.climate_entity()) is None:
            return
        self.preconditioned = True
        self._climate("turn_on", climate)

    def _climate(self, service: str, entity_id: str) -> None:
        """Send a climate command; when it fails (Bluetooth lost the car, the cloud is down) the next way is tried."""
        ways = self._climate_ways()
        ways = ways[ways.index(entity_id):] if entity_id in ways else [entity_id]
        _LOGGER.info("%s: climate.%s on %s", self.planner.entry.title, service, ways[0])

        async def call() -> None:
            for way in ways:
                try:
                    await self.hass.services.async_call("climate", service, {"entity_id": way}, blocking=True)
                    return
                except Exception as err:  # noqa: BLE001 – a car that does not answer
                    _LOGGER.warning("climate.%s on %s failed: %s", service, way, err or type(err).__name__)

        self.planner.entry.async_create_background_task(self.hass, call(), "ev_smart_charge_climate")

    # -- trips from a calendar ------------------------------------------------------------------

    def calendar_due(self, now: datetime) -> bool:
        return (bool(self.planner.options.get(CONF_TRIP_CALENDAR)) and not self._calendar_busy
                and (self._calendar_checked is None
                     or now - self._calendar_checked >= timedelta(minutes=CALENDAR_REFRESH_MINUTES)))

    async def async_calendar(self, now: datetime) -> None:
        """Read the next events and make the first matching one the temporary plan."""
        calendar = self.planner.options.get(CONF_TRIP_CALENDAR)
        self._calendar_checked = now
        self._calendar_busy = True
        try:
            response = await self.hass.services.async_call(
                "calendar", "get_events",
                {"entity_id": calendar, "start_date_time": now.isoformat(),
                 "end_date_time": (now + timedelta(hours=CALENDAR_LOOKAHEAD_HOURS)).isoformat()},
                blocking=True, return_response=True)
        except Exception as err:  # noqa: BLE001 – a calendar that times out or is gone
            _LOGGER.warning("Reading the calendar %s failed: %s", calendar, err or type(err).__name__)
            return
        finally:
            self._calendar_busy = False
        found = response.get(calendar) if isinstance(response, dict) else None
        events = found.get("events") if isinstance(found, dict) else None
        events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
        self.planner.async_calendar_trip(self.pick(events, now))

    def pick(self, events: list[dict], now: datetime) -> dict | None:
        """The first event with the keyword in its title (or, without a keyword, with a location) that is not
        so close that the car should already have left."""
        keyword = str(self.planner.options.get(CONF_TRIP_KEYWORD) or "").strip().lower()
        found = []
        for event in events:
            start = dt_util.parse_datetime(str(event.get("start") or ""))
            if start is None or start.tzinfo is None:
                continue  # all-day events have no time to be ready by
            summary = str(event.get("summary") or "").strip()
            location = str(event.get("location") or "").strip()
            if keyword:
                if keyword not in summary.lower() and keyword not in str(event.get("description") or "").lower():
                    continue
            elif not location:
                continue
            key = f"{start.isoformat()}|{summary}"
            if key in self.dismissed or start - timedelta(minutes=CALENDAR_MARGIN_MINUTES) <= now:
                continue
            found.append({"key": key, "start": start, "summary": summary, "location": location})
        return min(found, key=lambda event: event["start"]) if found else None

    @staticmethod
    def departure(start: datetime, duration_min: float | None) -> datetime:
        """Leave so the car is there at the event's start: the drive time and a margin, or a fixed lead."""
        lead = duration_min + CALENDAR_MARGIN_MINUTES if duration_min else CALENDAR_LEAD_MINUTES
        return (start - timedelta(minutes=lead)).replace(second=0, microsecond=0)
