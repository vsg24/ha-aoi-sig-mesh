"""Switches: plugs (Generic OnOff only), role-switch nodes, and solar energy-saving toggles."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AoiConfigEntry
from .const import ROLE_SWITCH
from .coordinator import MeshCoordinator, NodeRecord
from .entity import AoiNodeEntity
from .mesh.quirks import Quirk

ATTR_ENERGY_SAVING_FACTOR = "energy_saving_factor"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AoiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    for record in coordinator.nodes.values():
        entities: list[SwitchEntity] = []
        if record.role == ROLE_SWITCH:
            entities.append(AoiSwitch(coordinator, record))
        if Quirk.AIDOT_SOLAR in record.quirks:
            entities.append(EnergySaveSwitch(coordinator, record))
        if entities:
            async_add_entities(entities, config_subentry_id=record.subentry_id)


class AoiSwitch(AoiNodeEntity, SwitchEntity):
    _attr_name = None
    _attr_device_class = SwitchDeviceClass.OUTLET

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "switch")

    @property
    def is_on(self) -> bool | None:
        return self.record.state.on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_turn_on(self.record.subentry_id)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_turn_off(self.record.subentry_id)


class EnergySaveSwitch(AoiNodeEntity, SwitchEntity):
    """Energy-saving mode for AiDot solar spotlights."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "energy_save_mode"

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "energy_save_mode")

    @property
    def is_on(self) -> bool | None:
        return self.record.state.energy_save

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.record.state.energy_save_factor is None:
            return {}
        return {ATTR_ENERGY_SAVING_FACTOR: self.record.state.energy_save_factor}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_energy_save(self.record.subentry_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_energy_save(self.record.subentry_id, False)
