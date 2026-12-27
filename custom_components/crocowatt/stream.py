"""Read complete Crocowatt monitoring snapshots over one local WebSocket."""

import asyncio
import json
import math
from dataclasses import dataclass
from typing import Any

import aiohttp
from homeassistant.const import MAX_LENGTH_STATE_STATE
from yarl import URL

from .const import CHARGER_MODES, CHARGER_STATES, EMS

TIMEOUT = 15


class InvalidAuth(Exception):
    """The EMS rejected or revoked the API token."""


class InvalidStream(Exception):
    """The address did not provide a compatible Crocowatt stream."""


class SetupRequired(InvalidStream):
    """The owner must finish EMS setup first."""


class WrongInstallation(InvalidStream):
    """The EMS at the configured address has changed."""


@dataclass(frozen=True)
class Device:
    """Measurements and registry metadata, independent of delivery time."""

    name: str
    kind: str
    online: bool
    values: dict[str, float | int | bool | str | None]
    model: str | None
    serial: str | None


@dataclass(frozen=True)
class StreamEvent:
    """One new event, independent of changes in sensor values."""

    event_id: int
    ts_utc_s: int
    event_type: str
    category: str
    severity: str
    asset_id: int | None
    event_data: dict[str, str | int | float | bool]


@dataclass(frozen=True)
class Snapshot:
    """The authoritative inventory of an EMS at one point in time."""

    ems_id: str | None
    sequence: int
    devices: dict[str, Device]
    events: tuple[StreamEvent, ...] = ()


def normalize_url(address: str) -> str:
    """Accept an EMS origin or its stream URL, without embedded credentials."""
    url = URL(address.strip())
    if (
        url.scheme not in ("http", "https", "ws", "wss")
        or not url.host
        or url.user is not None
        or url.password is not None
        or url.path not in ("/", "/api/stream")
        or url.query_string
        or url.fragment
        or not url.port
    ):
        raise ValueError("Invalid EMS address")
    scheme = "https" if url.scheme in ("https", "wss") else "http"
    return str(url.with_scheme(scheme).origin())


def _reading(key: str, value: Any) -> float | int | bool | str | None:
    if key == "on":
        return value if isinstance(value, bool) else None
    if key == "status":
        if value == "unavailable":
            return "not_available"
        return value if value in CHARGER_STATES else None
    if key == "mode":
        return value if value in CHARGER_MODES else None
    if key == "ev_name":
        if not isinstance(value, str):
            return None
        name = value.strip()
        return name if 0 < len(name) <= MAX_LENGTH_STATE_STATE else None
    if type(value) not in (float, int) or not math.isfinite(value):
        return None
    if key == "capacity_kwh" and value <= 0:
        return None
    if key.endswith("_kwh") and value < 0:
        return None
    if key == "soc_pct" and not 0 <= value <= 100:
        return None
    return value


def _event(record: Any) -> StreamEvent | None:
    """Ignore malformed notifications without interrupting the measurement stream."""
    if not isinstance(record, dict):
        return None
    asset_id = record.get("asset_id")
    details = record.get("event_data", {})
    if (
        any(
            type(record.get(key)) is not int or record[key] <= 0
            for key in ("id", "ts_utc_s")
        )
        or any(
            not isinstance(record.get(key), str) or not record[key]
            for key in ("event_type", "category")
        )
        or record.get("severity") not in ("info", "warning", "error")
        or (asset_id is not None and (type(asset_id) is not int or asset_id <= 0))
        or not isinstance(details, dict)
    ):
        return None
    safe = {}
    for key in ("asset_name", "asset_kind", "vehicle_name", "mode"):
        if isinstance(value := details.get(key), str):
            safe[key] = value
    for key in (
        "session_id",
        "target_energy_wh",
        "delivered_energy_wh",
        "shortfall_wh",
        "target_soc_pct",
        "departure_utc_s",
    ):
        if type(value := details.get(key)) in (int, float) and math.isfinite(value):
            safe[key] = value
    if isinstance(details.get("target_reached"), bool):
        safe["target_reached"] = details["target_reached"]
    return StreamEvent(
        record["id"],
        record["ts_utc_s"],
        record["event_type"],
        record["category"],
        record["severity"],
        asset_id,
        safe,
    )


def parse_snapshot(payload: str) -> Snapshot:
    """Validate a whole frame before replacing the previous inventory."""
    try:
        data = json.loads(payload)
        if (
            type(data["version"]) is not int
            or data["version"] != 1
            or type(data["sequence"]) is not int
            or data["sequence"] < 1
            or type(data["reported_at_utc_ms"]) is not int
            or not isinstance(data["devices"], list)
        ):
            raise InvalidStream
        ems_id = data["ems"]["id"]
        if ems_id is not None and (not isinstance(ems_id, str) or not ems_id):
            raise InvalidStream
        devices = {}
        for index, record in enumerate([data["ems"], *data["devices"]]):
            hub = index == 0
            key = EMS if hub else record["id"]
            kind = EMS if hub else record["kind"]
            online = True if hub else record["online"]
            if not hub:
                measured_at = record["measured_at_utc_s"]
                if measured_at is not None and type(measured_at) is not int:
                    raise InvalidStream
            if (
                not isinstance(key, str)
                or not key
                or key in devices
                or not isinstance(kind, str)
                or not isinstance(record["name"], str)
                or not isinstance(record["values"], dict)
                or not isinstance(online, bool)
            ):
                raise InvalidStream
            model = record.get("model")
            serial = record.get("serial")
            devices[key] = Device(
                name=record["name"],
                kind=kind,
                online=online,
                values={k: _reading(k, v) for k, v in record["values"].items()},
                model=model if isinstance(model, str) else None,
                serial=serial if isinstance(serial, str) else None,
            )
        records = data.get("events")
        events = (
            tuple(event for row in records if (event := _event(row)))
            if isinstance(records, list)
            else ()
        )
        return Snapshot(ems_id, data["sequence"], devices, events)
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as err:
        raise InvalidStream from err


async def receive(ws: aiohttp.ClientWebSocketResponse) -> Snapshot:
    """A connected but silent EMS is unavailable too."""
    async with asyncio.timeout(TIMEOUT):
        msg = await ws.receive()
    if msg.type == aiohttp.WSMsgType.TEXT:
        return parse_snapshot(msg.data)
    if ws.close_code == aiohttp.WSCloseCode.POLICY_VIOLATION:
        raise InvalidAuth
    raise ConnectionError("Crocowatt stream disconnected")


async def connect(
    session: aiohttp.ClientSession, address: str, token: str
) -> tuple[aiohttp.ClientWebSocketResponse, Snapshot]:
    """Authenticate in the upgrade headers and validate the first snapshot."""
    url = URL(address)
    url = url.with_scheme("wss" if url.scheme == "https" else "ws") / "api/stream"
    if not token or not token.isascii() or not token.isprintable():
        raise InvalidAuth
    try:
        async with asyncio.timeout(TIMEOUT):
            ws = await session.ws_connect(
                url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientWSTimeout(ws_close=2),
            )
    except aiohttp.WSServerHandshakeError as err:
        if err.status in (401, 403):
            raise InvalidAuth from err
        if err.status == 428:
            raise SetupRequired from err
        if err.status in (200, 404, 426):
            raise InvalidStream from err
        raise

    try:
        return ws, await receive(ws)
    except BaseException:
        await ws.close()
        raise
