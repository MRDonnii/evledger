"""A Mercedes-Benz car through MercedesME 2020 (mbapi2020): unique ids are slugify("<vin>_<key>"), the device's
identifier is the VIN and its name the licence plate. Its plug sensor is a number (charge coupler status)."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.evledger.const import (
    CONF_BATTERY_ENTITY,
    CONF_CHARGING_BINARY_ENTITY,
    CONF_DEVICE_TRACKER_ENTITY,
    CONF_LOCKED_ENTITY,
    CONF_OUTSIDE_TEMP_ENTITY,
)
from custom_components.evledger.device_resolve import resolve_tesla_vehicle_entities, same_car

from .test_smart_charge import later, setup, state
from .test_tesla_ble import VIN, register

VIN_LOWER = VIN.lower()


def mercedes(hass: HomeAssistant) -> dr.DeviceEntry:
    return register(hass, "mbapi2020", VIN, "AB12345", (
        ("sensor", f"{VIN_LOWER}_soc", "car_battery"),
        ("sensor", f"{VIN_LOWER}_odometer", "eqa_odometer"),
        ("sensor", f"{VIN_LOWER}_max_soc", "eqa_max_soc_sensor"),
        ("sensor", f"{VIN_LOWER}_chargecoupleracstatus", "eqa_charge_coupler_ac_status"),
        ("sensor", f"{VIN_LOWER}_endofchargetime", "eqa_end_of_charge"),
        ("binary_sensor", f"{VIN_LOWER}_chargingactive", "eqa_charging_active"),
        ("lock", f"{VIN_LOWER}_lock", "eqa_lock"),
        ("device_tracker", f"{VIN_LOWER}_tracker", "eqa_device_tracker"),
        ("number", f"{VIN_LOWER}_max_soc", "eqa_max_soc"),
    ))


def test_roles_resolve(hass: HomeAssistant):
    device = mercedes(hass)
    assert resolve_tesla_vehicle_entities(hass, device.id) == {
        CONF_BATTERY_ENTITY: "sensor.car_battery", "odometer_entity": "sensor.eqa_odometer",
        CONF_DEVICE_TRACKER_ENTITY: "device_tracker.eqa_device_tracker",
        CONF_CHARGING_BINARY_ENTITY: "binary_sensor.eqa_charging_active",
        CONF_LOCKED_ENTITY: "lock.eqa_lock", CONF_OUTSIDE_TEMP_ENTITY: None}


def test_same_car_by_vin_and_name(hass: HomeAssistant):
    car = mercedes(hass)
    other_name = register(hass, "tesla_fleet", VIN, "Another name", (("sensor", "x-battery", "x_battery"),))
    other_car = register(hass, "mbapi2020", "TESTVIN0000000002", "CD67890", (("sensor", "y_soc", "y_soc"),))
    ids = same_car(dr.async_get(hass), car)
    assert other_name.id in ids and other_car.id not in ids


async def test_plug_sensor_and_charge_limit(hass: HomeAssistant, request, freezer):
    mercedes(hass)  # its state-of-charge sensor is "sensor.car_battery", the car of the ledger entry
    hass.states.async_set("sensor.eqa_charge_coupler_ac_status", "2")  # not plugged
    hass.states.async_set("number.eqa_max_soc", "80", {"min": 50, "max": 100, "step": 10})
    calls = []

    async def fake_set(call):
        calls.append((call.data["entity_id"], call.data["value"]))

    await setup(hass, request, charger_state="connected_requesting", cheap_now=False)
    hass.services.async_register("number", "set_value", fake_set)
    plugged = "binary_sensor.bil_plugged_in"
    for number, expected in (("2", "off"), ("1", "on"), ("0", "on"), ("3", "off")):
        hass.states.async_set("sensor.eqa_charge_coupler_ac_status", number)
        await hass.async_block_till_done(wait_background_tasks=True)
        await later(hass, freezer, 1)
        assert state(hass, plugged) == expected, number
    assert "sensor.eqa_charge_coupler_ac_status" in hass.states.get(plugged).attributes["car_sensors"]
    # The plan's target 85 % goes to the Mercedes' maximum SoC number, in its steps of 10 %, up
    target = hass.data["entity_components"]["number"].get_entity("number.bil_target_soc")
    await target.async_set_native_value(85)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [("number.eqa_max_soc", 90.0)]
