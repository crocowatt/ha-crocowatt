"""Device discovery and read-only state shared by Crocowatt entities."""

from collections.abc import Callable, Collection

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import CrocowattCoordinator, CrocowattEntry


class CrocowattEntity(CoordinatorEntity[CrocowattCoordinator]):
    """A stable metric on one physical device or the EMS."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: CrocowattCoordinator, key: str, metric: str
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._metric = metric
        self._attr_unique_id = f"{coordinator.registry_id}:{key}:{metric}"
        self._attr_device_info = DeviceInfo(identifiers=coordinator.identifiers(key))
        self._attr_translation_key = metric
        self._value = self._current_value()

    def _current_value(self) -> float | int | bool | str | None:
        device = self.coordinator.data.get(self._key)
        if self.coordinator.last_update_success and device and device.online:
            return device.values.get(self._metric)
        return None

    @property
    def available(self) -> bool:
        return self._value is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        value = self._current_value()
        if value != self._value:
            self._value = value
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._value = self._current_value()

    async def async_update(self) -> None:
        """The stream is authoritative, even for manual entity updates."""


@callback
def discover(
    entry: CrocowattEntry,
    add_entities: AddEntitiesCallback,
    metrics: Collection[str],
    factory: Callable[[CrocowattCoordinator, str, str], CrocowattEntity],
) -> None:
    """Add newly supported readings while keeping existing entities across outages."""
    coordinator = entry.runtime_data
    known: set[tuple[str, str]] = set()

    @callback
    def update() -> None:
        added = []
        for key, device in coordinator.data.items():
            for metric in device.values:
                if metric in metrics and (key, metric) not in known:
                    known.add((key, metric))
                    added.append(factory(coordinator, key, metric))
        if added:
            add_entities(added)

    entry.async_on_unload(coordinator.async_add_listener(update))
    update()
