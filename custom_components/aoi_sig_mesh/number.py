"""Number entities: energy-saving dimming level for AiDot solar spotlights."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AoiConfigEntry
from .coordinator import MeshCoordinator, NodeRecord
from .entity import AoiNodeEntity
from .mesh.quirks import Quirk


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AoiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    for record in coordinator.nodes.values():
        if Quirk.AIDOT_SOLAR in record.quirks:
            async_add_entities(
                [EnergySaveFactorNumber(coordinator, record)],
                config_subentry_id=record.subentry_id,
            )


class EnergySaveFactorNumber(AoiNodeEntity, NumberEntity):
    """Dimming percentage applied when energy-saving mode is enabled."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = 10
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_translation_key = "energy_save_factor"

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "energy_save_factor")

    @property
    def native_value(self) -> float | None:
        val = self.record.state.energy_save_factor
        return None if val is None else float(val)

    async def async_set_native_value(self, value: float) -> None:
        enabled = bool(self.record.state.energy_save)
        await self.coordinator.async_set_energy_save(
            self.record.subentry_id, enabled, factor=round(value)
        )
