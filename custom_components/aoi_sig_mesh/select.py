"""Select entities: detection mode for AiDot solar spotlights."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AoiConfigEntry
from .coordinator import MeshCoordinator, NodeRecord
from .entity import AoiNodeEntity
from .mesh.models import (
    AIDOT_DETECTION_MODE_CODES,
    AIDOT_DETECTION_MODES,
    AIDOT_SOLAR_DETECTION_OPTIONS,
)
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
                [DetectionModeSelect(coordinator, record)],
                config_subentry_id=record.subentry_id,
            )


class DetectionModeSelect(AoiNodeEntity, SelectEntity):
    """Operating / detection mode (e.g. Off, Luminance / Dusk-to-Dawn, Light, Motion)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "detection_mode"

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "detection_mode")

    @property
    def options(self) -> list[str]:
        opts = list(AIDOT_SOLAR_DETECTION_OPTIONS)
        current = self.current_option
        if current is not None and current not in opts:
            opts.append(current)
        return opts

    @property
    def current_option(self) -> str | None:
        mode = self.record.state.detection_mode
        if mode is None:
            return None
        return AIDOT_DETECTION_MODES.get(mode, f"mode_{mode}")

    async def async_select_option(self, option: str) -> None:
        if option in AIDOT_DETECTION_MODE_CODES:
            code = AIDOT_DETECTION_MODE_CODES[option]
        elif option.startswith("mode_") and option[5:].isdigit():
            code = int(option[5:])
        else:
            raise ValueError(f"Unsupported detection mode: {option}")
        await self.coordinator.async_set_detection_mode(self.record.subentry_id, code)
