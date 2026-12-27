"""Optional end-to-end check with the Crocowatt debug binary and test drivers."""

import asyncio
import os
from pathlib import Path

import pytest
import pytest_socket
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.crocowatt.const import DOMAIN

APP = os.environ.get("CROCOWATT_APP")


@pytest.fixture
def running_app(tmp_path, monkeypatch):
    """Build a throwaway site with the EMS test drivers and a viewer token."""
    pytest_socket.enable_socket()
    pytest_socket.socket_allow_hosts(["127.0.0.1"])
    app = Path(APP).resolve()
    build = app / "build-debug"
    binary = build / "ems"
    migrations = app / "migrations"
    monkeypatch.syspath_prepend(str(app / "tests" / "rest"))
    from stream_test import admin_session, install, request, server

    drivers = {
        "optimized_grid_test": (
            build / "libems_optimized_grid_plugin.so",
            "grid_meter",
            "Optimized grid test",
        ),
        "powerflow_inverter_test": (
            build / "libems_powerflow_inverter_plugin.so",
            "inverter",
            "Powerflow inverter test",
        ),
        "optimized_charger_test": (
            build / "libems_optimized_charger_plugin.so",
            "charger",
            "Optimized charger test",
        ),
    }

    install(tmp_path, drivers)
    with server(binary, migrations, tmp_path) as (port, _):
        admin = admin_session(port)
        request(port, "PUT", "/api/plugins/safe-mode", {"enabled": False}, admin)
        for driver in drivers:
            request(
                port, "PUT", f"/api/plugins/{driver}/enabled", {"enabled": True}, admin
            )
        token, _ = request(
            port,
            "POST",
            "/api/api-tokens",
            {"name": "HA", "role": "viewer"},
            admin,
            201,
        )
    with server(binary, migrations, tmp_path) as (port, _):
        yield port, admin, token, drivers, request


@pytest.mark.skipif(not APP, reason="Set CROCOWATT_APP to the EMS source checkout")
async def test_backend(hass, enable_custom_integrations, tmp_path, running_app):
    """Run a new, temporary EMS site with simulated meters. Never contact real hardware."""
    port, admin, token, drivers, request = running_app
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={"url": f"http://127.0.0.1:{port}", "token": token["token"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.unique_id is None  # Test platform has no hardware ID.
    assert not hass.states.async_all("sensor")
    notifications = []
    car_assigned = asyncio.Event()

    @callback
    def capture(event):
        notifications.append(event)
        if (
            event.data["event_type"] == "charging_session_updated"
            and event.data["event_data"].get("vehicle_name") == "Family EV"
        ):
            car_assigned.set()

    unsub = hass.bus.async_listen("crocowatt_event", capture)
    ids = {}
    for driver, (_, kind, name) in drivers.items():
        body = {"plugin": driver, "kind": kind, "name": name}
        saved, _ = await hass.async_add_executor_job(
            request, port, "POST", "/api/assets", body, admin, 201
        )
        ids[kind] = f"asset:{saved['id']}"

    def reading(key):
        entity_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}:{key}"
        )
        return hass.states.get(entity_id) if entity_id else None

    async def expect(key, value):
        async with asyncio.timeout(12):
            while not (item := reading(key)) or item.state != value:  # noqa: ASYNC110
                await asyncio.sleep(0.05)

    await expect(f"{ids['grid_meter']}:import_kwh", "123.456")
    await expect(f"{ids['inverter']}:battery:soc_pct", "52.5")
    await expect(f"{ids['charger']}:status", "connected")
    await expect(f"{ids['charger']}:mode", "off")
    await expect(f"{ids['inverter']}:battery:capacity_kwh", "12.5")
    await expect("ems:capacity_kwh", "12.5")
    car, _ = await hass.async_add_executor_job(
        request,
        port,
        "POST",
        "/api/vehicles",
        {"name": "Family EV", "config": {"public_charging_cost_per_kwh": 0.5}},
        admin,
        201,
    )
    charger_id = int(ids["charger"].split(":")[1])
    await hass.async_add_executor_job(
        request,
        port,
        "PUT",
        f"/api/control/chargers/{charger_id}/session",
        {"mode": "turbo", "vehicle_id": car["id"]},
        admin,
    )
    await expect(f"{ids['charger']}:mode", "turbo")
    await expect(f"{ids['charger']}:ev_name", "Family EV")
    async with asyncio.timeout(6):
        await car_assigned.wait()
    updates = [
        e.data
        for e in notifications
        if e.data["event_type"] == "charging_session_updated"
    ]
    assert updates[-1]["asset_id"] == charger_id
    assert (
        updates[-1]["device_id"]
        == er.async_get(hass)
        .async_get(reading(f"{ids['charger']}:mode").entity_id)
        .device_id
    )
    assert len({e.data["event_id"] for e in notifications}) == len(notifications)
    assert sum(e.data["event_type"] == "asset_created" for e in notifications) == 3
    unsub()
    assert (
        len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 5
    )
    assert reading("ems:solar_kwh").attributes["state_class"] == "total_increasing"
    assert float(reading("ems:battery_w").state) == -800
    assert float(reading("ems:consumption_w").state) == 18200
    assert float(reading(f"{ids['inverter']}:solar_kwh").state) == 876.543
    await hass.async_add_executor_job(
        (tmp_path / "hybrid_energy").write_text, "52.5 876544 98766 43210"
    )
    await expect("ems:solar_kwh", "876.544")
    await expect("ems:charge_kwh", "98.766")
    await hass.async_add_executor_job(
        (tmp_path / "hybrid_energy").write_text, "52.5 0 0 43210"
    )
    await expect("ems:solar_kwh", "0.0")
    await expect(f"{ids['inverter']}:solar_kwh", "0.0")
    await expect(f"{ids['inverter']}:battery:charge_kwh", "0.0")
    await expect("ems:discharge_kwh", "43.21")
    await hass.async_add_executor_job(
        request, port, "DELETE", f"/api/api-tokens/{token['id']}", None, admin
    )
    await expect("ems:solar_kwh", "unavailable")
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["step_id"] == "reauth_confirm"
    assert await hass.config_entries.async_unload(entry.entry_id)
