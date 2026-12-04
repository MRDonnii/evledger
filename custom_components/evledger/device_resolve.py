"""Resolve a device to its individual EV Ledger role entities.

Lets the config flow offer "pick your car" / "pick your charger" instead of
hunting down individual sensors one at a time. Matching is by entity_id
suffix, since these integrations don't tag entities with a stable "role" —
this is inherently a little fragile against upstream naming changes, which is
why every resolved value still lands in an editable form afterwards rather
than being applied blind.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_BATTERY_ENTITY,
    CONF_CHARGING_BINARY_ENTITY,
    CONF_DEVICE_TRACKER_ENTITY,
    CONF_LOCKED_ENTITY,
    CONF_MONTA_LAST_CHARGE_ENTITY,
    CONF_MONTA_WALLET_ENTITY,
    CONF_ODOMETER_ENTITY,
    CONF_OUTSIDE_TEMP_ENTITY,
    CONF_SPOT_PRICE_ENTITY,
    CONF_ZAPTEC_CHARGING_ENTITY,
    CONF_ZAPTEC_COMPLETED_ENERGY_ENTITY,
    CONF_ZAPTEC_POWER_ENTITY,
    CONF_ZAPTEC_SESSION_ENERGY_ENTITY,
)


def all_devices(device_registry: dr.DeviceRegistry) -> list[dr.DeviceEntry]:
    """Every device in the registry. Iterating the registry's devices gives the entries since Home Assistant 2026.10
    (where using it as a mapping is deprecated) and the device ids before."""
    devices = []
    for item in device_registry.devices:
        device = device_registry.async_get(item) if isinstance(item, str) else item
        if device is not None:
            devices.append(device)
    return devices


def _vin(value) -> str | None:
    """A vehicle identification number (17 letters and digits), else None."""
    return value if isinstance(value, str) and len(value) == 17 and value.isalnum() else None


def same_car(device_registry: dr.DeviceRegistry, car: dr.DeviceEntry) -> list[str]:
    """The ids of the car's devices: its own, those with its name, and the same vehicle under another name (Claude AI,
    2026-10-30: Tesla BLE calls the car "Tesla <the VIN's last 6>"), found by a device identifier or serial number
    that is the car's VIN."""
    devices = all_devices(device_registry)
    name = car.name_by_user or car.name
    named = [device for device in devices
             if device.id == car.id or (name and (device.name_by_user or device.name) == name)]
    vins = {vin for device in named for vin in (*(_vin(item[-1]) for item in device.identifiers),
                                                 _vin(device.serial_number)) if vin}
    ids = [device.id for device in named]
    if vins:
        ids += [device.id for device in devices if device.id not in ids
                and ({_vin(item[-1]) for item in device.identifiers} | {_vin(device.serial_number)}) & vins]
    return ids


def _entities_for_device(hass: HomeAssistant, device_id: str) -> list[er.RegistryEntry]:
    registry = er.async_get(hass)
    return er.async_entries_for_device(registry, device_id, include_disabled_entities=False)


def _first_matching(
    entries: list[er.RegistryEntry], domain: str, suffix: str, exclude: str | None = None
) -> str | None:
    for entry in entries:
        if entry.domain != domain:
            continue
        if not entry.entity_id.endswith(suffix):
            continue
        if exclude and exclude in entry.entity_id:
            continue
        return entry.entity_id
    return None


# The official Tesla integrations (Tesla Fleet, Teslemetry, Tessie) name their entities by the car's name and
# translated labels, but their unique ids end in the Tesla API's field names: "<vin>-charge_state_battery_level".
# (mbapi2020 = "MercedesME 2020", a Mercedes-Benz car: Claude AI, 2026-12-04, found the same way as the Teslas.)
TESLA_INTEGRATIONS = ("tesla_custom", "tesla_fleet", "teslemetry", "tessie", "tesla_ble", "mbapi2020")
TESLA_API_FIELDS = {
    CONF_BATTERY_ENTITY: (("sensor",), "charge_state_battery_level"),
    CONF_ODOMETER_ENTITY: (("sensor",), "vehicle_state_odometer"),
    CONF_DEVICE_TRACKER_ENTITY: (("device_tracker",), "location"),
    CONF_CHARGING_BINARY_ENTITY: (("binary_sensor", "sensor"), "charge_state_charging_state"),
    CONF_LOCKED_ENTITY: (("lock",), "vehicle_state_locked"),
    CONF_OUTSIDE_TEMP_ENTITY: (("sensor",), "climate_state_outside_temp"),
}


# Tesla BLE (the car over local Bluetooth, through an ESPHome Bluetooth proxy) names its unique ids
# "<vin>_<platform>_<key>". Its tracker only says whether the car is within Bluetooth range, with no position, so it
# is no position source.
TESLA_BLE_KEYS = {
    CONF_BATTERY_ENTITY: ("sensor", "_sensor_battery_level"),
    CONF_ODOMETER_ENTITY: ("sensor", "_sensor_odometer"),
    CONF_DEVICE_TRACKER_ENTITY: None,
    CONF_CHARGING_BINARY_ENTITY: ("binary_sensor", "_binary_charging"),
    CONF_LOCKED_ENTITY: ("lock", "_lock_doors"),
    CONF_OUTSIDE_TEMP_ENTITY: ("sensor", "_sensor_outside_temp"),
}


# MercedesME 2020 (mbapi2020) names its unique ids slugify("<vin>_<key>"): "<vin>_soc", "<vin>_odometer",
# "<vin>_chargingactive" (a binary sensor), "<vin>_lock" and "<vin>_tracker" (with the position). The car reports no
# outside temperature of its own (only as an attribute of the odometer).
MBAPI2020_KEYS = {
    CONF_BATTERY_ENTITY: ("sensor", "_soc"),
    CONF_ODOMETER_ENTITY: ("sensor", "_odometer"),
    CONF_DEVICE_TRACKER_ENTITY: ("device_tracker", "_tracker"),
    CONF_CHARGING_BINARY_ENTITY: ("binary_sensor", "_chargingactive"),
    CONF_LOCKED_ENTITY: ("lock", "_lock"),
    CONF_OUTSIDE_TEMP_ENTITY: None,
}


def _by_api_field(entries: list[er.RegistryEntry], domains: tuple[str, ...], field: str) -> str | None:
    """The entity for a Tesla API field; an enabled one before one that is disabled by default."""
    found = [entry for entry in entries
             if entry.domain in domains and (entry.unique_id.endswith(f"-{field}") or entry.unique_id == field)
             and entry.disabled_by in (None, er.RegistryEntryDisabler.INTEGRATION)]
    found.sort(key=lambda entry: entry.disabled_by is not None)
    return found[0].entity_id if found else None


def resolve_tesla_vehicle_entities(hass: HomeAssistant, device_id: str) -> dict[str, str | None]:
    """Guess battery/odometer/tracker/charging/lock/temperature entities for a Tesla device: Tesla Custom's entity
    names, else the official integrations' API fields (Tesla Fleet, Teslemetry, Tessie)."""
    entries = _entities_for_device(hass, device_id)
    custom = {
        CONF_BATTERY_ENTITY: _first_matching(entries, "sensor", "_battery"),
        CONF_ODOMETER_ENTITY: _first_matching(entries, "sensor", "_odometer"),
        CONF_DEVICE_TRACKER_ENTITY: _first_matching(
            entries, "device_tracker", "_location_tracker", exclude="destination"
        ),
        CONF_CHARGING_BINARY_ENTITY: _first_matching(entries, "binary_sensor", "_charging"),
        CONF_LOCKED_ENTITY: _first_matching(entries, "lock", "_doors"),
        CONF_OUTSIDE_TEMP_ENTITY: _first_matching(entries, "sensor", "_temperature_outside"),
    }
    every = er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=True)
    for platform, keys in (("tesla_ble", TESLA_BLE_KEYS), ("mbapi2020", MBAPI2020_KEYS)):
        if any(entry.platform == platform for entry in every):
            return {key: next((entry.entity_id for entry in every if spec and entry.domain == spec[0]
                               and entry.unique_id.endswith(spec[1]) and not entry.disabled_by), None)
                    for key, spec in keys.items()}
    return {key: value or _by_api_field(every, *TESLA_API_FIELDS[key]) for key, value in custom.items()}


def enable_default_disabled(hass: HomeAssistant, entity_ids) -> list[str]:
    """Turn on the chosen entities that their integration disables by default (Tesla Fleet's odometer). Home
    Assistant reloads that integration by itself shortly after, and the entity gets a state."""
    registry = er.async_get(hass)
    enabled = []
    for entity_id in entity_ids:
        entry = registry.async_get(entity_id) if entity_id else None
        if entry is not None and entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
            registry.async_update_entity(entity_id, disabled_by=None)
            enabled.append(entity_id)
    return enabled


def resolve_zaptec_charger_entities(hass: HomeAssistant, device_id: str) -> dict[str, str | None]:
    """Guess power/session-energy/charging/completed-energy entities for a Zaptec device."""
    entries = _entities_for_device(hass, device_id)
    return {
        CONF_ZAPTEC_POWER_ENTITY: _first_matching(entries, "sensor", "_charge_power"),
        CONF_ZAPTEC_SESSION_ENERGY_ENTITY: _first_matching(
            entries, "sensor", "_session_total_charge"
        ),
        CONF_ZAPTEC_COMPLETED_ENERGY_ENTITY: _first_matching(
            entries, "sensor", "_completed_session_energy"
        ),
        CONF_ZAPTEC_CHARGING_ENTITY: (
            _first_matching(entries, "switch", "_charging")
            or _first_matching(entries, "binary_sensor", "_charging")
        ),
    }


def resolve_monta_charger_entities(hass: HomeAssistant, device_id: str) -> dict[str, str | None]:
    """Guess the last-charge entity for a Monta charger device, plus its account's wallet."""
    entries = _entities_for_device(hass, device_id)
    result: dict[str, str | None] = {
        CONF_MONTA_LAST_CHARGE_ENTITY: _first_matching(entries, "sensor", "_last_charge"),
        CONF_MONTA_WALLET_ENTITY: None,
    }

    device_registry = dr.async_get(hass)
    charger_device = device_registry.async_get(device_id)
    if charger_device is None:
        return result

    # The wallet balance lives on a separate sibling "Monta account" device
    # under the same config entry, not on the charger device itself.
    entity_registry = er.async_get(hass)
    for sibling in all_devices(device_registry):
        if sibling.id == device_id:
            continue
        if not (set(sibling.config_entries) & set(charger_device.config_entries)):
            continue
        sibling_entries = er.async_entries_for_device(
            entity_registry, sibling.id, include_disabled_entities=False
        )
        wallet_entity = _first_matching(sibling_entries, "sensor", "_wallet")
        if wallet_entity:
            result[CONF_MONTA_WALLET_ENTITY] = wallet_entity
            break

    return result


def resolve_spot_price_entities(hass: HomeAssistant, device_id: str) -> dict[str, str | None]:
    """Guess the electricity-price entity for a price-sensor device.

    Strømligning devices carry an unambiguous suffix for the VAT-inclusive
    current price. Other price integrations (Nordpool, Energi Data Service,
    ...) don't share a stable naming convention, so this falls through a
    series of looser heuristics, ending with a live-state check for a
    ".../kWh" unit — which catches Nordpool-style entities regardless of
    their entity_id.
    """
    entries = _entities_for_device(hass, device_id)

    stromligning_match = _first_matching(entries, "sensor", "_current_price_vat")
    if stromligning_match:
        return {CONF_SPOT_PRICE_ENTITY: stromligning_match}

    for needle in ("current_price", "spot_price", "spotprice"):
        for entry in entries:
            if entry.domain != "sensor":
                continue
            if needle in entry.entity_id and "ex_vat" not in entry.entity_id:
                return {CONF_SPOT_PRICE_ENTITY: entry.entity_id}

    for entry in entries:
        if entry.domain != "sensor":
            continue
        state = hass.states.get(entry.entity_id)
        unit = (state.attributes.get("unit_of_measurement") if state else None) or ""
        if "/kwh" in unit.lower():
            return {CONF_SPOT_PRICE_ENTITY: entry.entity_id}

    return {CONF_SPOT_PRICE_ENTITY: None}
