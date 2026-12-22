"""Lights: dimmable (Light Lightness) and tunable white (Light CTL)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ATTR_TRANSITION,
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AoiConfigEntry
from .const import ROLE_LIGHT
from .coordinator import MeshCoordinator, NodeRecord
from .entity import AoiNodeEntity
from .mesh.models import (
    AIDOT_EFFECT_NAMES,
    AIDOT_EFFECTS_BY_NAME,
    AIDOT_EFFECTS_BY_SLOT,
)
from .mesh.node import ROLE_LIGHTNESS
from .mesh.quirks import Quirk

LIGHTNESS_MAX = 0xFFFF
HSL_LIGHTNESS_MAX = 0x7FFF  # In SIG Mesh HSL, 0x8000 (50%) is full color and 0xFFFF is white
# AiDot vendor property 0x0100 color mode: 1 = White/CCT, 2 = Color/RGB (verified live on SL5C).
AIDOT_COLOR_MODE_WHITE = 1
AIDOT_COLOR_MODE_COLOR = 2


def brightness_to_lightness(brightness: int) -> int:
    # 0 maps to Lightness 0 (off); HA turns brightness 0 into turn_off before it reaches us.
    return max(0, min(255, brightness)) * 257  # 255 -> 65535


def lightness_to_brightness(lightness: int) -> int:
    return max(1, round(lightness * 255 / LIGHTNESS_MAX))


def brightness_to_hsl_lightness(brightness: int) -> int:
    """Map HA RGB brightness 0-255 into SIG Mesh HSL lightness 0-32767 (0x7FFF = full color)."""
    if brightness <= 0:
        return 0
    return max(1, round(min(255, brightness) * HSL_LIGHTNESS_MAX / 255))


def hsl_lightness_to_brightness(lightness: int) -> int:
    """Map SIG Mesh HSL lightness 1-32767 back into HA brightness 1-255."""
    return max(1, min(255, round(lightness * 255 / HSL_LIGHTNESS_MAX)))


def hs_to_aidot_hsl(hue_deg: float, sat_pct: float) -> tuple[int, int, int]:
    """Convert HA HSV (hue 0-360, sat 0-100, V=1) to full-brightness SIG Mesh HSL (L, H, S).

    Matches the AiDot app's RGB->HSL conversion at full value so color chromaticity is
    independent of the separate 0..65535 Light Lightness brightness dimmer.
    """
    s_hsv = max(0.0, min(100.0, sat_pct)) / 100.0
    l_hsl = 1.0 - s_hsv / 2.0  # 0.5 (vivid color) .. 1.0 (white)
    s_hsl = 1.0 if s_hsv > 0.0 else 0.0
    h_u16 = round((hue_deg % 360.0) * LIGHTNESS_MAX / 360.0) % 65536
    s_u16 = round(s_hsl * LIGHTNESS_MAX)
    l_u16 = round(l_hsl * LIGHTNESS_MAX)
    return l_u16, h_u16, s_u16


def aidot_hsl_to_hs(hsl_lightness: int, hue: int, saturation: int) -> tuple[float, float]:
    """Convert SIG Mesh HSL u16s back to HA HSV (hue 0-360, sat 0-100)."""
    h_deg = hue * 360.0 / LIGHTNESS_MAX
    l_hsl = max(0.0, min(1.0, hsl_lightness / LIGHTNESS_MAX))
    s_hsl = max(0.0, min(1.0, saturation / LIGHTNESS_MAX))
    v = l_hsl + s_hsl * min(l_hsl, 1.0 - l_hsl)
    s_hsv = 0.0 if v <= 1e-9 else max(0.0, min(1.0, 2.0 * (1.0 - l_hsl / v)))
    return h_deg, s_hsv * 100.0


def transition_ms(kwargs: dict[str, Any]) -> int | None:
    if (seconds := kwargs.get(ATTR_TRANSITION)) is None:
        return None
    return int(float(seconds) * 1000)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AoiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    for record in coordinator.nodes.values():
        if record.role == ROLE_LIGHT:
            async_add_entities(
                [AoiLight(coordinator, record)], config_subentry_id=record.subentry_id
            )


class AoiLight(AoiNodeEntity, LightEntity):
    _attr_name = None
    _attr_supported_features = LightEntityFeature.TRANSITION

    def __init__(self, coordinator: MeshCoordinator, record: NodeRecord) -> None:
        super().__init__(coordinator, record, "light")
        node = record.node
        modes = set()
        if node.is_color:
            modes.add(ColorMode.HS)
        if node.is_tunable:
            modes.add(ColorMode.COLOR_TEMP)
            self._attr_min_color_temp_kelvin = node.kelvin_min
            self._attr_max_color_temp_kelvin = node.kelvin_max
        if not modes:
            modes.add(ColorMode.BRIGHTNESS if ROLE_LIGHTNESS in node.models else ColorMode.ONOFF)
        self._attr_supported_color_modes = modes
        self._color_mode = ColorMode.HS if node.is_color else next(iter(modes))
        if node.is_color and Quirk.AIDOT_EFFECTS in record.quirks:
            self._attr_supported_features = (
                LightEntityFeature.TRANSITION | LightEntityFeature.EFFECT
            )
            self._attr_effect_list = [EFFECT_OFF, *AIDOT_EFFECT_NAMES]

    @property
    def _separate_hsl_brightness(self) -> bool:
        return Quirk.SEPARATE_HSL_BRIGHTNESS in getattr(self.record, "quirks", Quirk.NONE)

    @property
    def color_mode(self) -> ColorMode:
        aidot_mode = getattr(self.record.state, "aidot_color_mode", None)
        if aidot_mode == AIDOT_COLOR_MODE_WHITE and ColorMode.COLOR_TEMP in (
            self._attr_supported_color_modes
        ):
            return ColorMode.COLOR_TEMP
        if aidot_mode == AIDOT_COLOR_MODE_COLOR and ColorMode.HS in (
            self._attr_supported_color_modes
        ):
            return ColorMode.HS
        return self._color_mode

    @property
    def effect(self) -> str | None:
        if not self._attr_effect_list:
            return None
        slot = getattr(self.record.state, "effect_slot", None)
        if slot is None:
            return None
        found = AIDOT_EFFECTS_BY_SLOT.get(slot)
        return None if found is None else found.name

    @property
    def is_on(self) -> bool | None:
        return self.record.state.on

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if (
            Quirk.AIDOT_BATTERY in getattr(self.record, "quirks", Quirk.NONE)
            and self.record.state.battery is not None
        ):
            return {"battery_level": self.record.state.battery}
        return None

    @property
    def brightness(self) -> int | None:
        if (
            ColorMode.ONOFF in self._attr_supported_color_modes
            or self.record.state.lightness is None
        ):
            return None
        if not self._separate_hsl_brightness and self.color_mode == ColorMode.HS:
            return hsl_lightness_to_brightness(self.record.state.lightness)
        return lightness_to_brightness(self.record.state.lightness)

    @property
    def color_temp_kelvin(self) -> int | None:
        if ColorMode.COLOR_TEMP not in self._attr_supported_color_modes:
            return None
        return self.record.state.kelvin

    @property
    def hs_color(self) -> tuple[float, float] | None:
        if not self.record.node.is_color:
            return None
        hue, saturation = self.record.state.hue, self.record.state.saturation
        if hue is None or saturation is None:
            return None
        if self._separate_hsl_brightness:
            hsl_lightness = (
                self.record.state.hsl_lightness
                if self.record.state.hsl_lightness is not None
                else 0x8000
            )
            return aidot_hsl_to_hs(hsl_lightness, hue, saturation)
        return hue * 360 / 65535, saturation * 100 / 65535

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        hs_color = kwargs.get(ATTR_HS_COLOR)
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        effect = kwargs.get(ATTR_EFFECT)
        if effect is not None and Quirk.AIDOT_EFFECTS in getattr(self.record, "quirks", Quirk.NONE):
            if effect == EFFECT_OFF:
                if self.color_mode == ColorMode.COLOR_TEMP and self.record.state.kelvin:
                    kelvin = self.record.state.kelvin
                elif self.hs_color is not None:
                    hs_color = self.hs_color
                else:
                    hs_color = (0.0, 0.0)
            elif (aidot_effect := AIDOT_EFFECTS_BY_NAME.get(effect)) is not None:
                dimming = (
                    max(1, round(brightness * 100 / 255))
                    if brightness is not None
                    else (
                        max(1, round(self.brightness * 100 / 255))
                        if self.brightness is not None
                        else 100
                    )
                )
                await self.coordinator.async_set_effect(
                    self.record.subentry_id, aidot_effect, dimming=dimming
                )
                return
            else:
                raise ValueError(f"Unsupported effect: {effect}")
        if ATTR_COLOR_TEMP_KELVIN in kwargs or (effect == EFFECT_OFF and kelvin is not None):
            self._color_mode = ColorMode.COLOR_TEMP
            if hasattr(self.record.state, "aidot_color_mode"):
                self.record.state.aidot_color_mode = AIDOT_COLOR_MODE_WHITE
        elif hs_color is not None:
            self._color_mode = ColorMode.HS
            if hasattr(self.record.state, "aidot_color_mode"):
                self.record.state.aidot_color_mode = AIDOT_COLOR_MODE_COLOR
        if self._separate_hsl_brightness:
            lightness = None if brightness is None else brightness_to_lightness(brightness)
            hsl_lightness: int | None = None
            hue: int | None = None
            saturation: int | None = None
            if hs_color is not None:
                hsl_lightness, hue, saturation = hs_to_aidot_hsl(hs_color[0], hs_color[1])
            await self.coordinator.async_turn_on(
                self.record.subentry_id,
                lightness=lightness,
                hsl_lightness=hsl_lightness,
                kelvin=kelvin,
                hue=hue,
                saturation=saturation,
                preserve_hsl_color=False,
                transition_ms=transition_ms(kwargs),
            )
            return
        if brightness is not None and ATTR_COLOR_TEMP_KELVIN not in kwargs and hs_color is None:
            if self._color_mode == ColorMode.HS:
                hs_color = self.hs_color
            elif self._color_mode == ColorMode.COLOR_TEMP:
                kelvin = self.record.state.kelvin
        use_hsl_scale = self._color_mode == ColorMode.HS and (
            hs_color is not None or brightness is not None
        )
        lightness = (
            None
            if brightness is None
            else (
                brightness_to_hsl_lightness(brightness)
                if use_hsl_scale
                else brightness_to_lightness(brightness)
            )
        )
        await self.coordinator.async_turn_on(
            self.record.subentry_id,
            lightness=lightness,
            kelvin=kelvin,
            hue=None if hs_color is None else round(hs_color[0] * 65535 / 360) % 65536,
            saturation=None if hs_color is None else round(hs_color[1] * 65535 / 100),
            preserve_hsl_color=self._color_mode == ColorMode.HS,
            transition_ms=transition_ms(kwargs),
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_turn_off(
            self.record.subentry_id, transition_ms=transition_ms(kwargs)
        )
