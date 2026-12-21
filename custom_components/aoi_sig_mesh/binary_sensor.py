"""Binary sensors: charging and solar panel light detection for solar mesh devices."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AoiConfigEntry
from .coordinator import MeshCoordinator, NodeRecord
from .entity import AoiNodeEntity
from .mesh.quirks import Quirk

ATTR_EXTERNAL_POWER = "external_power"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AoiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    for record in coordinator.nodes.values():
        entities: list[BinarySensorEntity] = []
        if Quirk.AIDOT_BATTERY in record.quirks:
            entities.append(ChargingBinarySensor(coordinator, record))
        if Quirk.AIDOT_SOLAR in record.quirks:
            entities.append(SolarLightBinarySensor(coordinator, record))
        if entities:
            async_add_entities(entities, config_subentry_id=record.subentry_id)


class ChargingBinarySensor(AoiNodeEntity, BinarySensorEntity):
    """Whether the battery is currently charging (e.g. solar panel or external power)."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "charging"

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "charging")

    @property
    def is_on(self) -> bool | None:
        return self.record.state.charging

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.record.state.external_power is None:
            return {}
        return {ATTR_EXTERNAL_POWER: self.record.state.external_power}


class SolarLightBinarySensor(AoiNodeEntity, BinarySensorEntity):
    """Whether the solar panel detects ambient daylight (illuminated)."""

    _attr_device_class = BinarySensorDeviceClass.LIGHT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "solar_light"

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "solar_light")

    @property
    def is_on(self) -> bool | None:
        return self.record.state.solar_light
