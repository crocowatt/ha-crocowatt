"""Expose the latest EMS notification on a native Home Assistant event entity."""

from typing import ClassVar

from homeassistant.components.event import EventEntity
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import EMS, EVENT_CROCOWATT
from .coordinator import CrocowattCoordinator, CrocowattEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: CrocowattEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([CrocowattEvent(entry.runtime_data)])


class CrocowattEvent(CoordinatorEntity[CrocowattCoordinator], EventEntity):
    """New events from this EMS, including device events."""

    _attr_has_entity_name = True
    _attr_translation_key = "notification"
    _attr_event_types: ClassVar[list[str]] = [
        "system_started",
        "system_stopped",
        "system_restart_requested",
        "control_loop_failed",
        "database_rolled_back",
        "asset_created",
        "asset_updated",
        "asset_deleted",
        "asset_enabled",
        "asset_disabled",
        "asset_online",
        "asset_offline",
        "asset_fault_detected",
        "asset_fault_clear",
        "charger_plugged_in",
        "charger_unplugged",
        "plugin_enabled",
        "plugin_disabled",
        "plugin_load_failed",
        "plugin_safe_mode_changed",
        "control_mode_changed",
        "manual_override_activated",
        "manual_override_released",
        "external_control_acquired",
        "external_control_released",
        "charging_session_created",
        "charging_session_updated",
        "charging_session_finished",
        "charging_session_ended",
        "charging_session_target_at_risk",
        "optimizer_enabled",
        "optimizer_disabled",
        "optimizer_failed",
        "day_ahead_prices_updated",
        "day_ahead_prices_failed",
        "weather_forecast_updated",
        "weather_forecast_failed",
        "site_settings_changed",
        "control_settings_changed",
        "optimizer_settings_changed",
        "tariff_changed",
        "data_provider_changed",
        "mcp_enabled",
        "mcp_disabled",
        "mcp_connection_added",
        "mcp_connection_revoked",
        "mcp_connection_paused",
        "mcp_connection_resumed",
        "mcp_write_access_changed",
        "api_token_created",
        "api_token_deleted",
        "backup_started",
        "backup_completed",
        "backup_failed",
        "restore_staged",
        "restore_applied",
        "other",
    ]

    def __init__(self, coordinator: CrocowattCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.registry_id}:{EMS}:notification"
        self._attr_device_info = DeviceInfo(identifiers=coordinator.identifiers(EMS))
        self._was_available = self.available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.hass.bus.async_listen(EVENT_CROCOWATT, self._receive))

    @callback
    def _receive(self, event: Event) -> None:
        if event.data.get("config_entry_id") != self.coordinator.entry.entry_id:
            return
        details = dict(event.data)
        code = details.pop("event_type", None)
        if not isinstance(code, str):
            return
        if code not in self.event_types:
            details["original_event_type"] = code
            code = "other"
        self._trigger_event(code, details)
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.available != self._was_available:
            self._was_available = self.available
            self.async_write_ha_state()
