"""Measured smart load status."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import CrocowattEntry
from .entity import CrocowattEntity, discover


async def async_setup_entry(
    hass: HomeAssistant, entry: CrocowattEntry, async_add_entities: AddEntitiesCallback
) -> None:
    discover(entry, async_add_entities, ("on",), CrocowattLoad)


class CrocowattLoad(CrocowattEntity, BinarySensorEntity):
    """Actual relay state, with no switch or control action."""

    _attr_device_class = BinarySensorDeviceClass.POWER

    @property
    def is_on(self) -> bool | None:
        return self._value if isinstance(self._value, bool) else None
