"""Learning the charging power from the time the charger delivered power, not the whole session (the car waits for
the planned start, pauses between periods and sits full on the cable), and the efficiency from a fresh battery level
(Claude AI, 2026-12-05)."""

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from custom_components.evledger.smart.energized import EnergizedTracker

from .test_restart import restore
from .test_routines import session
from .test_smart_charge import later, setup

LEARN = "switch.bil_learn_charging_power_and_efficiency"
POWER = "sensor.charger_power"


async def power(hass: HomeAssistant, freezer, watts: float, minutes: float) -> None:
    """The charger's power for a while."""
    hass.states.async_set(POWER, str(watts), {"unit_of_measurement": "W"})
    await hass.async_block_till_done()
    await later(hass, freezer, minutes)


def finished(planner, start, kwh: float, soc: tuple[float, float]) -> None:
    minutes = (dt_util.now() - start).total_seconds() / 60
    planner.routines.charge_finished(session(kwh, 2.0, start, round(minutes), soc))


async def test_a_wait_before_charging_is_not_counted(hass: HomeAssistant, request, freezer):
    entry, _ = await setup(hass, request)
    planner = entry.runtime_data
    for _ in range(2):
        start = dt_util.now()
        await power(hass, freezer, 0, 180)  # waiting three hours for the planned start
        await power(hass, freezer, 10600, 120)  # 10.6 kW for two hours
        await power(hass, freezer, 0, 1)
        finished(planner, start, 21.2, (40, 75))
    learned = planner.routines.learned
    assert learned["power_kw"] == pytest.approx(10.6, abs=0.01) and learned["power_samples"] == 2
    assert planner.settings["charge_power_kw"] == 10.6, "the planning power (the Ladeeffekt number) follows"


async def test_breaks_between_periods_are_not_counted(hass: HomeAssistant, request, freezer):
    entry, _ = await setup(hass, request)
    planner = entry.runtime_data
    start = dt_util.now()
    for _ in range(3):
        await power(hass, freezer, 11000, 60)
        await power(hass, freezer, 0, 75)  # a break in the plan
    finished(planner, start, 33.0, (20, 75))
    assert planner.routines.learned["power_kw"] == pytest.approx(11.0, abs=0.01)


async def test_without_a_power_sensor_a_session_with_breaks_is_skipped(hass: HomeAssistant, request):
    entry, _ = await setup(hass, request, charger=False)
    planner = entry.runtime_data
    start = dt_util.now() - timedelta(hours=10)
    # 21.2 kWh over five hours (a three hour wait): 4.2 kW is far below the 11 kW known, not a charging power.
    planner.routines.charge_finished(session(21.2, 2.0, start, 300, (40, 75)))
    assert "power_kw" not in planner.routines.learned
    # Without breaks the session's average is used.
    planner.routines.charge_finished(session(21.2, 2.0, start + timedelta(hours=6), 120, (40, 75)))
    assert planner.routines.learned["power_kw"] == pytest.approx(10.6)


async def test_a_charge_into_the_top_is_ignored(hass: HomeAssistant, request, freezer):
    entry, _ = await setup(hass, request)
    planner = entry.runtime_data
    start = dt_util.now()
    await power(hass, freezer, 4000, 60)  # the car slows down near full
    await power(hass, freezer, 0, 1)
    finished(planner, start, 4.0, (88, 96))
    assert "power_kw" not in planner.routines.learned


async def test_a_session_over_a_restart_or_without_readings_is_not_measured(hass: HomeAssistant, request, freezer):
    entry, _ = await setup(hass, request)
    planner = entry.runtime_data
    # Charging when the tracking began: it may have started while Home Assistant was down.
    start = dt_util.now() - timedelta(hours=1)
    await power(hass, freezer, 0, 1)
    tracker = planner.routines.energized
    assert tracker.hours(start, dt_util.now()) is None, "began before the tracking"
    # The sensor had no number in the middle of the session.
    start = dt_util.now()
    await power(hass, freezer, 10000, 30)
    hass.states.async_set(POWER, "unavailable")
    await later(hass, freezer, 30)
    await power(hass, freezer, 0, 1)
    finished(planner, start, 10.0, (40, 60))
    assert "power_kw" not in planner.routines.learned


def test_the_tracker_across_a_restart():
    now = dt_util.utcnow()
    tracker = EnergizedTracker()
    tracker.update(now - timedelta(hours=5), 0)
    tracker.update(now - timedelta(hours=4), 11000)
    tracker.update(now - timedelta(hours=3), 0)
    tracker.update(now - timedelta(hours=2), 11000)  # charging when Home Assistant stopped
    kept = tracker.as_dict()
    restarted = EnergizedTracker()
    restarted.restore(kept, now)
    restarted.update(now, 0)
    assert restarted.hours(now - timedelta(hours=4, minutes=30), now - timedelta(hours=2, minutes=30)) == 1.0
    assert restarted.hours(now - timedelta(hours=2, minutes=30), now) is None, "when it stopped is unknown"


async def test_old_learned_power_is_cleared_once(hass: HomeAssistant, request):
    old = {"power_kw": 8.34, "power_samples": 29, "efficiency": 0.86, "efficiency_samples": 20}
    restore(hass, [State(LEARN, "on", {"learned": old})], numbers={"number.bil_charging_power": 8.3})
    entry, _ = await setup(hass, request)
    planner = entry.runtime_data
    learned = planner.routines.learned
    assert "power_kw" not in learned and "power_samples" not in learned
    assert learned["efficiency"] == 0.86 and learned["efficiency_samples"] == 20, "the efficiency is kept"
    assert learned["power_version"] == 2
    assert planner.settings["efficiency"] == 0.86
    assert planner.settings["charge_power_kw"] == 8.3, "not set from the old value; kept until learned again"
    # Already cleared (the new version is kept): learned the new way, so kept.
    planner.routines.restore_learned({**old, "power_kw": 10.6, "power_samples": 3, "power_version": 2})
    assert planner.routines.learned["power_kw"] == 10.6 and planner.settings["charge_power_kw"] == 10.6


async def test_the_efficiency_waits_for_a_fresh_battery_level(hass: HomeAssistant, request, freezer):
    entry, _ = await setup(hass, request, soc="40")
    planner = entry.runtime_data
    start = dt_util.now()
    await later(hass, freezer, 120)  # the car's reading is now two hours old (a late cloud reading)
    # The ledger closes the charge on the old reading (the car says 60 %, it really reached 70 %).
    finished(planner, start, 20.0, (40, 60))
    assert "efficiency" not in planner.routines.learned, "not on an old reading"
    hass.states.async_set("sensor.car_battery", "70", {"unit_of_measurement": "%"})
    await later(hass, freezer, 1)
    # 30 % of 60 kWh from 20 kWh.
    assert planner.routines.learned["efficiency"] == pytest.approx(0.9)


def test_the_saving_compares_the_same_energy():
    from types import SimpleNamespace as Plan

    from custom_components.evledger.smart.phone import plan_saving

    now = Plan(cost=9.07, energy_kwh=8.33)
    # A short window charges 5.5 kWh for 7.97 kr: dearer per kWh than now, so no saving (was "spar 1,10 kr").
    assert plan_saving(now, Plan(cost=7.97, energy_kwh=5.5)) < 0
    assert plan_saving(now, Plan(cost=6.0, energy_kwh=8.33)) == pytest.approx(3.07)
    assert plan_saving(Plan(cost=0, energy_kwh=0), Plan(cost=1.0, energy_kwh=1.0)) == 0.0


async def test_an_old_level_at_the_start_of_a_later_period_is_not_used(hass: HomeAssistant, request):
    entry, _ = await setup(hass, request, charger=False)
    planner = entry.runtime_data
    start = dt_util.now() - timedelta(hours=6)
    planner.routines.charge_finished(session(10.0, 2.0, start, 60, (50, 65)))  # 0.9
    # The second period starts on a reading from before the first one ended (55 %, the car slept): 0.94 not learned.
    planner.routines.charge_finished(session(16.0, 2.0, start + timedelta(hours=2), 60, (55, 80)))
    assert planner.routines.learned["efficiency_samples"] == 1
    assert planner.routines.learned["efficiency"] == pytest.approx(0.9)
