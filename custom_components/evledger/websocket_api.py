"""Charging stations around a point, for dashboards such as the Tesla card's map (Claude AI, 2026-10-27; user: "kan
det også vise de her lade steder på kortet … trykke på lade stedet og se prisen").

`evledger/chargers` takes any EV Ledger entity (for the car's ledger), a point and a radius, and answers with the
Superchargers, the operators' own AFIR stations with their prices (afir.py), Open Charge Map's stations (with the
ledger's own key, which never leaves Home Assistant), the places the user named and the zones with a price, each with the
price per kWh the ledger would use there, and how far the AFIR feeds are ("afir": feeds, sites, fetched, loading)."""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .afir import afir
from .const import DOMAIN

MAX_RADIUS_KM = 25


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_chargers)
    websocket_api.async_register_command(hass, ws_history)


@websocket_api.websocket_command({
    vol.Required("type"): "evledger/chargers",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("latitude"): vol.All(vol.Coerce(float), vol.Range(min=-90, max=90)),
    vol.Required("longitude"): vol.All(vol.Coerce(float), vol.Range(min=-180, max=180)),
    vol.Optional("radius_km", default=5.0): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=MAX_RADIUS_KM)),
})
@websocket_api.async_response
async def ws_chargers(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if connection.user and not connection.user.permissions.check_entity(msg["entity_id"], POLICY_READ):
        connection.send_error(msg["id"], "unauthorized", "Unauthorized")
        return
    entry = er.async_get(hass).async_get(msg["entity_id"])
    coordinator = hass.data.get(DOMAIN, {}).get(entry.config_entry_id) if entry else None
    if coordinator is None:
        connection.send_error(msg["id"], "not_found", f"{msg['entity_id']} is not an EV Ledger entity")
        return
    stations = await coordinator.async_stations_around(msg["latitude"], msg["longitude"], msg["radius_km"])
    connection.send_result(msg["id"], {
        "stations": stations, "open_charge_map": bool(coordinator.ocm_api_key), "currency": coordinator.currency,
        "default_price": coordinator.public_default_price(),
        "afir": afir(hass).status(coordinator.afir_credentials),
    })


MAX_HISTORY_ITEMS = 5000


@websocket_api.websocket_command({
    vol.Required("type"): "evledger/history",
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("start"): str,
    vol.Optional("end"): str,
    vol.Optional("limit", default=2000): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_HISTORY_ITEMS)),
})
@callback
def ws_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Every logged charge and trip of the car, newest first, for a dashboard's history view (Claude AI, 2026-12-03; user:
    "en Tesla-side … hvad vi har brugt, og hvornår det er blevet brugt … og alt, hvad der nu er at finde"). The sensors only
    carry the latest 20. `start` / `end` (ISO dates or times) narrow it to a period; `limit` caps each list."""
    if connection.user and not connection.user.permissions.check_entity(msg["entity_id"], POLICY_READ):
        connection.send_error(msg["id"], "unauthorized", "Unauthorized")
        return
    entry = er.async_get(hass).async_get(msg["entity_id"])
    coordinator = hass.data.get(DOMAIN, {}).get(entry.config_entry_id) if entry else None
    if coordinator is None:
        connection.send_error(msg["id"], "not_found", f"{msg['entity_id']} is not an EV Ledger entity")
        return
    start, end, limit = msg.get("start"), msg.get("end"), msg["limit"]

    def keep(item: Any) -> bool:
        when = str(getattr(item, "started_at", "") or "")
        return (not start or when >= start) and (not end or when < end)

    def newest_first(items: list[Any]) -> list[dict[str, Any]]:
        return [item.to_dict() for item in items if keep(item)][:limit]

    charges = newest_first(coordinator.store.charges)
    trips = newest_first(coordinator.store.trips)
    connection.send_result(msg["id"], {
        "charges": charges, "trips": trips, "currency": coordinator.currency,
        "total_charges": coordinator.store.charge_count, "total_trips": coordinator.store.trip_count,
    })
