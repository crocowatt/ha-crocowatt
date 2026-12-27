"""Wire format and address validation tests."""

import json
from copy import deepcopy

import pytest
from test_integration import FRAME

from custom_components.crocowatt.stream import (
    InvalidStream,
    normalize_url,
    parse_snapshot,
)


@pytest.mark.parametrize(
    "address",
    [
        "https://user:password@host",
        "ws://host/other",
        "https://host:99999",
        "http://host/?token=secret",
        "https://host/#token",
        "http://",
        "file:///tmp/other",
    ],
)
def test_bad_address(address):
    with pytest.raises(ValueError):
        normalize_url(address)


def test_websocket_address():
    assert normalize_url("wss://[::1]:8443/api/stream") == "https://[::1]:8443"
    assert normalize_url("ws://ems.local:8080/") == "http://ems.local:8080"


@pytest.mark.parametrize(
    "payload", ["{}", "[]", "not-json", '{"version": 2}', '{"version": true}']
)
def test_bad_payload(payload):
    with pytest.raises(InvalidStream):
        parse_snapshot(payload)


def test_reading_quality():
    frame = deepcopy(FRAME)
    frame["devices"][0]["values"] = {
        "import_kwh": -1,
        "export_kwh": 0,
        "power_w": float("inf"),
        "soc_pct": 102,
        "on": False,
        "status": "unavailable",
    }
    values = parse_snapshot(json.dumps(frame)).devices["asset:12"].values
    assert values == {
        "import_kwh": None,
        "export_kwh": 0,
        "power_w": None,
        "soc_pct": None,
        "on": False,
        "status": "not_available",
    }


def test_duplicate_device():
    frame = deepcopy(FRAME)
    frame["devices"] *= 2
    with pytest.raises(InvalidStream):
        parse_snapshot(json.dumps(frame))
