"""New EMS events should reach automations once per live connection."""

import pytest
import test_integration
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from test_integration import eventually, setup, state

ems = test_integration.ems
pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def notification(number, code="asset_offline"):
    return {
        "id": number,
        "ts_utc_s": 1798761600,
        "severity": "error",
        "category": "asset",
        "event_type": code,
        "asset_id": 12,
        "event_data": {"asset_name": "Grid meter", "token_name": "hidden"},
        "user_id": 4,
    }


async def test_events_in_unchanged_snapshot_and_reconnect(hass, ems):
    received = []

    @callback
    def capture(event):
        received.append(event.data)

    unsub = hass.bus.async_listen("crocowatt_event", capture)
    entry = await setup(hass, ems)
    entity = state(hass, "ems:notification", "event")
    assert entity.attributes["event_type"] is None
    meter = state(hass, "asset:12:import_kwh")
    device_id = er.async_get(hass).async_get(meter.entity_id).device_id
    changes = []

    @callback
    def track(event):
        if event.data["entity_id"] == entity.entity_id and (
            new := event.data["new_state"]
        ):
            changes.append(new.attributes.get("event_type"))

    stop = hass.bus.async_listen("state_changed", track)

    ems.frame["events"] = [
        notification(12),
        notification(12),
        notification(13, "asset_online"),
    ]
    await ems.push()
    await eventually(lambda: len(changes) >= 2)
    assert changes == ["asset_offline", "asset_online"]
    assert [row["event_id"] for row in received] == [12, 13]
    assert received[0] == {
        "config_entry_id": entry.entry_id,
        "event_id": 12,
        "event_type": "asset_offline",
        "device_id": device_id,
        "category": "asset",
        "severity": "error",
        "ts_utc_s": 1798761600,
        "asset_id": 12,
        "event_data": {"asset_name": "Grid meter"},
    }
    assert hass.states.get(meter.entity_id).last_reported == meter.last_reported
    assert hass.states.get(entity.entity_id).attributes["event_id"] == 13
    stop()
    ems.frame["sequence"] = 1
    (ws,) = ems.clients
    await ws.close()
    await eventually(
        lambda: hass.states.get(entity.entity_id).state == STATE_UNAVAILABLE
    )
    await eventually(
        lambda: hass.states.get(entity.entity_id).state != STATE_UNAVAILABLE
    )
    ems.frame["events"] = [None, {"id": 5}, notification(14, "future_event")]
    await ems.push()
    await eventually(
        lambda: (
            hass.states.get(entity.entity_id).attributes.get("event_type") == "other"
        )
    )
    assert [row["event_id"] for row in received] == [12, 13, 14]
    assert received[-1]["event_type"] == "future_event"
    assert (
        hass.states.get(entity.entity_id).attributes["original_event_type"]
        == "future_event"
    )
    unsub()


async def test_first_monitor_snapshot_and_unload(hass, ems):
    ems.frame["events"] = [
        dict(
            notification(8, "optimizer_failed"),
            category="optimizer",
            asset_id=None,
            event_data={},
        )
    ]
    entry = await setup(hass, ems)
    entity = state(hass, "ems:notification", "event")
    assert entity.attributes["event_type"] == "optimizer_failed"
    assert (
        entity.attributes["device_id"]
        == er.async_get(hass).async_get(entity.entity_id).device_id
    )
    hass.bus.async_fire(
        "crocowatt_event",
        {"config_entry_id": "different", "event_type": "asset_updated"},
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity.entity_id).state == entity.state
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.bus.async_listeners().get("crocowatt_event")
