"""Power, energy, battery and EV charging sensors."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CHARGER_MODES, CHARGER_STATES
from .coordinator import CrocowattCoordinator, CrocowattEntry
from .entity import CrocowattEntity, discover

POWER = (
    "consumption_w",
    "grid_w",
    "import_w",
    "export_w",
    "l1_w",
    "l2_w",
    "l3_w",
    "solar_w",
    "battery_w",
    "power_w",
)
ENERGY = (
    "import_kwh",
    "export_kwh",
    "solar_kwh",
    "charge_kwh",
    "discharge_kwh",
    "consumption_kwh",
    "charged_kwh",
)
DESCRIPTIONS = {
    key: SensorEntityDescription(
        key=key,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    )
    for key in POWER
}
DESCRIPTIONS.update(
    {
        key: SensorEntityDescription(
            key=key,
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=3,
        )
        for key in ENERGY
    }
)
DESCRIPTIONS["capacity_kwh"] = SensorEntityDescription(
    key="capacity_kwh",
    device_class=SensorDeviceClass.ENERGY_STORAGE,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=2,
)
DESCRIPTIONS["soc_pct"] = SensorEntityDescription(
    key="soc_pct",
    device_class=SensorDeviceClass.BATTERY,
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=1,
)
DESCRIPTIONS["status"] = SensorEntityDescription(
    key="status",
    device_class=SensorDeviceClass.ENUM,
    options=list(CHARGER_STATES),
)
DESCRIPTIONS["mode"] = SensorEntityDescription(
    key="mode",
    device_class=SensorDeviceClass.ENUM,
    options=list(CHARGER_MODES),
)
DESCRIPTIONS["ev_name"] = SensorEntityDescription(key="ev_name")


async def async_setup_entry(
    hass: HomeAssistant, entry: CrocowattEntry, async_add_entities: AddEntitiesCallback
) -> None:
    discover(entry, async_add_entities, DESCRIPTIONS, CrocowattSensor)


class CrocowattSensor(CrocowattEntity, SensorEntity):
    """A reading from the local monitoring stream."""

    def __init__(
        self, coordinator: CrocowattCoordinator, key: str, metric: str
    ) -> None:
        super().__init__(coordinator, key, metric)
        self.entity_description = DESCRIPTIONS[metric]

    @property
    def native_value(self) -> float | int | str | None:
        return self._value
