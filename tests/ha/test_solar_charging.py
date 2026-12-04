"""Solar charging in Home Assistant with the simulated Zaptec charger: "Kun sol" starts and stops on the surplus and
sets the current, the grid sensor's sign can be turned, the charger's own solar mode is only switched, "Sol + billigst"
plans the sun first, and without a grid sensor the solar plans are not offered."""

from datetime import time, timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed, async_mock_service

from custom_components.evledger.const import DOMAIN
from custom_components.evledger.smart import solar_charging as solar_module

from .test_smart_charge import MODE, SWITCH, setup, state

GRID = "sensor.emma_active_power"
CURRENT = "number.zaptec_available_current"
GREEN = "select.scharger_work_mode"


async def step(hass, freezer, seconds=30, times=1):
    for _ in range(times):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


async def solar_setup(hass, request, freezer, grid="-8000", unit="W", extra=None, solar=True, charger_state=None):
    freezer.move_to(dt_util.now().replace(hour=20, minute=5, second=0, microsecond=0))
    hass.states.async_set(GRID, grid, {"unit_of_measurement": unit})
    hass.states.async_set(CURRENT, "16", {"min": 6, "max": 32})
    entry, calls = await setup(hass, request, cheap_now=False, **({"charger_state": charger_state}
                                                                   if charger_state else {}))
    patcher = patch.object(solar_module, "STARTUP_GRACE_SECONDS", 0)
    patcher.start()
    request.addfinalizer(patcher.stop)
    numbers = async_mock_service(hass, "number", "set_value")
    selects = async_mock_service(hass, "select", "select_option")
    smart = {"enabled": True}
    if solar:
        smart |= {"solar_grid_entity": GRID, "solar_current_entity": CURRENT, "solar_phases": "3", **(extra or {})}
    hass.config_entries.async_update_entry(entry, data={**entry.data, "smart_charge": smart})
    await hass.async_block_till_done(wait_background_tasks=True)
    planner = hass.data[DOMAIN][entry.entry_id].smart
    return entry, calls, numbers, selects, planner


def status_attr(hass, key):
    return hass.states.get("sensor.bil_charge_status").attributes.get(key)


async def test_only_solar_starts_after_three_minutes_and_follows_the_surplus(hass: HomeAssistant, request, freezer):
    _, calls, numbers, _, planner = await solar_setup(hass, request, freezer)
    planner.async_set_mode("solar")
    await step(hass, freezer, times=2)
    assert not calls["switch.turn_on"], "not before the surplus has held for 3 minutes"
    assert state(hass, "sensor.bil_charge_status") == "waiting_sun"
    assert status_attr(hass, "solar_reason") == "starting_on_sun"
    await step(hass, freezer, times=6)
    assert calls["switch.turn_on"] == [SWITCH]
    assert [call.data["value"] for call in numbers] == [11], "(8000 - 200) W / (230 V x 3) = 11 A"
    assert state(hass, "sensor.bil_solar_surplus") == "7800"
    hass.states.async_set(MODE, "connected_charging")
    hass.states.async_set(SWITCH, "on")
    hass.states.async_set("sensor.charger_power", "7600", {"unit_of_measurement": "W"})
    hass.states.async_set(GRID, "-1000", {"unit_of_measurement": "W"})  # a cloud: the car takes most of it now
    await step(hass, freezer, seconds=60)
    assert numbers[-1].data["value"] == 12, "(1000 + 7600 - 200) / 690"
    assert int(float(state(hass, "sensor.bil_solar_power_to_the_car"))) == 7600
    assert state(hass, "sensor.bil_charge_status") == "charging"


async def test_only_solar_stops_after_five_minutes_without_surplus(hass: HomeAssistant, request, freezer):
    _, calls, _, _, planner = await solar_setup(hass, request, freezer)
    planner.async_set_mode("solar")
    await step(hass, freezer, times=8)
    hass.states.async_set(MODE, "connected_charging")
    hass.states.async_set(SWITCH, "on")
    hass.states.async_set(GRID, "2500", {"unit_of_measurement": "W"})  # buying power: no surplus
    await step(hass, freezer, times=8)
    assert not calls["switch.turn_off"], "not before 5 minutes"
    assert status_attr(hass, "solar_reason") == "stopping_little_sun"
    await step(hass, freezer, times=3)
    assert calls["switch.turn_off"] == [SWITCH]


async def test_the_grid_sign_can_be_turned(hass: HomeAssistant, request, freezer):
    _, calls, _, _, planner = await solar_setup(hass, request, freezer, grid="8", unit="kW",
                                                extra={"solar_grid_invert": True})
    planner.async_set_mode("solar")
    await step(hass, freezer, times=8)
    assert planner.solar.surplus_w == 7800
    assert calls["switch.turn_on"] == [SWITCH]


async def test_a_grid_sensor_that_does_not_answer_is_no_surplus(hass: HomeAssistant, request, freezer):
    _, calls, _, _, planner = await solar_setup(hass, request, freezer, grid="unavailable")
    planner.async_set_mode("solar")
    await step(hass, freezer, times=12)
    assert not calls["switch.turn_on"]
    assert status_attr(hass, "solar_reason") == "grid_unavailable"
    assert "svarer ikke" in status_attr(hass, "solar_reason_text")


async def test_without_a_grid_sensor_the_solar_plans_are_not_offered(hass: HomeAssistant, request, freezer):
    _, calls, _, _, planner = await solar_setup(hass, request, freezer, solar=False)
    options = hass.states.get("select.bil_charge_mode").attributes["options"]
    assert "solar" not in options and "solar_cheapest" not in options
    planner.async_set_mode("solar")
    await step(hass, freezer)
    assert planner.mode == "smart"
    assert status_attr(hass, "solar_available") is False
    assert hass.states.get("sensor.bil_solar_surplus") is None


async def test_the_chargers_own_solar_mode_is_only_switched(hass: HomeAssistant, request, freezer):
    hass.states.async_set(GREEN, "fast_charging", {"options": ["fast_charging", "green_power_priority"]})
    _, calls, numbers, selects, planner = await solar_setup(hass, request, freezer, grid="500", extra={
        "solar_green_mode": True, "solar_green_select": GREEN, "solar_green_option": "green_power_priority",
        "solar_normal_option": "fast_charging"})
    planner.async_set_mode("solar")
    await step(hass, freezer)
    assert [call.data["option"] for call in selects] == ["green_power_priority"]
    assert calls["switch.turn_on"] == [SWITCH], "the charger starts and stops on the sun itself"
    assert not numbers, "no current from EV Ledger"
    assert status_attr(hass, "solar_reason") == "charger_green_mode"
    hass.states.async_set(GREEN, "green_power_priority", {"options": ["fast_charging", "green_power_priority"]})
    planner.async_set_mode("smart")
    await hass.async_block_till_done()
    assert len(selects) == 1, "at most one change a minute"
    await step(hass, freezer, seconds=40)
    assert [call.data["option"] for call in selects] == ["green_power_priority", "fast_charging"]


async def test_sun_and_cheapest_without_a_forecast_is_the_cheapest_plan(hass: HomeAssistant, request, freezer):
    _, _, _, _, planner = await solar_setup(hass, request, freezer, grid="500")
    planner.async_set_mode("solar_cheapest")
    await step(hass, freezer)
    smart = planner.alternatives["smart"]
    assert planner.schedule.energy_kwh == smart.energy_kwh > 0
    blocks = hass.states.get("sensor.bil_next_charge_start").attributes["blocks"]
    assert blocks and all(block["source"] == "grid" for block in blocks)


async def test_sun_and_cheapest_plans_the_sun_first(hass: HomeAssistant, request, freezer):
    hass.states.async_set("sensor.energy_production_tomorrow", "40", {"unit_of_measurement": "kWh"})
    _, _, _, _, planner = await solar_setup(hass, request, freezer, grid="500", extra={
        "solar_forecast_entities": ["sensor.energy_production_tomorrow"], "solar_phases": "1"})
    planner.async_set_ready_by(time(17, 0))
    planner.async_set_mode("solar_cheapest")
    await step(hass, freezer)
    blocks = hass.states.get("sensor.bil_next_charge_start").attributes["blocks"]
    sun = [block for block in blocks if block["source"] == "solar"]
    assert sun, "the forecast's hours are planned"
    need = (planner.target - 50) * planner.capacity / 100 / planner.settings["efficiency"]
    assert planner.solar.plan.kwh > 0
    assert planner.schedule.energy_kwh + planner.solar.plan.kwh >= need - 0.3, "never short"
    assert planner.schedule.energy_kwh < need - 1, "the grid buys less"
    deadline = planner.deadline
    assert all(dt_util.parse_datetime(block["end"]) <= deadline for block in blocks)


async def test_the_solar_step_in_the_setup(hass: HomeAssistant, request):
    from homeassistant.config_entries import SOURCE_USER
    from homeassistant.data_entry_flow import FlowResultType

    from .test_config_flow import fleet_car, price_device, schema_default

    car, price = fleet_car(hass), price_device(hass)
    hass.states.async_set(GRID, "-1200", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.batteries_charge_discharge_power", "300", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.energy_production_tomorrow", "20", {"unit_of_measurement": "kWh"})
    hass.states.async_set(GREEN, "fast_charging", {"options": ["fast_charging", "green_power_priority"]})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "vehicle_name": "Fleetcar", "currency": "DKK", "vehicle_device_id": car, "spot_price_device_id": price,
        "tesla_model_key": "skip"})
    assert schema_default(result, "solar_setup") is False, "off unless chosen"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"enabled": True, "solar_setup": True})
    assert result["step_id"] == "solar"
    suggested = {str(marker): (marker.description or {}).get("suggested_value")
                 for marker in result["data_schema"].schema}
    assert suggested["solar_grid_entity"] == GRID
    assert suggested["solar_battery_power_entity"] == "sensor.batteries_charge_discharge_power"
    assert suggested["solar_forecast_entities"] == ["sensor.energy_production_tomorrow"]
    assert suggested["solar_green_select"] == GREEN and suggested["solar_green_option"] == "green_power_priority"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"solar_green_mode": True,
                                                                                "solar_green_select": GREEN})
    assert result["errors"] == {"solar_grid_entity": "required_for_solar", "solar_green_option": "required_for_green",
                                "solar_normal_option": "required_for_green"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "solar_grid_entity": GRID, "solar_green_mode": True, "solar_green_select": GREEN,
        "solar_green_option": "green", "solar_normal_option": "fast_charging"})
    assert result["errors"] == {"solar_green_option": "option_not_found"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "solar_grid_entity": GRID, "solar_grid_invert": True, "solar_green_mode": False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    smart = result["data"]["smart_charge"]
    assert smart["solar_grid_entity"] == GRID and smart["solar_grid_invert"] is True and "solar_setup" not in smart
    await hass.async_block_till_done()
    assert "solar_cheapest" in hass.states.get("select.fleetcar_charge_mode").attributes["options"]


async def test_sun_and_cheapest_charges_on_the_surplus_between_the_grid_periods(hass: HomeAssistant, request, freezer):
    _, calls, numbers, _, planner = await solar_setup(hass, request, freezer)
    planner.async_set_mode("solar_cheapest")
    await step(hass, freezer)
    assert not planner.schedule.charge_now and planner.schedule.blocks, "a grid period later tonight"
    await step(hass, freezer, times=7)
    assert calls["switch.turn_on"] == [SWITCH], "the surplus is used meanwhile"
    assert numbers and numbers[-1].data["value"] == 11


async def test_an_on_off_charger_is_only_started_and_stopped(hass: HomeAssistant, request, freezer):
    from .test_switch_charger import CHARGE, PLUG

    freezer.move_to(dt_util.now().replace(hour=20, minute=5, second=0, microsecond=0))
    hass.states.async_set(CHARGE, "off")
    hass.states.async_set(PLUG, "on", {"device_class": "plug"})
    hass.states.async_set(GRID, "-2000", {"unit_of_measurement": "W"})
    entry, calls = await setup(hass, request, charger=False, cheap_now=False)
    numbers = async_mock_service(hass, "number", "set_value")
    hass.config_entries.async_update_entry(entry, data={**entry.data, "smart_charge": {
        "enabled": True, "charger_type": "switch", "charge_switch": CHARGE, "car_plugged_entity": PLUG,
        "solar_grid_entity": GRID, "solar_phases": "1"}})
    await hass.async_block_till_done(wait_background_tasks=True)
    planner = hass.data[DOMAIN][entry.entry_id].smart
    planner.async_set_mode("solar")
    await step(hass, freezer, times=7)
    assert calls["switch.turn_on"] == [CHARGE]
    hass.states.async_set(CHARGE, "on")
    # No power sensor: the car is taken to draw the highest current (16 A, 3.7 kW); buying 3 kW leaves 0.5 kW sun.
    hass.states.async_set(GRID, "3000", {"unit_of_measurement": "W"})
    await step(hass, freezer, times=11)
    assert calls["switch.turn_off"] == [CHARGE]
    assert not numbers
