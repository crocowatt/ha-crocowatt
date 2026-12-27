"""Exercise Home Assistant against a local, push-only EMS."""

import asyncio
from copy import deepcopy

import pytest
import pytest_socket
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant import config_entries
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.crocowatt.const import DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

FRAME = {
    "version": 1,
    "sequence": 782,
    "reported_at_utc_ms": 1798761600000,
    "ems": {
        "id": "site-8f31",
        "name": "Crocowatt EMS",
        "values": {"consumption_w": 640, "grid_w": 640},
    },
    "devices": [
        {
            "id": "asset:12",
            "name": "Grid meter",
            "kind": "grid_meter",
            "online": True,
            "measured_at_utc_s": 1798761595,
            "values": {
                "grid_w": 640,
                "import_w": 640,
                "export_w": 0,
                "import_kwh": 12450.318,
                "export_kwh": 0,
            },
        }
    ],
}


class EMS:
    """A WebSocket peer that records requests and pushes complete snapshots."""

    def __init__(self):
        self.frame = deepcopy(FRAME)
        self.token = "viewer-token"
        self.clients = set()
        self.requests = []
        self.messages = []
        self.status = 101

    async def stream(self, request):
        self.requests.append((request.path_qs, request.headers.get("Authorization")))
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            raise web.HTTPUnauthorized
        if self.status != 101:
            return web.Response(status=self.status)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.clients.add(ws)
        try:
            await ws.send_json(self.frame)
            async for msg in ws:
                self.messages.append(msg)
        finally:
            self.clients.remove(ws)
        return ws

    async def push(self):
        self.frame["sequence"] += 1
        (ws,) = self.clients
        await ws.send_json(self.frame)


@pytest.fixture
async def ems(hass):
    pytest_socket.enable_socket()
    pytest_socket.socket_allow_hosts(["127.0.0.1"])
    peer = EMS()
    app = web.Application()
    app.router.add_get("/api/stream", peer.stream)
    async with TestServer(app) as server:
        peer.url = str(server.make_url("/")).rstrip("/")
        yield peer
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_unload(entry.entry_id)


async def eventually(predicate):
    async with asyncio.timeout(4):
        while not predicate():  # noqa: ASYNC110 - Wait for observations across the WebSocket and HA registry.
            await asyncio.sleep(0.01)


async def configure(hass, ems, **changes):
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={"url": ems.url, "token": ems.token, **changes},
    )


async def setup(hass, ems):
    result = await configure(hass, ems)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id == "site-8f31"
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert len(ems.clients) == 1
    return entry


def state(hass, reading, platform="sensor"):
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"site-8f31:{reading}"
    )
    assert entity_id, reading
    return hass.states.get(entity_id)


async def test_setup_and_inventory(hass, ems):
    entry = await setup(hass, ems)
    assert ems.requests == [("/api/stream", "Bearer viewer-token")] * 2
    assert ems.messages == []
    assert len(hass.states.async_all("sensor")) == 7
    meter = state(hass, "asset:12:import_kwh")
    assert meter.state == "12450.318"
    assert meter.attributes["device_class"] == "energy"
    assert meter.attributes["state_class"] == "total_increasing"
    assert meter.attributes["unit_of_measurement"] == "kWh"
    assert "last_reset" not in meter.attributes
    assert state(hass, "asset:12:export_kwh").state == "0"
    assert state(hass, "ems:consumption_w").attributes["state_class"] == "measurement"
    registry = dr.async_get(hass)
    hub, grid = sorted(
        dr.async_entries_for_config_entry(registry, entry.entry_id),
        key=lambda d: d.name,
    )
    assert grid.via_device_id == hub.id
    assert grid.name == "Grid meter"
    ems.frame["devices"][0]["name"] = "New grid name"
    ems.frame["devices"][0]["values"].update(l1_w=640, extra_reading=99)
    await ems.push()
    await eventually(lambda: len(hass.states.async_all("sensor")) == 8)
    assert registry.async_get(grid.id).name == "New grid name"
    assert state(hass, "asset:12:import_kwh").entity_id == meter.entity_id
    renamed = state(hass, "asset:12:import_kwh")
    assert renamed.attributes["friendly_name"].startswith("New grid name")
    reported = renamed.last_reported
    ems.frame["devices"][0]["values"]["l1_w"] = 510
    await ems.push()
    await eventually(lambda: state(hass, "asset:12:l1_w").state == "510")
    assert state(hass, "asset:12:import_kwh").last_reported == reported
    ems.frame["devices"][0]["online"] = False
    await ems.push()
    await eventually(lambda: state(hass, "asset:12:grid_w").state == STATE_UNAVAILABLE)
    assert state(hass, "asset:12:import_kwh").state == STATE_UNAVAILABLE
    assert state(hass, "ems:grid_w").state == "640"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await eventually(lambda: not ems.clients)
    assert len(ems.requests) == 2


async def test_bad_credentials_and_duplicates(hass, ems):
    invalid = await configure(hass, ems, token="wrong")
    assert invalid["errors"] == {"base": "invalid_auth"}
    hass.config_entries.flow.async_abort(invalid["flow_id"])
    await setup(hass, ems)
    duplicate = await configure(hass, ems)
    assert duplicate["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.parametrize(
    ("status", "error"), [(404, "invalid_stream"), (428, "setup_required")]
)
async def test_upgrade_errors(hass, ems, status, error):
    ems.status = status
    result = await configure(hass, ems)
    assert result["errors"] == {"base": error}


async def test_reconnect_resync(hass, ems):
    await setup(hass, ems)
    current = state(hass, "asset:12:import_kwh")
    ems.frame["sequence"] = 1
    ems.frame["devices"][0]["values"]["import_kwh"] += 0.5
    (ws,) = ems.clients
    await ws.close()
    await eventually(
        lambda: hass.states.get(current.entity_id).state == STATE_UNAVAILABLE
    )
    await eventually(lambda: hass.states.get(current.entity_id).state == "12450.818")
    assert len(ems.clients) == 1 and len(ems.requests) == 3
    assert len(hass.states.async_all("sensor")) == 7


async def test_devices_added_and_removed(hass, ems):
    entry = await setup(hass, ems)
    peer = ems.frame
    peer["ems"]["values"].update(
        solar_kwh=8334.39, charge_kwh=120.5, discharge_kwh=103.3, capacity_kwh=10.24
    )
    for device_id, kind, values in [
        ("asset:1", "inverter", {"solar_w": 2070, "solar_kwh": 8334.39}),
        (
            "asset:1:battery",
            "battery",
            {
                "battery_w": -720,
                "charge_kwh": 120.5,
                "discharge_kwh": 103.3,
                "capacity_kwh": 10.24,
                "soc_pct": 79.7,
            },
        ),
        (
            "asset:2",
            "charger",
            {"power_w": 0, "charged_kwh": 470, "status": "connected"},
        ),
        ("asset:3", "smart_load", {"power_w": 0, "consumption_kwh": 10.9, "on": False}),
    ]:
        peer["devices"].append(
            {
                "id": device_id,
                "name": kind,
                "kind": kind,
                "online": True,
                "values": values,
                "measured_at_utc_s": 1798761595,
            }
        )
    await ems.push()
    await eventually(lambda: len(hass.states.async_all("binary_sensor")) == 1)
    assert (
        state(hass, "asset:1:battery:soc_pct").attributes["device_class"] == "battery"
    )
    assert state(hass, "asset:1:battery:battery_w").state == "-720"
    assert state(hass, "asset:3:on", "binary_sensor").state == "off"
    assert state(hass, "asset:2:status").state == "connected"
    assert state(hass, "ems:solar_kwh").state == "8334.39"
    for key in ("ems:capacity_kwh", "asset:1:battery:capacity_kwh"):
        capacity = state(hass, key)
        assert capacity.state == "10.24"
        assert capacity.attributes["device_class"] == "energy_storage"
        assert capacity.attributes["unit_of_measurement"] == "kWh"
        assert capacity.attributes["state_class"] == "measurement"
    assert (
        len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 6
    )
    for meter in (
        "ems:solar_kwh",
        "ems:charge_kwh",
        "ems:discharge_kwh",
        "asset:12:export_kwh",
        "asset:1:solar_kwh",
        "asset:1:battery:charge_kwh",
        "asset:1:battery:discharge_kwh",
        "asset:2:charged_kwh",
        "asset:3:consumption_kwh",
    ):
        assert state(hass, meter).attributes["state_class"] == "total_increasing"
    removed = peer["devices"].pop()
    peer["devices"][-1]["values"]["status"] = "charging"
    peer["devices"][-1]["values"]["charged_kwh"] = None
    peer["devices"][-2]["values"]["capacity_kwh"] = 0
    peer["ems"]["values"]["capacity_kwh"] = None
    await ems.push()
    await eventually(lambda: state(hass, "asset:2:status").state == "charging")
    assert state(hass, "asset:3:on", "binary_sensor").state == STATE_UNAVAILABLE
    assert state(hass, "asset:2:charged_kwh").state == STATE_UNAVAILABLE
    assert state(hass, "asset:1:battery:capacity_kwh").state == STATE_UNAVAILABLE
    assert state(hass, "ems:capacity_kwh").state == STATE_UNAVAILABLE
    removed["values"]["on"] = True
    peer["devices"].append(removed)
    await ems.push()
    await eventually(lambda: state(hass, "asset:3:on", "binary_sensor").state == "on")
    assert len(hass.states.async_all("binary_sensor")) == 1


async def test_charger_session_sensors(hass, ems):
    charger = {
        "id": "asset:2",
        "name": "Driveway",
        "kind": "charger",
        "online": True,
        "measured_at_utc_s": 1798761595,
        "values": {"status": "connected", "mode": "off", "ev_name": None},
    }
    ems.frame["devices"].append(charger)
    await setup(hass, ems)
    mode = state(hass, "asset:2:mode")
    assert mode.state == "off"
    assert mode.attributes["device_class"] == "enum"
    assert mode.attributes["options"] == ["off", "sun", "eco", "turbo", "goal"]
    assert state(hass, "asset:2:ev_name").state == STATE_UNAVAILABLE

    for selected, ev_name in (("sun", "Zoë"), ("goal", "EV 2")):
        charger["values"].update(mode=selected, ev_name=ev_name)
        await ems.push()
        await eventually(
            lambda expected=selected: hass.states.get(mode.entity_id).state == expected
        )
        assert state(hass, "asset:2:ev_name").state == ev_name

    charger["values"].update(mode="unsupported", ev_name="  ")
    await ems.push()
    await eventually(lambda: hass.states.get(mode.entity_id).state == STATE_UNAVAILABLE)
    assert state(hass, "asset:2:ev_name").state == STATE_UNAVAILABLE
    assert state(hass, "asset:2:status").state == "connected"

    charger["values"].update(mode="turbo", ev_name="Zoë")
    await ems.push()
    await eventually(lambda: hass.states.get(mode.entity_id).state == "turbo")
    charger["values"].update(status="available", mode=None, ev_name=None)
    await ems.push()
    await eventually(lambda: state(hass, "asset:2:status").state == "available")
    assert state(hass, "asset:2:mode").state == STATE_UNAVAILABLE
    assert state(hass, "asset:2:ev_name").state == STATE_UNAVAILABLE

    charger["online"] = False
    charger["values"].update(mode="eco", ev_name="Zoë")
    await ems.push()
    await eventually(lambda: state(hass, "asset:2:status").state == STATE_UNAVAILABLE)
    assert state(hass, "asset:2:mode").state == STATE_UNAVAILABLE
    assert state(hass, "asset:2:ev_name").state == STATE_UNAVAILABLE


async def test_revocation_and_token_replacement(hass, ems):
    entry = await setup(hass, ems)
    (ws,) = ems.clients
    ems.token = "new-token"
    await ws.close(code=1008)
    await eventually(lambda: hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["step_id"] == "reauth_confirm"
    assert state(hass, "ems:grid_w").state == STATE_UNAVAILABLE
    assert len(ems.requests) == 2
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"token": ems.token}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data["token"] == ems.token
    assert state(hass, "ems:grid_w").state == "640"
    assert len(ems.clients) == 1


async def test_reconfigure_refuses_another_installation(hass, ems):
    entry = await setup(hass, ems)
    ems.frame["ems"]["id"] = "elsewhere"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
        data={"url": ems.url, "token": ems.token},
    )
    assert result["reason"] == "unique_id_mismatch"
    assert entry.unique_id == "site-8f31"


async def test_reject_incompatible_snapshot(hass, ems):
    ems.frame["version"] = 2
    result = await configure(hass, ems)
    assert result["errors"] == {"base": "invalid_stream"}
    await eventually(lambda: not ems.clients)
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_reject_invalid_url(hass, ems):
    result = await configure(hass, ems, url=ems.url + "?token=bad")
    assert result["errors"] == {"base": "invalid_url"}
    assert not ems.requests


async def test_platform_without_id(hass, ems):
    """Use HA's persistent entry ID when the platform has no hardware ID."""
    ems.frame["ems"]["id"] = None
    result = await configure(hass, ems)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id is None
    registry = er.async_get(hass)
    meter_id = f"{entry.entry_id}:asset:12:import_kwh"
    meter = registry.async_get_entity_id("sensor", DOMAIN, meter_id)
    assert hass.states.get(meter).state == "12450.318"
    duplicate = await configure(hass, ems, url=ems.url + "/api/stream")
    assert duplicate["reason"] == "already_configured"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, meter_id) == meter
    assert hass.states.get(meter).state == "12450.318"
    assert len(ems.clients) == 1
