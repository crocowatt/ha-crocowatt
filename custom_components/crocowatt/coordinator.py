"""Maintain one push stream and the registry of devices it describes."""

import asyncio
import logging
import random
from collections import deque

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN, EMS, EVENT_CROCOWATT
from .stream import (
    Device,
    InvalidAuth,
    InvalidStream,
    Snapshot,
    StreamEvent,
    WrongInstallation,
    connect,
    receive,
)

_LOGGER = logging.getLogger(__name__)
type CrocowattEntry = ConfigEntry[CrocowattCoordinator]


class CrocowattCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """One reader per config entry. Only the EMS decides when to send data."""

    def __init__(self, hass: HomeAssistant, entry: CrocowattEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry)
        self.entry = entry
        self.registry_id = entry.unique_id or entry.entry_id
        self._session = async_get_clientsession(hass)
        self._registry = dr.async_get(hass)
        self._hub_id: str | None = None
        self._sequence = -1
        self._recent_events: deque[tuple[int, int]] = deque(maxlen=256)

    def identifiers(self, key: str) -> set[tuple[str, str]]:
        return {(DOMAIN, f"{self.registry_id}:{key}")}

    async def async_connect(
        self,
    ) -> tuple[aiohttp.ClientWebSocketResponse, tuple[StreamEvent, ...]]:
        """Always resynchronize from a complete, validated first frame."""
        data = self.entry.data
        ws, snapshot = await connect(self._session, data[CONF_URL], data[CONF_TOKEN])
        try:
            self._sequence = -1
            return ws, self._apply(snapshot)
        except BaseException:
            await ws.close()
            raise

    @callback
    def _apply(self, snapshot: Snapshot) -> tuple[StreamEvent, ...]:
        if snapshot.ems_id != self.entry.unique_id:
            raise WrongInstallation
        if snapshot.sequence <= self._sequence:
            return ()
        self._sequence = snapshot.sequence
        if self.last_update_success and self.data == snapshot.devices:
            return snapshot.events

        for key, device in snapshot.devices.items():
            previous = self.data.get(key) if self.data else None
            if previous and (previous.name, previous.model, previous.serial) == (
                device.name,
                device.model,
                device.serial,
            ):
                continue
            if key == EMS:
                hub = self._registry.async_get_or_create(
                    config_entry_id=self.entry.entry_id,
                    identifiers=self.identifiers(EMS),
                    manufacturer="Crocowatt",
                    name=device.name,
                    model="EMS",
                    configuration_url=self.entry.data[CONF_URL],
                )
                self._hub_id = hub.id
            else:
                self._registry.async_get_or_create(
                    config_entry_id=self.entry.entry_id,
                    identifiers=self.identifiers(key),
                    name=device.name,
                    model=device.model,
                    serial_number=device.serial,
                    via_device_id=self._hub_id,
                )
        self.async_set_updated_data(snapshot.devices)
        return snapshot.events

    @callback
    def _forward_event(self, event: StreamEvent) -> None:
        identity = (event.event_id, event.ts_utc_s)
        if identity in self._recent_events:
            return
        self._recent_events.append(identity)
        device_id = self._hub_id
        if event.asset_id is not None:
            key = f"asset:{event.asset_id}"
            if key not in self.data and f"{key}:battery" in self.data:
                key += ":battery"
            if device := self._registry.async_get_device(
                identifiers=self.identifiers(key)
            ):
                device_id = device.id
        self.hass.bus.async_fire(
            EVENT_CROCOWATT,
            {
                "config_entry_id": self.entry.entry_id,
                "device_id": device_id,
                "event_id": event.event_id,
                "event_type": event.event_type,
                "ts_utc_s": event.ts_utc_s,
                "category": event.category,
                "severity": event.severity,
                "asset_id": event.asset_id,
                "event_data": event.event_data,
            },
        )

    async def async_listen(
        self,
        ws: aiohttp.ClientWebSocketResponse | None,
        events: tuple[StreamEvent, ...],
    ) -> None:
        """Close failed sockets before reconnecting, including on entry unload."""
        delay = 1
        while True:
            try:
                if ws is None:
                    ws, events = await self.async_connect()
                while True:
                    for event in events:
                        self._forward_event(event)
                    events = self._apply(await receive(ws))
                    delay = 1
            except InvalidAuth:
                self.async_set_update_error(ConnectionError("Crocowatt token rejected"))
                self.entry.async_start_reauth(self.hass)
                return
            except WrongInstallation:
                self.async_set_update_error(
                    ConnectionError(
                        "The address now belongs to a different EMS. Reconfigure Crocowatt."
                    )
                )
                return
            except (aiohttp.ClientError, OSError, InvalidStream) as err:
                self.async_set_update_error(
                    ConnectionError(f"Crocowatt stream lost ({type(err).__name__})")
                )
            finally:
                if ws is not None:
                    await ws.close()
                    ws = None
            await asyncio.sleep(random.uniform(delay / 2, delay))
            delay = min(delay * 2, 60)
