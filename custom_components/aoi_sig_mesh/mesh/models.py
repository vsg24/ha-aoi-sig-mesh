"""Model IDs, opcodes and Generic/Light/Health model messages (Mesh Model spec)."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .errors import MalformedPDUError

MODEL_CONFIG_SERVER = 0x0000
MODEL_HEALTH_SERVER = 0x0002
MODEL_GENERIC_ONOFF_SERVER = 0x1000
MODEL_LIGHT_LIGHTNESS_SERVER = 0x1300
MODEL_LIGHT_CTL_SERVER = 0x1303
MODEL_LIGHT_CTL_TEMP_SERVER = 0x1306
MODEL_LIGHT_HSL_SERVER = 0x1307

OP_HEALTH_ATTENTION_GET = 0x8004
OP_HEALTH_ATTENTION_SET = 0x8005
OP_HEALTH_ATTENTION_SET_UNACK = 0x8006
OP_HEALTH_ATTENTION_STATUS = 0x8007

OP_ONOFF_GET = 0x8201
OP_ONOFF_SET = 0x8202
OP_ONOFF_SET_UNACK = 0x8203
OP_ONOFF_STATUS = 0x8204

OP_LIGHTNESS_GET = 0x824B
OP_LIGHTNESS_SET = 0x824C
OP_LIGHTNESS_SET_UNACK = 0x824D
OP_LIGHTNESS_STATUS = 0x824E

OP_CTL_GET = 0x825D
OP_CTL_SET = 0x825E
OP_CTL_SET_UNACK = 0x825F
OP_CTL_STATUS = 0x8260
OP_CTL_TEMP_GET = 0x8261
OP_CTL_TEMP_RANGE_GET = 0x8262
OP_CTL_TEMP_RANGE_STATUS = 0x8263
OP_CTL_TEMP_SET = 0x8264
OP_CTL_TEMP_SET_UNACK = 0x8265
OP_CTL_TEMP_STATUS = 0x8266
OP_HSL_GET = 0x826D
OP_HSL_SET = 0x8276
OP_HSL_SET_UNACK = 0x8277
OP_HSL_STATUS = 0x8278
OP_HSL_TARGET_STATUS = 0x8279

# AiDot / Telink vendor model (0x0211:0000) property Set/Get/Status opcodes (F0/F1/F2 11 02).
OP_AIDOT_VENDOR_SET = 0xF01102
OP_AIDOT_VENDOR_GET = 0xF11102
OP_AIDOT_VENDOR_STATUS = 0xF21102
AIDOT_PROP_VERSION = 0x0000
AIDOT_PROP_COLOR_MODE = 0x0100
AIDOT_PROP_EFFECT_MODE = 0x0101
AIDOT_PROP_SWITCH_DETECTION_MODE = 0x010B
AIDOT_PROP_ENERGY_SAVE_MODE = 0x0203
AIDOT_PROP_CUSTOM_EFFECT_MODE = 0x020A
AIDOT_PROP_DEVICE_STATUS_NOTIFY = 0x0302
AIDOT_PROP_DETECTION_MODE_NEW = 0x0303
AIDOT_PROP_ILLUMINATION_STATE = 0x0306
AIDOT_PROP_BATTERY = 0x1000
BATTERY_MAX = 100
DEFAULT_ENERGY_SAVE_FACTOR = 80  # 0.8 * 100, default factor used by AiDot app

# AiDot custom effect types (property 0x020A) and palette indices (row 0 = L 50%, H=col*12).
AIDOT_EFFECT_TYPE_BREATHE = 0
AIDOT_EFFECT_TYPE_GRADUAL = 1
AIDOT_EFFECT_TYPE_RANDOM = 2


@dataclass(frozen=True)
class AidotEffect:
    """Native dynamic effect definition encoded for AiDot property 0x020A."""

    slot_id: int
    name: str
    mode: int  # 0=breathe, 1=gradual, 2=random
    speed: int  # speed index (0=1s, 1=3s, 2=5s, 3=10s)
    # Each step is (is_cct, value, dimming_pct):
    # - is_cct=False: value is AiDot 7-bit palette index (1=Red, 3=Orange, 6=Yellow, 11=Green,
    #   16=Cyan, 21=Blue, 24=Purple, 26=Magenta)
    # - is_cct=True: value is kelvin // 100 (27=2700K, 65=6500K)
    steps: tuple[tuple[bool, int, int], ...]


AIDOT_EFFECTS: tuple[AidotEffect, ...] = (
    AidotEffect(
        slot_id=7,
        name="Rainbow",
        mode=AIDOT_EFFECT_TYPE_GRADUAL,
        speed=1,
        steps=(
            (False, 1, 100),
            (False, 6, 100),
            (False, 11, 100),
            (False, 16, 100),
            (False, 21, 100),
            (False, 26, 100),
        ),
    ),
    AidotEffect(
        slot_id=8,
        name="Sunset",
        mode=AIDOT_EFFECT_TYPE_GRADUAL,
        speed=2,
        steps=((False, 1, 100), (False, 3, 100), (True, 27, 100)),
    ),
    AidotEffect(
        slot_id=9,
        name="Ocean",
        mode=AIDOT_EFFECT_TYPE_GRADUAL,
        speed=2,
        steps=((False, 21, 100), (False, 16, 100), (True, 65, 100)),
    ),
    AidotEffect(
        slot_id=10,
        name="Forest",
        mode=AIDOT_EFFECT_TYPE_GRADUAL,
        speed=2,
        steps=((False, 11, 100), (False, 6, 100), (True, 27, 100)),
    ),
    AidotEffect(
        slot_id=11,
        name="Warm Breath",
        mode=AIDOT_EFFECT_TYPE_BREATHE,
        speed=1,
        steps=((True, 27, 100),),
    ),
    AidotEffect(
        slot_id=12,
        name="Color Breath",
        mode=AIDOT_EFFECT_TYPE_BREATHE,
        speed=1,
        steps=((False, 1, 100), (False, 11, 100), (False, 21, 100), (False, 24, 100)),
    ),
    AidotEffect(
        slot_id=13,
        name="Christmas",
        mode=AIDOT_EFFECT_TYPE_GRADUAL,
        speed=1,
        steps=((False, 1, 100), (False, 11, 100), (True, 27, 100)),
    ),
    AidotEffect(
        slot_id=14,
        name="Halloween",
        mode=AIDOT_EFFECT_TYPE_GRADUAL,
        speed=1,
        steps=((False, 3, 100), (False, 24, 100), (False, 1, 100)),
    ),
    AidotEffect(
        slot_id=15,
        name="Party",
        mode=AIDOT_EFFECT_TYPE_RANDOM,
        speed=0,
        steps=(
            (False, 1, 100),
            (False, 3, 100),
            (False, 6, 100),
            (False, 11, 100),
            (False, 16, 100),
            (False, 21, 100),
            (False, 24, 100),
            (False, 26, 100),
        ),
    ),
)
AIDOT_EFFECTS_BY_NAME: dict[str, AidotEffect] = {e.name: e for e in AIDOT_EFFECTS}
AIDOT_EFFECTS_BY_SLOT: dict[int, AidotEffect] = {e.slot_id: e for e in AIDOT_EFFECTS}
AIDOT_EFFECT_NAMES: tuple[str, ...] = tuple(e.name for e in AIDOT_EFFECTS)

# AiDot detection mode IDs (shared across solar spotlights and outdoor lights).
AIDOT_DETECTION_MODES: dict[int, str] = {
    0: "off",
    1: "luminance",
    2: "motion",
    3: "motion_spotlight",
    4: "light",
    5: "night_light",
    6: "security",
    7: "luminance_lawn",
    8: "motion_lawn",
    9: "solar_motion",
    10: "solar_luminance",
    11: "solar_light",
}
AIDOT_DETECTION_MODE_CODES: dict[str, int] = {
    name: code for code, name in AIDOT_DETECTION_MODES.items()
}
AIDOT_SOLAR_DETECTION_OPTIONS: tuple[str, ...] = (
    "solar_luminance",
    "solar_light",
)

KELVIN_MIN = 800
KELVIN_MAX = 20000
LIGHTNESS_MAX = 0xFFFF


def encode_opcode(opcode: int) -> bytes:
    """Encode a 1-, 2- or 3-byte opcode (0x7F is reserved)."""
    if 0 <= opcode < 0x7F:
        return bytes([opcode])
    if 0x8000 <= opcode <= 0xBFFF:
        return opcode.to_bytes(2, "big")
    if 0xC00000 <= opcode <= 0xFFFFFF:
        return opcode.to_bytes(3, "big")
    raise ValueError(f"invalid opcode 0x{opcode:X}")


def parse_opcode(access: bytes) -> tuple[int, bytes]:
    """Split an access payload into (opcode, params)."""
    if not access:
        raise MalformedPDUError("empty access payload")
    first = access[0]
    if first == 0x7F:
        raise MalformedPDUError("reserved opcode 0x7F")
    size = 1 if first < 0x80 else 2 if first < 0xC0 else 3
    if len(access) < size:
        raise MalformedPDUError("truncated opcode")
    return int.from_bytes(access[:size], "big"), bytes(access[size:])


_STEP_MS = (100, 1_000, 10_000, 600_000)
_MAX_STEPS = 0x3E
_UNKNOWN_STEPS = 0x3F


def encode_transition(ms: int) -> int:
    """Encode a duration as the Generic Default Transition Time byte (rounding up)."""
    if ms <= 0:
        return 0
    for resolution, step_ms in enumerate(_STEP_MS):
        steps = -(-ms // step_ms)
        if steps <= _MAX_STEPS:
            return (resolution << 6) | steps
    return (3 << 6) | _MAX_STEPS


def decode_transition(value: int) -> int | None:
    """Decode a transition-time byte to milliseconds; None when the value is 'unknown'."""
    steps = value & 0x3F
    if steps == _UNKNOWN_STEPS:
        return None
    return steps * _STEP_MS[value >> 6]


def _tail(transition_ms: int | None, delay_ms: int) -> bytes:
    if transition_ms is None:
        return b""
    return bytes([encode_transition(transition_ms), min(max(delay_ms, 0) // 5, 0xFF)])


def _check_lightness(lightness: int) -> None:
    if not 0 <= lightness <= LIGHTNESS_MAX:
        raise ValueError(f"lightness {lightness} out of range 0-{LIGHTNESS_MAX}")


def _check_kelvin(kelvin: int) -> None:
    if not KELVIN_MIN <= kelvin <= KELVIN_MAX:
        raise ValueError(f"temperature {kelvin} K out of range {KELVIN_MIN}-{KELVIN_MAX}")


def _check_hsl(value: int, name: str) -> None:
    if not 0 <= value <= LIGHTNESS_MAX:
        raise ValueError(f"{name} {value} out of range 0-{LIGHTNESS_MAX}")


def onoff_get() -> bytes:
    return encode_opcode(OP_ONOFF_GET)


def onoff_set(
    on: bool, tid: int, *, transition_ms: int | None = None, delay_ms: int = 0, ack: bool = True
) -> bytes:
    opcode = OP_ONOFF_SET if ack else OP_ONOFF_SET_UNACK
    return (
        encode_opcode(opcode) + bytes([1 if on else 0, tid & 0xFF]) + _tail(transition_ms, delay_ms)
    )


def lightness_get() -> bytes:
    return encode_opcode(OP_LIGHTNESS_GET)


def lightness_set(
    lightness: int,
    tid: int,
    *,
    transition_ms: int | None = None,
    delay_ms: int = 0,
    ack: bool = True,
) -> bytes:
    _check_lightness(lightness)
    opcode = OP_LIGHTNESS_SET if ack else OP_LIGHTNESS_SET_UNACK
    return (
        encode_opcode(opcode)
        + struct.pack("<HB", lightness, tid & 0xFF)
        + _tail(transition_ms, delay_ms)
    )


def ctl_get() -> bytes:
    return encode_opcode(OP_CTL_GET)


def ctl_set(
    lightness: int,
    kelvin: int,
    tid: int,
    *,
    delta_uv: int = 0,
    transition_ms: int | None = None,
    delay_ms: int = 0,
    ack: bool = True,
) -> bytes:
    _check_lightness(lightness)
    _check_kelvin(kelvin)
    opcode = OP_CTL_SET if ack else OP_CTL_SET_UNACK
    return (
        encode_opcode(opcode)
        + struct.pack("<HHhB", lightness, kelvin, delta_uv, tid & 0xFF)
        + _tail(transition_ms, delay_ms)
    )


def ctl_temperature_get() -> bytes:
    return encode_opcode(OP_CTL_TEMP_GET)


def ctl_temperature_set(
    kelvin: int,
    tid: int,
    *,
    delta_uv: int = 0,
    transition_ms: int | None = None,
    delay_ms: int = 0,
    ack: bool = True,
) -> bytes:
    _check_kelvin(kelvin)
    opcode = OP_CTL_TEMP_SET if ack else OP_CTL_TEMP_SET_UNACK
    return (
        encode_opcode(opcode)
        + struct.pack("<HhB", kelvin, delta_uv, tid & 0xFF)
        + _tail(transition_ms, delay_ms)
    )


def hsl_get() -> bytes:
    return encode_opcode(OP_HSL_GET)


def hsl_set(
    lightness: int,
    hue: int,
    saturation: int,
    tid: int,
    *,
    transition_ms: int | None = None,
    delay_ms: int = 0,
    ack: bool = True,
) -> bytes:
    _check_lightness(lightness)
    _check_hsl(hue, "hue")
    _check_hsl(saturation, "saturation")
    opcode = OP_HSL_SET if ack else OP_HSL_SET_UNACK
    return (
        encode_opcode(opcode)
        + struct.pack("<HHHB", lightness, hue, saturation, tid & 0xFF)
        + _tail(transition_ms, delay_ms)
    )


def ctl_temperature_range_get() -> bytes:
    return encode_opcode(OP_CTL_TEMP_RANGE_GET)


def health_attention_set(seconds: int, *, ack: bool = False) -> bytes:
    opcode = OP_HEALTH_ATTENTION_SET if ack else OP_HEALTH_ATTENTION_SET_UNACK
    return encode_opcode(opcode) + bytes([min(max(seconds, 0), 0xFF)])


def aidot_battery_get(tid: int) -> bytes:
    """Query AiDot / Linkind solar spotlight battery state (vendor property 0x1000)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack("<BH", tid & 0xFF, AIDOT_PROP_BATTERY)


def aidot_illumination_get(tid: int) -> bytes:
    """Query AiDot solar panel illumination state (vendor property 0x0306)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack(
        "<BH", tid & 0xFF, AIDOT_PROP_ILLUMINATION_STATE
    )


def aidot_detection_mode_get(tid: int) -> bytes:
    """Query AiDot current detection mode (new protocol, vendor property 0x0303)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack(
        "<BHB", tid & 0xFF, AIDOT_PROP_DETECTION_MODE_NEW, 0x00
    )


def aidot_detection_mode_set(tid: int, mode: int) -> bytes:
    """Set AiDot current detection mode (new protocol, vendor property 0x0303)."""
    if not 0 <= mode <= 0x7F:
        raise ValueError(f"detection mode {mode} out of range 0-127")
    return encode_opcode(OP_AIDOT_VENDOR_SET) + struct.pack(
        "<BHB", tid & 0xFF, AIDOT_PROP_DETECTION_MODE_NEW, 0x80 | mode
    )


def aidot_energy_save_get(tid: int) -> bytes:
    """Query AiDot energy-saving mode (vendor property 0x0203)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack(
        "<BH", tid & 0xFF, AIDOT_PROP_ENERGY_SAVE_MODE
    )


def aidot_energy_save_set(
    tid: int, enabled: bool, factor: int = DEFAULT_ENERGY_SAVE_FACTOR
) -> bytes:
    """Set AiDot energy-saving mode (vendor property 0x0203)."""
    clamped = max(0, min(100, int(factor)))
    return encode_opcode(OP_AIDOT_VENDOR_SET) + struct.pack(
        "<BHBB", tid & 0xFF, AIDOT_PROP_ENERGY_SAVE_MODE, 1 if enabled else 0, clamped
    )


def aidot_version_get(tid: int) -> bytes:
    """Query AiDot firmware and protocol version (vendor property 0x0000)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack("<BH", tid & 0xFF, AIDOT_PROP_VERSION)


def aidot_color_mode_get(tid: int) -> bytes:
    """Query AiDot active color mode (vendor property 0x0100)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack(
        "<BH", tid & 0xFF, AIDOT_PROP_COLOR_MODE
    )


def aidot_custom_effect_get(tid: int) -> bytes:
    """Query AiDot active custom effect mode (vendor property 0x020A)."""
    return encode_opcode(OP_AIDOT_VENDOR_GET) + struct.pack(
        "<BH", tid & 0xFF, AIDOT_PROP_CUSTOM_EFFECT_MODE
    )


def aidot_custom_effect_set(tid: int, effect: AidotEffect, *, dimming: int | None = None) -> bytes:
    """Start an AiDot native dynamic effect (vendor property 0x020A)."""
    count = len(effect.steps)
    if not 1 <= count <= 15:
        raise ValueError(f"effect step count {count} out of range 1-15")
    type_and_count = ((effect.mode & 0x0F) << 4) | (count & 0x0F)
    body = bytearray(
        struct.pack(
            "<BHBBB",
            tid & 0xFF,
            AIDOT_PROP_CUSTOM_EFFECT_MODE,
            effect.slot_id & 0xFF,
            type_and_count,
            effect.speed & 0xFF,
        )
    )
    for is_cct, color_val, step_dim in effect.steps:
        color_byte = ((1 if is_cct else 0) << 7) | (color_val & 0x7F)
        dim_byte = max(1, min(100, int(step_dim if dimming is None else dimming)))
        body.append(color_byte)
        body.append(dim_byte)
    return encode_opcode(OP_AIDOT_VENDOR_SET) + bytes(body)


@dataclass(frozen=True)
class VersionStatus:
    """Firmware and protocol version reported by AiDot vendor property 0x0000."""

    version: str
    protocol_version: int | None = None


@dataclass(frozen=True)
class BatteryStatus:
    """Battery percentage and optional charging/external-power flags from an AiDot node."""

    level: int
    charging: bool | None = None
    external_power: bool | None = None


@dataclass(frozen=True)
class EnergySaveStatus:
    """Energy-saving enable flag and brightness/power saving factor (0-100)."""

    enabled: bool
    factor: int | None = None


@dataclass(frozen=True)
class DeviceStatusNotify:
    """Unsolicited AiDot state push (property 0x0302): mode, power, brightness, and CCT/RGB."""

    mode: int  # 1 = White/CCT, 2 = Color/RGB
    on: bool
    brightness_pct: int  # 0..100
    kelvin: int | None = None
    rgb: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class OnOffStatus:
    present: bool
    target: bool | None
    remaining_ms: int | None


@dataclass(frozen=True)
class LightnessStatus:
    present: int
    target: int | None
    remaining_ms: int | None


@dataclass(frozen=True)
class CTLStatus:
    present_lightness: int
    present_kelvin: int
    target_lightness: int | None
    target_kelvin: int | None
    remaining_ms: int | None


@dataclass(frozen=True)
class CTLTemperatureStatus:
    present_kelvin: int
    present_delta_uv: int
    target_kelvin: int | None
    target_delta_uv: int | None
    remaining_ms: int | None


@dataclass(frozen=True)
class CTLTemperatureRangeStatus:
    status_code: int
    min_kelvin: int
    max_kelvin: int


@dataclass(frozen=True)
class HSLStatus:
    present_lightness: int
    present_hue: int
    present_saturation: int
    target_lightness: int | None
    target_hue: int | None
    target_saturation: int | None
    remaining_ms: int | None


def _bad_length(name: str, params: bytes) -> MalformedPDUError:
    return MalformedPDUError(f"{name} with {len(params)} parameter bytes")


def parse_onoff_status(params: bytes) -> OnOffStatus:
    if len(params) == 1:
        return OnOffStatus(bool(params[0]), None, None)
    if len(params) == 3:
        return OnOffStatus(bool(params[0]), bool(params[1]), decode_transition(params[2]))
    raise _bad_length("Generic OnOff Status", params)


def parse_lightness_status(params: bytes) -> LightnessStatus:
    if len(params) == 2:
        return LightnessStatus(struct.unpack("<H", params)[0], None, None)
    if len(params) == 5:
        present, target, remaining = struct.unpack("<HHB", params)
        return LightnessStatus(present, target, decode_transition(remaining))
    raise _bad_length("Light Lightness Status", params)


def parse_ctl_status(params: bytes) -> CTLStatus:
    if len(params) == 4:
        lightness, kelvin = struct.unpack("<HH", params)
        return CTLStatus(lightness, kelvin, None, None, None)
    if len(params) == 9:
        lightness, kelvin, t_lightness, t_kelvin, remaining = struct.unpack("<HHHHB", params)
        return CTLStatus(lightness, kelvin, t_lightness, t_kelvin, decode_transition(remaining))
    raise _bad_length("Light CTL Status", params)


def parse_ctl_temperature_status(params: bytes) -> CTLTemperatureStatus:
    if len(params) == 4:
        kelvin, delta_uv = struct.unpack("<Hh", params)
        return CTLTemperatureStatus(kelvin, delta_uv, None, None, None)
    if len(params) == 9:
        kelvin, delta_uv, t_kelvin, t_delta_uv, remaining = struct.unpack("<HhHhB", params)
        return CTLTemperatureStatus(
            kelvin, delta_uv, t_kelvin, t_delta_uv, decode_transition(remaining)
        )
    raise _bad_length("Light CTL Temperature Status", params)


def parse_hsl_status(params: bytes) -> HSLStatus:
    if len(params) == 6:
        lightness, hue, saturation = struct.unpack("<HHH", params)
        return HSLStatus(lightness, hue, saturation, None, None, None, None)
    if len(params) == 7:
        lightness, hue, saturation, remaining = struct.unpack("<HHHB", params)
        return HSLStatus(lightness, hue, saturation, None, None, None, decode_transition(remaining))
    raise _bad_length("Light HSL Status", params)


def parse_ctl_temperature_range_status(params: bytes) -> CTLTemperatureRangeStatus:
    if len(params) != 5:
        raise _bad_length("Light CTL Temperature Range Status", params)
    return CTLTemperatureRangeStatus(*struct.unpack("<BHH", params))


def parse_attention_status(params: bytes) -> int:
    if len(params) != 1:
        raise _bad_length("Health Attention Status", params)
    return params[0]


def parse_aidot_battery_status(params: bytes) -> BatteryStatus | None:
    """Parse an AiDot vendor status payload for battery property 0x1000; None for other properties.

    Wire format after the 3-byte opcode (0xF21102):
    ``[tid, prop_lo, prop_hi, status, type, data_len, level, (flags)]``.
    """
    if len(params) < 7:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_BATTERY:
        return None
    if params[3] != 0:
        return None
    data_len = params[5]
    if data_len < 1 or len(params) < 6 + data_len:
        return None
    level = params[6]
    if level > BATTERY_MAX:
        return None
    charging: bool | None = None
    external_power: bool | None = None
    if data_len >= 2:
        flags = params[7]
        charging = bool(flags & 0x01)
        external_power = bool(flags & 0x02)
    return BatteryStatus(level=level, charging=charging, external_power=external_power)


def parse_aidot_illumination_status(params: bytes) -> bool | None:
    """Parse AiDot illumination status (property 0x0306, no status byte): True when bright.

    SL5C firmware sets bit 0 = 1 when dark (dusk triggered) and 0 when ambient light is detected.
    """
    if len(params) < 4:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_ILLUMINATION_STATE:
        return None
    return not bool(params[3] & 0x01)


def parse_aidot_detection_mode_status(params: bytes) -> int | None:
    """Parse AiDot detection mode status (property 0x0303 or legacy 0x010B); None if unrelated."""
    if len(params) < 4:
        return None
    prop_id = int.from_bytes(params[1:3], "little")
    if prop_id == AIDOT_PROP_DETECTION_MODE_NEW:
        # Fixed-length without status byte: [tid, 0x03, 0x03, mode] (1-byte mode response).
        if len(params) == 4:
            return params[3] & 0x7F
        return None
    if (
        prop_id == AIDOT_PROP_SWITCH_DETECTION_MODE
        and len(params) >= 7
        and params[3] == 0
        and params[5] >= 1
    ):
        # TLV with status byte: [tid, 0x0B, 0x01, status, type, len, mode]
        return params[6] & 0x7F
    return None


def parse_aidot_energy_save_status(params: bytes) -> EnergySaveStatus | None:
    """Parse AiDot energy-saving mode status (property 0x0203, with status byte)."""
    if len(params) < 5:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_ENERGY_SAVE_MODE:
        return None
    if params[3] != 0:
        return None
    enabled = bool(params[4])
    factor = params[5] if len(params) >= 6 else None
    return EnergySaveStatus(enabled=enabled, factor=factor)


def parse_aidot_version_status(params: bytes) -> VersionStatus | None:
    """Parse AiDot firmware version status (property 0x0000, TLV with status byte)."""
    if len(params) < 9:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_VERSION:
        return None
    if params[3] != 0:
        return None
    data_len = params[5]
    if data_len < 3 or len(params) < 6 + data_len:
        return None
    major, minor, patch = params[6], params[7], params[8]
    proto = params[9] if data_len >= 4 else None
    return VersionStatus(version=f"{major}.{minor}.{patch}", protocol_version=proto)


def parse_aidot_color_mode_status(params: bytes) -> int | None:
    """Parse AiDot active color mode status (property 0x0100, TLV with status byte)."""
    if len(params) < 7:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_COLOR_MODE:
        return None
    if params[3] != 0:
        return None
    data_len = params[5]
    if data_len < 1 or len(params) < 6 + data_len:
        return None
    return params[6]


def parse_aidot_custom_effect_status(params: bytes) -> int | None:
    """Parse AiDot active custom effect slot ID (property 0x020A); 0 means no effect."""
    if len(params) < 5:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_CUSTOM_EFFECT_MODE:
        return None
    if params[3] != 0:
        return None
    return params[4]


def parse_aidot_device_status_notify(params: bytes) -> DeviceStatusNotify | None:
    """Parse unsolicited AiDot device status push (property 0x0302).

    Wire format after 0xF21102:
    - White/CCT: ``[tid, 0x02, 0x03, 0x01, (on<<7)|dim_pct, kelvin_lo, kelvin_hi]``
    - Color/RGB: ``[tid, 0x02, 0x03, 0x02, (on<<7)|dim_pct, r, g, b]``
    """
    if len(params) < 5:
        return None
    if int.from_bytes(params[1:3], "little") != AIDOT_PROP_DEVICE_STATUS_NOTIFY:
        return None
    mode = params[3]
    flags = params[4]
    on = bool(flags & 0x80)
    brightness_pct = min(100, flags & 0x7F)
    kelvin: int | None = None
    rgb: tuple[int, int, int] | None = None
    if mode == 1 and len(params) >= 7:
        kelvin = int.from_bytes(params[5:7], "little")
    elif mode == 2 and len(params) >= 8:
        rgb = (params[5], params[6], params[7])
    return DeviceStatusNotify(
        mode=mode,
        on=on,
        brightness_pct=brightness_pct,
        kelvin=kelvin,
        rgb=rgb,
    )
