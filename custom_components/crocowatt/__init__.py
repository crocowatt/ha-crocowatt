"""Crocowatt local monitoring."""

import aiohttp
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers.device_registry import DeviceEntry

from .coordinator import CrocowattCoordinator, CrocowattEntry
from .stream import InvalidAuth, InvalidStream, SetupRequired, WrongInstallation

PLATFORMS = (Platform.SENSOR, Platform.BINARY_SENSOR, Platform.EVENT)


async def async_setup_entry(hass: HomeAssistant, entry: CrocowattEntry) -> bool:
    """Load entities from the first snapshot and continue on the same connection."""
    coordinator = CrocowattCoordinator(hass, entry)
    try:
        ws, events = await coordinator.async_connect()
    except InvalidAuth as err:
        raise ConfigEntryAuthFailed("Crocowatt rejected the API token") from err
    except WrongInstallation as err:
        raise ConfigEntryError(
            "This address belongs to a different Crocowatt EMS"
        ) from err
    except SetupRequired as err:
        raise ConfigEntryError("Complete setup on the Crocowatt EMS first") from err
    except InvalidStream as err:
        raise ConfigEntryError(
            "The EMS does not support this version of /api/stream"
        ) from err
    except (aiohttp.ClientError, OSError) as err:
        raise ConfigEntryNotReady("Cannot connect to Crocowatt") from err

    entry.runtime_data = coordinator
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await ws.close()
        raise
    entry.async_create_background_task(
        hass, coordinator.async_listen(ws, events), "Crocowatt stream"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CrocowattEntry) -> bool:
    """HA cancels the entry's reader task after unloading the platforms."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: CrocowattEntry, device_entry: DeviceEntry
) -> bool:
    """Only allow removal of devices absent from the EMS inventory."""
    coordinator = entry.runtime_data
    return coordinator.last_update_success and not any(
        coordinator.identifiers(key) & device_entry.identifiers
        for key in coordinator.data
    )
