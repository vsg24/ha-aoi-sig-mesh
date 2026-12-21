"""Vendor behaviour flags, keyed by (CID, PID). A CID-only entry (PID None) is a wildcard."""

from __future__ import annotations

import enum


class Quirk(enum.Flag):
    NONE = 0
    OFF_VIA_ONOFF = enum.auto()  # turn off with Generic OnOff OFF instead of Lightness 0
    ON_BEFORE_SET = enum.auto()  # a Lightness/CTL/HSL Set while off is ignored: send OnOff ON first
    IGNORE_VENDOR_OPCODES = enum.auto()  # drop vendor messages (Tuya time requests) quietly
    BLINK_FOR_IDENTIFY = enum.auto()  # blink via OnOff directly instead of Health Attention
    AIDOT_BATTERY = enum.auto()  # query battery level via AiDot vendor property 0x1000
    AIDOT_SOLAR = enum.auto()  # solar light sensor, detection mode, and energy-save mode
    SEPARATE_HSL_BRIGHTNESS = (
        enum.auto()
    )  # HSL sets full-brightness color; Lightness sets 0..65535 dimmer
    AIDOT_EFFECTS = (
        enum.auto()
    )  # AiDot vendor firmware version (0x0000), color mode (0x0100), effects (0x020A)


CID_TUYA = 0x07D0

# AiDot / Linkind SL5C (PHYPLUS PHY6212):
# - Lightness 0 dims to minimum instead of turning off: Generic OnOff OFF is required.
# - Lightness/CTL/HSL Set while off is ignored: send Generic OnOff ON first.
# - Health Attention ACKs without a visible blink: blink via OnOff directly.
# - Color uses full-brightness RGB->HSL via Light HSL (0x1307); brightness uses Lightness (0x1300).
CID_AIDOT = 0x0504
AIDOT_SOLAR_SPOTLIGHTS_SL5C = (CID_AIDOT, 0x6212)
AIDOT_QUIRKS = (
    Quirk.OFF_VIA_ONOFF
    | Quirk.ON_BEFORE_SET
    | Quirk.IGNORE_VENDOR_OPCODES
    | Quirk.BLINK_FOR_IDENTIFY
    | Quirk.SEPARATE_HSL_BRIGHTNESS
    | Quirk.AIDOT_EFFECTS
)

QUIRKS: dict[tuple[int, int | None], Quirk] = {
    (CID_TUYA, None): Quirk.OFF_VIA_ONOFF | Quirk.ON_BEFORE_SET | Quirk.IGNORE_VENDOR_OPCODES,
    (CID_AIDOT, None): AIDOT_QUIRKS,
    AIDOT_SOLAR_SPOTLIGHTS_SL5C: AIDOT_QUIRKS | Quirk.AIDOT_BATTERY | Quirk.AIDOT_SOLAR,
}

VENDOR_OPCODE_MIN = 0xC00000


def quirks_for(cid: int | None, pid: int | None) -> Quirk:
    """Flags for a node: an exact (CID, PID) entry wins over the CID wildcard."""
    if cid is None:
        return Quirk.NONE
    if pid is not None and (cid, pid) in QUIRKS:
        return QUIRKS[(cid, pid)]
    return QUIRKS.get((cid, None), Quirk.NONE)


def is_vendor_opcode(opcode: int) -> bool:
    """3-byte opcodes belong to vendor models."""
    return opcode >= VENDOR_OPCODE_MIN
