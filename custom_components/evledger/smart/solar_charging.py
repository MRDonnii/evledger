"""Solar charging in Home Assistant: reads the grid, the panels, the home battery and the forecast, keeps the
surplus regulator going and sends the charging current or the charger's own solar mode."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.const import SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SOLAR_BATTERY_INVERT,
    CONF_SOLAR_BATTERY_POWER,
    CONF_SOLAR_BATTERY_SOC,
    CONF_SOLAR_CHARGER_POWER,
    CONF_SOLAR_CURRENT,
    CONF_SOLAR_EXPORT_PRICE,
    CONF_SOLAR_FORECAST,
    CONF_SOLAR_GREEN,
    CONF_SOLAR_GREEN_OPTION,
    CONF_SOLAR_GREEN_SELECT,
    CONF_SOLAR_GRID,
    CONF_SOLAR_GRID_INVERT,
    CONF_SOLAR_MAX_CURRENT,
    CONF_SOLAR_NORMAL_OPTION,
    CONF_SOLAR_PHASES,
    CONF_SOLAR_PV,
    STARTUP_GRACE_SECONDS,
)
from .control import ChargerState
from .plan import MODE_MANUAL, MODE_NOW, MODE_SMART, MODE_SOLAR, SOLAR_MODES, Constraint, Schedule, finite
from .solar import (
    CURRENT_EVERY,
    DEFAULT_MAX_CURRENT,
    DEFAULT_PHASES,
    DEFAULT_SOLAR_PRICE,
    MIN_CURRENT,
    REASON_BATTERY_DISCHARGING,
    REASON_CHARGING,
    REASON_GREEN,
    REASON_GRID_BLOCK,
    REASON_NO_GRID_SENSOR,
    REASON_STARTING,
    REASON_STOPPING,
    REASON_TARGET,
    REASON_WAITING,
    VOLTAGE,
    SolarPeriod,
    SolarPlan,
    SolarRegulator,
    Surplus,
    from_sun,
    green_option,
    min_watts,
    periods_from_detailed,
    periods_from_total,
    plan_solar,
    reason_text,
    surplus,
    to_watts,
    usable_slots,
)

_LOGGER = logging.getLogger(__name__)

# "Kun sol" shows the sun's part of the next two days in the plan.
SOLAR_ONLY_HORIZON = timedelta(hours=48)
# The surplus sensors are written again when the surplus moves this much (W), not on every small swing.
REPORT_STEP_W = 100.0


class SolarCharging:
    """The planner's solar part. configured: a grid power sensor is chosen (else the solar plans are not offered)."""

    def __init__(self, planner) -> None:
        self.planner = planner
        self.hass = planner.hass
        self.regulator = SolarRegulator()
        self.surplus_w: float | None = None
        self.to_car_w: float | None = None
        self.pv_w: float | None = None
        self.battery_w: float | None = None
        self.battery_soc: float | None = None
        self.reason: str | None = None
        self.plan = SolarPlan()
        self._raw_reason: str | None = None
        self._reported: tuple | None = None
        self._green_set: str | None = None
        self._green_at: datetime | None = None
        # After a restart the current we lowered is not known: checked once against the highest current.
        self._current_checked = False
        self._solar_used = False

    # -- settings --------------------------------------------------------------------------------

    @property
    def options(self) -> dict:
        return self.planner.options

    @property
    def configured(self) -> bool:
        return bool(self.options.get(CONF_SOLAR_GRID))

    @property
    def green(self) -> bool:
        options = self.options
        return bool(options.get(CONF_SOLAR_GREEN) and options.get(CONF_SOLAR_GREEN_SELECT)
                    and options.get(CONF_SOLAR_GREEN_OPTION) and options.get(CONF_SOLAR_NORMAL_OPTION))

    @property
    def active(self) -> bool:
        return self.configured and self.planner.mode in SOLAR_MODES

    @property
    def phases(self) -> int:
        value = finite(self.options.get(CONF_SOLAR_PHASES))
        return int(value) if value is not None and int(value) in (1, 2, 3) else DEFAULT_PHASES

    def _current_attr(self, key: str) -> float | None:
        entity_id = self.options.get(CONF_SOLAR_CURRENT)
        state = self.hass.states.get(entity_id) if entity_id else None
        return finite(state.attributes.get(key)) if state else None

    @property
    def min_current(self) -> float:
        return max(MIN_CURRENT, self._current_attr("min") or 0.0)

    @property
    def max_current(self) -> float:
        value = finite(self.options.get(CONF_SOLAR_MAX_CURRENT)) or DEFAULT_MAX_CURRENT
        if (top := self._current_attr("max")) is not None:
            value = min(value, top)
        return max(value, self.min_current)

    @property
    def need_w(self) -> float:
        """The surplus needed to start: the minimum current on the phases (one phase when the charger chooses)."""
        return min_watts(1 if self.green else self.phases, self.min_current)

    @property
    def solar_price(self) -> float:
        price = finite(self.options.get(CONF_SOLAR_EXPORT_PRICE))
        return price if price is not None and price >= 0 else DEFAULT_SOLAR_PRICE

    def _watts(self, key: str, invert_key: str | None = None) -> float | None:
        entity_id = self.options.get(key)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        watts = to_watts(state.state, state.attributes.get("unit_of_measurement"))
        if watts is not None and invert_key and self.options.get(invert_key):
            watts = -watts
        return watts

    # -- reading and regulating --------------------------------------------------------------------

    def _charger_w(self) -> float:
        if self.options.get(CONF_SOLAR_CHARGER_POWER):
            watts = self._watts(CONF_SOLAR_CHARGER_POWER)
            # Fail-safe: if a configured charger power sensor is unavailable, do not invent phantom surplus.
            return max(watts, 0.0) if watts is not None else 0.0
        if self.planner.charger_state != ChargerState.CHARGING:
            return 0.0
        # No power sensor configured: what the current set (or the maximum) gives on the phases.
        return (self.regulator.amps or self.max_current) * VOLTAGE * self.phases

    def tick(self, now: datetime) -> bool:
        """Read the surplus and update the regulator. True when the car should now start or stop on the sun."""
        if not self.configured:
            self.reason = REASON_NO_GRID_SENSOR if self.planner.mode in SOLAR_MODES else None
            return False
        grid = self._watts(CONF_SOLAR_GRID, CONF_SOLAR_GRID_INVERT)
        battery_configured = bool(self.options.get(CONF_SOLAR_BATTERY_POWER))
        battery = self._watts(CONF_SOLAR_BATTERY_POWER, CONF_SOLAR_BATTERY_INVERT)
        charger = self._charger_w()
        if battery_configured and battery is None:
            # Fail-safe: do not drain the home battery when its power sensor is unavailable.
            found = Surplus(0.0, REASON_BATTERY_DISCHARGING)
        else:
            found = surplus(grid, charger, battery)
        self.surplus_w = round(found.watts) if grid is not None else None
        self.to_car_w = round(from_sun(grid, charger, battery)) if grid is not None else None
        self.pv_w = self._watts(CONF_SOLAR_PV)
        self.battery_w = battery
        soc_entity = self.options.get(CONF_SOLAR_BATTERY_SOC)
        soc_state = self.hass.states.get(soc_entity) if soc_entity else None
        self.battery_soc = finite(soc_state.state) if soc_state else None
        was = self.regulator.on
        self.regulator.update(found.watts, now, 1 if self.green else self.phases, self.min_current)
        if found.reason:
            self._raw_reason = found.reason
        elif self.regulator.on:
            self._raw_reason = REASON_STOPPING if self.regulator.below_since else REASON_CHARGING
        else:
            self._raw_reason = REASON_STARTING if self.regulator.above_since else REASON_WAITING
        return self.regulator.on != was and self.planner.mode in SOLAR_MODES

    def _grid_block(self) -> bool:
        return self.planner.mode not in (MODE_SOLAR,) and self.planner.schedule.charge_now

    def wants_charge(self, now: datetime) -> bool:
        """In a solar plan outside the grid's periods: should the car charge on the sun now."""
        if not self.configured:
            self.reason = REASON_NO_GRID_SENSOR
            return False
        soc = self.planner._battery_soc()
        target = self.planner.target
        # Respect NMC battery-sparing ceiling before the final top-up window before departure.
        if self.planner.top_up_active:
            top_up_soc = float(self.planner.settings.get("top_up_soc") or target)
            window_h = float(self.planner.settings.get("top_up_window") or 0)
            deadline = self.planner.deadline
            if deadline is None or (deadline - now).total_seconds() > window_h * 3600:
                target = min(target, top_up_soc)
        if soc is not None and soc >= target - 0.5:
            self.reason = REASON_TARGET
            return False
        if self.green:
            self.reason = REASON_GREEN
            select = self.options.get(CONF_SOLAR_GREEN_SELECT)
            wanted = self.options.get(CONF_SOLAR_GREEN_OPTION)
            state = self.hass.states.get(select) if select else None
            if (state is None or state.state != wanted) and self._green_set != wanted:
                # Try switching into solar mode first; if rate-limited or failed, do not start grid charging.
                self._apply_green(now)
                if self._green_set != wanted:
                    return False
            return True  # the charger starts and stops on the surplus itself
        self.reason = self._raw_reason or REASON_WAITING
        return self.regulator.on

    def update_reason(self) -> None:
        """The reason shown when no solar decision was made in this recalculation (another plan, a grid period)."""
        if not self.active:
            self.reason = REASON_NO_GRID_SENSOR if self.planner.mode in SOLAR_MODES else None
        elif self._grid_block():
            self.reason = REASON_GRID_BLOCK

    @property
    def reason_text(self) -> str | None:
        return reason_text(self.reason, self.surplus_w or 0.0, self.need_w, self.to_car_w or 0.0,
                           self.regulator.seconds_left(dt_util.utcnow()))

    def report_due(self) -> bool:
        """The surplus or the reason changed enough to write the sensors again."""
        now = (self.reason, self.regulator.on, self._raw_reason)
        surplus_w = self.surplus_w or 0.0
        last = self._reported
        if last is None or last[0] != now or abs(last[1] - surplus_w) >= REPORT_STEP_W:
            self._reported = (now, surplus_w)
            return True
        return False

    # -- commands ------------------------------------------------------------------------------------

    def apply(self, now: datetime) -> None:
        """Send the charging current (own regulation) or the charger's solar mode (its own regulation)."""
        planner = self.planner
        if not self.configured or (planner._started_at and (dt_util.utcnow() - planner._started_at).total_seconds()
                                   < STARTUP_GRACE_SECONDS):
            return
        if planner.mode == MODE_MANUAL or (not planner.car_present and (planner.mode != MODE_NOW or planner.shared)):
            return
        if self.green:
            self._apply_green(now)
            return
        entity_id = self.options.get(CONF_SOLAR_CURRENT)
        if not entity_id:
            return
        regulating = (self.active and not self._grid_block() and planner.charge_desired
                      and planner.charger_state in (ChargerState.CHARGING, ChargerState.READY, ChargerState.PAUSED))
        prev_amps, prev_at = self.regulator.amps, self.regulator.amps_at
        if regulating:
            self._solar_used = True
            amps = self.regulator.current_change(self.surplus_w or 0.0, now, self.phases, self.min_current,
                                                 self.max_current)
        else:
            amps = self.regulator.restore_change(now, self.max_current)
            if amps is None and not self._current_checked:
                state = self.hass.states.get(entity_id)
                value = finite(state.state) if state else None
                if value is not None:
                    self._current_checked = True
                    if value < self.max_current - 0.5:
                        amps = int(self.max_current)  # still lowered from solar charging before the restart
        if amps is not None:
            _LOGGER.debug("%s: charging current %s A (solar %s)", planner.entry.title, amps, regulating)
            planner.entry.async_create_task(
                self.hass, self._call_current(entity_id, amps, prev_amps, prev_at), "evledger_solar_current")

    async def _call_current(self, entity_id: str, amps: int, prev_amps: int | None, prev_at: datetime | None) -> None:
        if not await self._call("number", "set_value", entity_id, {"value": amps}):
            self.regulator.rollback_amps(prev_amps, prev_at)
            self._current_checked = False

    def _apply_green(self, now: datetime) -> None:
        options = self.options
        select = options[CONF_SOLAR_GREEN_SELECT]
        solar = self.active and not self._grid_block()
        if not solar and self._green_set is None:
            return  # never switched to the solar option: the charger's mode is left as the user set it
        wanted = green_option(solar, options[CONF_SOLAR_GREEN_OPTION], options[CONF_SOLAR_NORMAL_OPTION])
        state = self.hass.states.get(select)
        current = state.state if state else None
        if current == wanted:
            if not solar:
                self._green_set = None
            return
        if self._green_at is not None and now - self._green_at < CURRENT_EVERY:
            return
        prev_set, prev_at = self._green_set, self._green_at
        self._green_set, self._green_at = (wanted if solar else options[CONF_SOLAR_NORMAL_OPTION]), now
        _LOGGER.debug("%s: charger mode %s", self.planner.entry.title, wanted)
        self.planner.entry.async_create_task(
            self.hass, self._call_green(select, wanted, prev_set, prev_at), "evledger_solar_green")

    async def _call_green(self, select: str, wanted: str, prev_set: str | None, prev_at: datetime | None) -> None:
        if not await self._call("select", "select_option", select, {"option": wanted}):
            self._green_set, self._green_at = prev_set, prev_at

    async def _call(self, domain: str, service: str, entity_id: str, data: dict) -> bool:
        try:
            await self.hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)
            return True
        except HomeAssistantError as err:
            _LOGGER.warning("%s.%s on %s failed: %s", domain, service, entity_id, err)
        except Exception:  # noqa: BLE001 – a charger cloud error of any kind: logged, tried again on the next tick
            _LOGGER.warning("%s.%s on %s failed", domain, service, entity_id, exc_info=True)
        return False

    # -- planning ------------------------------------------------------------------------------------

    def forecast(self, now: datetime) -> list[SolarPeriod]:
        """The panels' forecast from the chosen sensors: Solcast's detailed list, or Forecast.Solar's day totals
        ("…today_remaining", "…tomorrow", "…today") spread over the day."""
        periods: dict[datetime, SolarPeriod] = {}
        for entity_id in self.options.get(CONF_SOLAR_FORECAST) or []:
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            found = periods_from_detailed(dict(state.attributes))
            if not found:
                found = self._from_total(entity_id, state, now)
            for period in found:
                periods.setdefault(period.start, period)  # the first sensor counts where two overlap
        return [periods[key] for key in sorted(periods)]

    def _from_total(self, entity_id: str, state, now: datetime) -> list[SolarPeriod]:
        kwh = finite(state.state)
        if kwh is None:
            return []
        unit = str(state.attributes.get("unit_of_measurement") or "kWh")
        kwh = kwh / 1000 if unit == "Wh" else kwh * 1000 if unit == "MWh" else kwh
        name = entity_id.split(".", 1)[-1]
        today = dt_util.as_local(now).date()
        if "tomorrow" in name:
            day, remaining = today + timedelta(days=1), False
        elif "today" in name:
            day, remaining = today, "remaining" in name
        else:
            return []
        sunrise = get_astral_event_date(self.hass, SUN_EVENT_SUNRISE, day)
        sunset = get_astral_event_date(self.hass, SUN_EVENT_SUNSET, day)
        if sunrise is None or sunset is None:
            return []
        return periods_from_total(kwh, sunrise, sunset, now, remaining)

    def _slots(self, now: datetime, until: datetime):
        planner = self.planner
        max_kw = min(planner.settings["charge_power_kw"], self.max_current * VOLTAGE * self.phases / 1000)
        return usable_slots(self.forecast(now), now, until, max_kw, self.need_w / 1000, self.solar_price)

    def schedule(self, now: datetime, soc: float | None, plan_for, timeline) -> Schedule:
        """The plan for a solar mode: "Kun sol" plans nothing from the grid (only the sun's part is shown); "Sol +
        billigst" uses the sun first and buys the rest in the cheapest slots before the ready-by times. Without a
        forecast the rest is all of it (the cheapest plan, with the surplus on top)."""
        planner = self.planner
        capacity, efficiency = planner.capacity, planner.settings["efficiency"]
        if planner.mode == MODE_SOLAR:
            until = now + SOLAR_ONLY_HORIZON
            self.plan = plan_solar(self._slots(now, until), (Constraint(until, planner.target),), soc, capacity,
                                   efficiency)
            return Schedule(target_soc=planner.target)
        constraints = planner.constraints(now, MODE_SMART)
        factor = planner.settings["price_factor"]

        def grid_price(moment: datetime) -> float | None:
            slot = next((slot for slot in timeline if slot.start <= moment < slot.end), None)
            return slot.price * factor if slot else None

        until = max(constraint.deadline for constraint in constraints)
        self.plan = plan_solar(self._slots(now, until), constraints, soc, capacity, efficiency, grid_price)
        return plan_for(MODE_SMART, self.plan.constraints)

    def blocks(self) -> list[dict]:
        """The sun's planned periods for the blocks attribute (one per forecast period, merged when they touch)."""
        merged: list[list] = []
        for slot in self.plan.slots:
            if merged and merged[-1][1] >= slot.start:
                merged[-1][1] = slot.end
                merged[-1][2] += slot.kwh
                merged[-1][3] += slot.kwh * slot.price
            else:
                merged.append([slot.start, slot.end, slot.kwh, slot.kwh * slot.price])
        return [{"start": dt_util.as_utc(start).isoformat(), "end": dt_util.as_utc(end).isoformat(),
                 "kwh": round(kwh, 2), "cost": round(cost, 2), "estimated": True, "source": "solar"}
                for start, end, kwh, cost in merged]

    def attributes(self) -> dict:
        return {
            "solar_available": self.configured,
            "solar_surplus_w": self.surplus_w,
            "solar_to_car_w": self.to_car_w,
            "solar_pv_w": None if self.pv_w is None else round(self.pv_w),
            "solar_home_battery_w": None if self.battery_w is None else round(self.battery_w),
            "solar_home_battery_soc": self.battery_soc,
            "solar_need_w": round(self.need_w) if self.configured else None,
            "solar_charging_current": self.regulator.amps,
            "solar_reason": self.reason,
            "solar_reason_text": self.reason_text,
            "solar_green_mode": self.green,
        }
