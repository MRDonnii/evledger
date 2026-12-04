"""The battery level estimated between late car readings, and Charge now / Pause held until the car is unplugged."""

import pytest
from homeassistant.core import HomeAssistant, State

from .test_restart import restore
from .test_smart_charge import MODE, SWITCH, car_with_limit, later, setup, state

STATUS = "sensor.bil_charge_status"
SESSION = "sensor.charger_session"
HOLD_SWITCH = "switch.bil_charge_now_stop_holds_until_the_car_is_unplugged"


def attrs(hass) -> dict:
    return hass.states.get(STATUS).attributes


async def choose(hass, option: str) -> None:
    await hass.services.async_call("select", "select_option",
                                   {"entity_id": "select.bil_charge_mode", "option": option}, blocking=True)


async def unplug(hass, freezer) -> None:
    hass.states.async_set(MODE, "disconnected")
    hass.states.async_set(SWITCH, "off")
    await hass.async_block_till_done()
    await later(hass, freezer)


# -- the estimated battery level ----------------------------------------------------------------------------------


async def test_stale_reading_is_moved_forward_by_the_charger_energy(hass: HomeAssistant, request, freezer):
    await setup(hass, request, charger_state="connected_charging")
    assert attrs(hass)["battery_level"] == 50
    assert attrs(hass)["battery_level_estimated"] is False
    hass.states.async_set(SESSION, "2", {"unit_of_measurement": "kWh"})
    await later(hass, freezer, 2)
    assert attrs(hass)["battery_level_estimated"] is False, "a reading under 3 minutes old is used as it is"
    hass.states.async_set(SESSION, "6", {"unit_of_measurement": "kWh"})
    await later(hass, freezer, 3)
    # 6 kWh * 0.9 / 60 kWh = 9 %
    assert attrs(hass)["battery_level"] == pytest.approx(59.0)
    assert attrs(hass)["battery_level_estimated"] is True
    assert attrs(hass)["battery_level_age_minutes"] == pytest.approx(5.0)
    # the plan charges what is left from the estimate: (80 - 59) % of 60 kWh / 0.9 = 14 kWh
    assert float(state(hass, "sensor.bil_planned_charge_energy")) == pytest.approx(14.0, abs=0.1)


async def test_fresh_reading_replaces_the_estimate(hass: HomeAssistant, request, freezer):
    await setup(hass, request, charger_state="connected_charging")
    hass.states.async_set(SESSION, "6", {"unit_of_measurement": "kWh"})
    await later(hass, freezer, 5)
    assert attrs(hass)["battery_level"] == pytest.approx(59.0)
    hass.states.async_set("sensor.car_battery", "57", {"unit_of_measurement": "%"})
    await hass.async_block_till_done()
    assert attrs(hass)["battery_level"] == 57
    assert attrs(hass)["battery_level_estimated"] is False
    assert attrs(hass)["battery_level_age_minutes"] == 0
    # from the new reading on: only the energy after it counts (3 kWh = 4.5 %)
    hass.states.async_set(SESSION, "9", {"unit_of_measurement": "kWh"})
    await later(hass, freezer, 4)
    assert attrs(hass)["battery_level"] == pytest.approx(61.5)


async def test_stale_reading_without_charger_energy_is_not_estimated(hass: HomeAssistant, request, freezer):
    await setup(hass, request, charger_state="connected_charging")
    hass.states.async_set(SESSION, "unavailable")
    await later(hass, freezer, 10)
    assert attrs(hass)["battery_level"] == 50
    assert attrs(hass)["battery_level_estimated"] is False
    assert attrs(hass)["battery_level_age_minutes"] == pytest.approx(10.0)


async def test_estimate_never_passes_the_car_limit(hass: HomeAssistant, request, freezer):
    car_with_limit(hass, 80)
    await setup(hass, request, charger_state="connected_charging", soc="75")
    await choose(hass, "now")
    hass.states.async_set(SESSION, "20", {"unit_of_measurement": "kWh"})
    await later(hass, freezer, 5)
    assert attrs(hass)["battery_level"] == 80, "75 % + 30 % is held at the car's own limit"
    assert attrs(hass)["battery_level_estimated"] is True
    assert hass.data["evledger"][next(iter(hass.data["evledger"]))].smart.car_full


async def test_no_estimate_when_not_charging_or_not_home(hass: HomeAssistant, request, freezer):
    await setup(hass, request, charger_state="connected_finished", cheap_now=False)
    hass.states.async_set(SESSION, "6", {"unit_of_measurement": "kWh"})
    await later(hass, freezer, 5)
    assert attrs(hass)["battery_level_estimated"] is False, "the charger is not charging"
    hass.states.async_set(MODE, "connected_charging")
    hass.states.async_set(SWITCH, "on")
    hass.states.async_set("device_tracker.car", "not_home")
    await later(hass, freezer, 5)
    assert attrs(hass)["battery_level_estimated"] is False, "the car is not at home"


# -- Charge now / Pause held until the car is unplugged -------------------------------------------------------------


async def test_charge_now_holds_until_unplug_and_returns_to_the_plan_before(hass: HomeAssistant, request, freezer):
    await setup(hass, request, cheap_now=False)
    await choose(hass, "price_cap")
    await choose(hass, "now")
    assert attrs(hass)["manual_hold"] == "now"
    assert attrs(hass)["hold_until"] == "unplug"
    assert attrs(hass)["hold_return_mode"] == "price_cap"
    await unplug(hass, freezer)
    assert state(hass, "select.bil_charge_mode") == "price_cap", "the plan from before, not the default plan"
    assert attrs(hass)["manual_hold"] is None
    assert attrs(hass)["hold_until"] is None


async def test_pause_holds_against_a_start_from_the_car(hass: HomeAssistant, request, freezer):
    _, calls = await setup(hass, request, cheap_now=True)
    await choose(hass, "off")
    assert attrs(hass)["manual_hold"] == "off"
    # the car's own charging schedule starts the charger: without the hold this became Charge now after 5 minutes
    hass.states.async_set(MODE, "connected_charging")
    hass.states.async_set(SWITCH, "on")
    await hass.async_block_till_done()
    for _ in range(4):
        await later(hass, freezer, 3)
    assert state(hass, "select.bil_charge_mode") == "off"
    assert attrs(hass)["manual_hold"] == "off"
    assert SWITCH in calls["switch.turn_off"], "the charger is stopped again"
    await unplug(hass, freezer)
    assert state(hass, "select.bil_charge_mode") == "smart"


async def test_user_choice_ends_the_hold_and_the_plan_resumes(hass: HomeAssistant, request, freezer):
    _, calls = await setup(hass, request, cheap_now=False)
    await choose(hass, "now")
    await later(hass, freezer, 1)
    assert SWITCH in calls["switch.turn_on"]
    hass.states.async_set(MODE, "connected_charging")
    hass.states.async_set(SWITCH, "on")
    await later(hass, freezer, 1)
    await choose(hass, "smart")
    await later(hass, freezer, 1)
    assert state(hass, "select.bil_charge_mode") == "smart"
    assert attrs(hass)["manual_hold"] is None
    assert SWITCH in calls["switch.turn_off"], "the plan waits for the cheap hour again"


async def test_switching_the_week_plan_on_ends_the_hold(hass: HomeAssistant, request, freezer):
    await setup(hass, request, cheap_now=False)
    await choose(hass, "off")
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.bil_week_plan"}, blocking=True)
    assert state(hass, "select.bil_charge_mode") == "smart"
    assert attrs(hass)["manual_hold"] is None


async def test_charge_now_hold_ends_when_charged(hass: HomeAssistant, request, freezer):
    await setup(hass, request, cheap_now=False)
    await choose(hass, "fixed")
    await choose(hass, "now")
    hass.states.async_set(MODE, "connected_charging")
    hass.states.async_set(SWITCH, "on")
    await later(hass, freezer, 1)
    hass.states.async_set("sensor.car_battery", "80", {"unit_of_measurement": "%"})
    hass.states.async_set(MODE, "connected_finished")
    hass.states.async_set(SWITCH, "off")
    await hass.async_block_till_done()
    await later(hass, freezer, 3)
    assert state(hass, "select.bil_charge_mode") == "fixed"
    assert attrs(hass)["manual_hold"] is None


async def test_hold_survives_a_restart(hass: HomeAssistant, request, freezer):
    restore(hass, [State("select.bil_charge_mode", "now",
                         {"mode_before_now": "smart", "now_seen_connected": True,
                          "manual_hold": "now", "hold_previous": "price_cap"})])
    _, calls = await setup(hass, request, charger_state="connected_charging", cheap_now=False)
    assert state(hass, "select.bil_charge_mode") == "now"
    assert attrs(hass)["manual_hold"] == "now"
    assert hass.states.get("select.bil_charge_mode").attributes["hold_previous"] == "price_cap"
    assert not calls["switch.turn_off"]
    await unplug(hass, freezer)
    assert state(hass, "select.bil_charge_mode") == "price_cap"


async def test_hold_setting_off_keeps_the_old_way(hass: HomeAssistant, request, freezer):
    await setup(hass, request, cheap_now=False)
    assert state(hass, HOLD_SWITCH) == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": HOLD_SWITCH}, blocking=True)
    await choose(hass, "price_cap")
    await choose(hass, "now")
    assert attrs(hass)["manual_hold"] is None
    await unplug(hass, freezer)
    assert state(hass, "select.bil_charge_mode") == "smart", "back to the default plan as before"
