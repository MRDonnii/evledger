"""The optional "Solceller" step of the setup: the form, what is suggested, and its check."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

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
    SOLAR_KEYS,
)
from .solar import DEFAULT_MAX_CURRENT, DEFAULT_PHASES

# Suggested when they exist: a Huawei EMMA / power meter and Huawei batteries, and a few common names.
GRID_CANDIDATES = ("sensor.emma_active_power", "sensor.power_meter_active_power", "sensor.grid_active_power",
                   "sensor.grid_power")
PV_CANDIDATES = ("sensor.emma_pv_output_power", "sensor.inverter_input_power", "sensor.pv_power",
                 "sensor.solar_power")
BATTERY_POWER_CANDIDATES = ("sensor.batteries_charge_discharge_power", "sensor.battery_charge_discharge_power",
                            "sensor.battery_power")
BATTERY_SOC_CANDIDATES = ("sensor.batteries_state_of_capacity", "sensor.battery_state_of_capacity",
                          "sensor.battery_soc")
# Forecast.Solar's day totals.
FORECAST_PREFIXES = ("sensor.energy_production_today_remaining", "sensor.energy_production_tomorrow")
# A charger's own solar mode: Huawei SCharger "Work mode".
GREEN_SELECT_SUFFIX = "_work_mode"
GREEN_OPTIONS = ("green_power_priority", "fast_charging")


def candidates(hass: HomeAssistant) -> dict[str, Any]:
    """What can be suggested on the form from the entities that exist."""
    found: dict[str, Any] = {}

    def first(names) -> str | None:
        return next((name for name in names if hass.states.get(name) is not None), None)

    for key, names in ((CONF_SOLAR_GRID, GRID_CANDIDATES), (CONF_SOLAR_PV, PV_CANDIDATES),
                       (CONF_SOLAR_BATTERY_POWER, BATTERY_POWER_CANDIDATES),
                       (CONF_SOLAR_BATTERY_SOC, BATTERY_SOC_CANDIDATES)):
        if value := first(names):
            found[key] = value
    forecast = []
    for state in hass.states.async_all("sensor"):
        if state.entity_id.startswith(FORECAST_PREFIXES) or "detailedForecast" in state.attributes:
            forecast.append(state.entity_id)
    if forecast:
        found[CONF_SOLAR_FORECAST] = sorted(forecast)
    for state in hass.states.async_all("select"):
        options = state.attributes.get("options") or []
        if state.entity_id.endswith(GREEN_SELECT_SUFFIX) and all(option in options for option in GREEN_OPTIONS):
            found[CONF_SOLAR_GREEN_SELECT] = state.entity_id
            found[CONF_SOLAR_GREEN_OPTION], found[CONF_SOLAR_NORMAL_OPTION] = GREEN_OPTIONS
            break
    # Zaptec: the installation's available current (meant for changing often), else the charger's maximum current.
    registry = er.async_get(hass)
    zaptec = [entry for entry in registry.entities.values() if entry.platform == "zaptec" and entry.domain == "number"
              and not entry.disabled_by]
    for suffix in ("_available_current", "_charger_max_current"):
        if match := [entry.entity_id for entry in zaptec if entry.unique_id.endswith(suffix)]:
            found[CONF_SOLAR_CURRENT] = match[0]
            break
    return found


def solar_schema(hass: HomeAssistant, defaults: dict[str, Any]) -> vol.Schema:
    suggestions = defaults if defaults.get(CONF_SOLAR_GRID) else {**candidates(hass), **defaults}

    def suggested(key: str) -> dict:
        return {"suggested_value": suggestions.get(key)}

    def entity(domain: str, multiple: bool = False):
        return selector.EntitySelector(selector.EntitySelectorConfig(domain=domain, multiple=multiple))

    return vol.Schema({
        vol.Optional(CONF_SOLAR_GRID, description=suggested(CONF_SOLAR_GRID)): entity("sensor"),
        vol.Optional(CONF_SOLAR_GRID_INVERT, default=bool(defaults.get(CONF_SOLAR_GRID_INVERT, False))):
            selector.BooleanSelector(),
        vol.Optional(CONF_SOLAR_PV, description=suggested(CONF_SOLAR_PV)): entity("sensor"),
        vol.Optional(CONF_SOLAR_BATTERY_SOC, description=suggested(CONF_SOLAR_BATTERY_SOC)): entity("sensor"),
        vol.Optional(CONF_SOLAR_BATTERY_POWER, description=suggested(CONF_SOLAR_BATTERY_POWER)): entity("sensor"),
        vol.Optional(CONF_SOLAR_BATTERY_INVERT, default=bool(defaults.get(CONF_SOLAR_BATTERY_INVERT, False))):
            selector.BooleanSelector(),
        vol.Optional(CONF_SOLAR_FORECAST, description=suggested(CONF_SOLAR_FORECAST)): entity("sensor", True),
        vol.Optional(CONF_SOLAR_EXPORT_PRICE, description=suggested(CONF_SOLAR_EXPORT_PRICE)): selector.NumberSelector(
            selector.NumberSelectorConfig(min=0, max=10, step=0.01, mode=selector.NumberSelectorMode.BOX,
                                          unit_of_measurement="kr/kWh")),
        vol.Optional(CONF_SOLAR_CHARGER_POWER, description=suggested(CONF_SOLAR_CHARGER_POWER)): entity("sensor"),
        vol.Optional(CONF_SOLAR_CURRENT, description=suggested(CONF_SOLAR_CURRENT)): entity("number"),
        vol.Optional(CONF_SOLAR_PHASES, default=str(defaults.get(CONF_SOLAR_PHASES, DEFAULT_PHASES))):
            selector.SelectSelector(selector.SelectSelectorConfig(options=["1", "3"], translation_key=CONF_SOLAR_PHASES,
                                                                  mode=selector.SelectSelectorMode.LIST)),
        vol.Optional(CONF_SOLAR_MAX_CURRENT, default=defaults.get(CONF_SOLAR_MAX_CURRENT, DEFAULT_MAX_CURRENT)):
            selector.NumberSelector(selector.NumberSelectorConfig(min=6, max=32, step=1, unit_of_measurement="A",
                                                                  mode=selector.NumberSelectorMode.BOX)),
        vol.Optional(CONF_SOLAR_GREEN, default=bool(defaults.get(CONF_SOLAR_GREEN, False))):
            selector.BooleanSelector(),
        vol.Optional(CONF_SOLAR_GREEN_SELECT, description=suggested(CONF_SOLAR_GREEN_SELECT)): entity("select"),
        vol.Optional(CONF_SOLAR_GREEN_OPTION, description=suggested(CONF_SOLAR_GREEN_OPTION)):
            selector.TextSelector(),
        vol.Optional(CONF_SOLAR_NORMAL_OPTION, description=suggested(CONF_SOLAR_NORMAL_OPTION)):
            selector.TextSelector(),
    })


def validate_solar(hass: HomeAssistant, settings: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not settings.get(CONF_SOLAR_GRID):
        errors[CONF_SOLAR_GRID] = "required_for_solar"
    if settings.get(CONF_SOLAR_GREEN):
        for key in (CONF_SOLAR_GREEN_SELECT, CONF_SOLAR_GREEN_OPTION, CONF_SOLAR_NORMAL_OPTION):
            if not settings.get(key):
                errors[key] = "required_for_green"
        state = hass.states.get(settings.get(CONF_SOLAR_GREEN_SELECT) or "")
        options = state.attributes.get("options") if state else None
        if options:
            for key in (CONF_SOLAR_GREEN_OPTION, CONF_SOLAR_NORMAL_OPTION):
                if settings.get(key) and settings[key] not in options:
                    errors[key] = "option_not_found"
    return errors


def solar_settings(user_input: dict[str, Any]) -> dict[str, Any]:
    """The step's values to keep (empty fields left out)."""
    return {key: value for key, value in user_input.items() if key in SOLAR_KEYS and value not in (None, "", [])}


def without_solar(settings: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in settings.items() if key not in SOLAR_KEYS}
