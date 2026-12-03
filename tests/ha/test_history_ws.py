"""evledger/history: every charge and trip, newest first, with a period filter (Claude AI, 2026-12-03)."""
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .test_smart_charge import DOMAIN, setup


async def test_history_lists_everything_newest_first(hass: HomeAssistant, request, hass_ws_client):
    entry, _ = await setup(hass, request, charger=False)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    for day in range(1, 26):  # more than the 20 the sensors carry
        await hass.services.async_call(DOMAIN, "add_charge", {
            "entry_id": entry.entry_id, "kwh": float(day), "price": day * 2.0,
            "started_at": f"2026-03-{day:02d}T01:00:00", "ended_at": f"2026-03-{day:02d}T03:00:00"}, blocking=True)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    any_entity = er.async_get(hass).async_get_entity_id("number", DOMAIN, f"{entry.entry_id}_public_default_price")
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "evledger/history", "entity_id": any_entity})
    reply = await client.receive_json()
    assert reply["success"], reply
    charges = reply["result"]["charges"]
    assert len(charges) == 25 and reply["result"]["total_charges"] == 25
    assert charges[0]["kwh"] == pytest.approx(25.0) and charges[-1]["kwh"] == pytest.approx(1.0), "newest first"
    await client.send_json({"id": 2, "type": "evledger/history", "entity_id": any_entity,
                            "start": "2026-03-10", "end": "2026-03-12", "limit": 50})
    reply = await client.receive_json()
    assert sorted(c["kwh"] for c in reply["result"]["charges"]) == [10.0, 11.0], "period filter"
    await client.send_json({"id": 3, "type": "evledger/history", "entity_id": "sensor.not_ours"})
    reply = await client.receive_json()
    assert not reply["success"] and reply["error"]["code"] == "not_found"
