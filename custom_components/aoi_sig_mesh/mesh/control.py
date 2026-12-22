"""Node state from status messages, and the commands that drive a light or plug."""

from __future__ import annotations

import asyncio
import colorsys
import contextlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from .config import OP_NODE_RESET_STATUS, config_node_reset
from .errors import MalformedPDUError, MeshError, MeshTimeout
from .models import (
    DEFAULT_ENERGY_SAVE_FACTOR,
    OP_AIDOT_VENDOR_STATUS,
    OP_CTL_STATUS,
    OP_CTL_TEMP_STATUS,
    OP_HEALTH_ATTENTION_STATUS,
    OP_HSL_STATUS,
    OP_LIGHTNESS_STATUS,
    OP_ONOFF_STATUS,
    AidotEffect,
    aidot_battery_get,
    aidot_color_mode_get,
    aidot_custom_effect_set,
    aidot_detection_mode_get,
    aidot_detection_mode_set,
    aidot_energy_save_get,
    aidot_energy_save_set,
    aidot_illumination_get,
    aidot_version_get,
    ctl_get,
    ctl_set,
    ctl_temperature_set,
    health_attention_set,
    hsl_get,
    hsl_set,
    lightness_get,
    lightness_set,
    onoff_get,
    onoff_set,
    parse_aidot_battery_status,
    parse_aidot_color_mode_status,
    parse_aidot_custom_effect_status,
    parse_aidot_detection_mode_status,
    parse_aidot_device_status_notify,
    parse_aidot_energy_save_status,
    parse_aidot_illumination_status,
    parse_aidot_version_status,
    parse_ctl_status,
    parse_ctl_temperature_status,
    parse_hsl_status,
    parse_lightness_status,
    parse_onoff_status,
)
from .node import (
    ROLE_CTL,
    ROLE_CTL_TEMP,
    ROLE_HEALTH,
    ROLE_HSL,
    ROLE_LIGHTNESS,
    ROLE_ONOFF,
    MeshNode,
)
from .proxy import AccessMessage, ProxyLink
from .quirks import Quirk

ATTENTION_SECONDS = 5
ATTENTION_TIMEOUT = 1.0  # per attempt, two attempts: identify falls back to a blink quickly
BLINKS = 3
BLINK_INTERVAL = 1.0  # read at call time, so tests can shorten it
TID_WINDOW = 6.0  # seconds: a repeated src+dst+TID inside it is a retransmission


@dataclass
class NodeState:
    """What we believe a node is doing. None means not known yet."""

    on: bool | None = None
    lightness: int | None = None  # last non-zero lightness, kept while off
    kelvin: int | None = None
    hue: int | None = None
    saturation: int | None = None
    hsl_lightness: int | None = None  # HSL lightness (0x8000..0xFFFF for full-brightness color)
    battery: int | None = None  # 0..100 percent for battery/solar nodes
    charging: bool | None = None
    external_power: bool | None = None
    solar_light: bool | None = None
    detection_mode: int | None = None
    energy_save: bool | None = None
    energy_save_factor: int | None = None
    firmware_version: str | None = None
    protocol_version: int | None = None
    aidot_color_mode: int | None = None
    effect_slot: int | None = None


@dataclass(frozen=True)
class StatusUpdate:
    remaining_ms: int | None


def _level(present: int, target: int | None) -> int:
    return present if target is None else target


def _apply_lightness(state: NodeState, lightness: int, *, update_power: bool = True) -> None:
    if lightness == 0:
        if update_power:
            state.on = False
    else:
        if update_power:
            state.on = True
        state.lightness = lightness


STATUS_ROLES = {
    OP_ONOFF_STATUS: ROLE_ONOFF,
    OP_LIGHTNESS_STATUS: ROLE_LIGHTNESS,
    OP_CTL_STATUS: ROLE_CTL,
    OP_CTL_TEMP_STATUS: ROLE_CTL_TEMP,
    OP_HSL_STATUS: ROLE_HSL,
}


def status_is_for(node: MeshNode, message: AccessMessage) -> bool:
    """True when the status comes from the element that hosts its model on ``node``.

    A status names no model, only its source element: an OnOff Status from a second element
    is about that element's own OnOff server, not the node's light. Commands for a role go
    to the same address (``models.get(role, unicast)``), so its answers always pass.
    """
    role = STATUS_ROLES.get(message.opcode)
    return role is None or node.models.get(role, node.unicast) == message.src


def apply_status(
    state: NodeState,
    message: AccessMessage,
    *,
    onoff_authoritative: bool = False,
    separate_hsl_brightness: bool = False,
) -> StatusUpdate | None:
    """Fold one status message into ``state``. Returns None for anything that is not a status.

    During a transition the target value wins, so the UI shows where the node is heading.
    Lightness 0 means off when no authoritative OnOff model is available; the last non-zero
    lightness is kept for the next turn-on.
    """
    try:
        if message.opcode == OP_ONOFF_STATUS:
            onoff = parse_onoff_status(message.params)
            state.on = onoff.present if onoff.target is None else onoff.target
            return StatusUpdate(onoff.remaining_ms)
        if message.opcode == OP_LIGHTNESS_STATUS:
            light = parse_lightness_status(message.params)
            _apply_lightness(
                state, _level(light.present, light.target), update_power=not onoff_authoritative
            )
            return StatusUpdate(light.remaining_ms)
        if message.opcode == OP_CTL_STATUS:
            ctl = parse_ctl_status(message.params)
            _apply_lightness(
                state,
                _level(ctl.present_lightness, ctl.target_lightness),
                update_power=not onoff_authoritative,
            )
            state.kelvin = _level(ctl.present_kelvin, ctl.target_kelvin)
            return StatusUpdate(ctl.remaining_ms)
        if message.opcode == OP_CTL_TEMP_STATUS:
            temp = parse_ctl_temperature_status(message.params)
            state.kelvin = _level(temp.present_kelvin, temp.target_kelvin)
            return StatusUpdate(temp.remaining_ms)
        if message.opcode == OP_HSL_STATUS:
            hsl = parse_hsl_status(message.params)
            hsl_lightness = _level(hsl.present_lightness, hsl.target_lightness)
            state.hsl_lightness = hsl_lightness
            if not separate_hsl_brightness:
                _apply_lightness(
                    state,
                    hsl_lightness,
                    update_power=not onoff_authoritative,
                )
            state.hue = _level(hsl.present_hue, hsl.target_hue)
            state.saturation = _level(hsl.present_saturation, hsl.target_saturation)
            return StatusUpdate(hsl.remaining_ms)
        if message.opcode == OP_AIDOT_VENDOR_STATUS:
            battery = parse_aidot_battery_status(message.params)
            if battery is not None:
                state.battery = battery.level
                state.charging = battery.charging
                state.external_power = battery.external_power
                return StatusUpdate(None)
            solar_light = parse_aidot_illumination_status(message.params)
            if solar_light is not None:
                state.solar_light = solar_light
                return StatusUpdate(None)
            detection_mode = parse_aidot_detection_mode_status(message.params)
            if detection_mode is not None:
                state.detection_mode = detection_mode
                return StatusUpdate(None)
            energy_save = parse_aidot_energy_save_status(message.params)
            if energy_save is not None:
                state.energy_save = energy_save.enabled
                if energy_save.factor is not None:
                    state.energy_save_factor = energy_save.factor
                return StatusUpdate(None)
            version = parse_aidot_version_status(message.params)
            if version is not None:
                state.firmware_version = version.version
                if version.protocol_version is not None:
                    state.protocol_version = version.protocol_version
                return StatusUpdate(None)
            color_mode = parse_aidot_color_mode_status(message.params)
            if color_mode is not None:
                state.aidot_color_mode = color_mode
                return StatusUpdate(None)
            effect_slot = parse_aidot_custom_effect_status(message.params)
            if effect_slot is not None:
                state.effect_slot = None if effect_slot == 0 else effect_slot
                return StatusUpdate(None)
            notify = parse_aidot_device_status_notify(message.params)
            if notify is not None:
                state.on = notify.on
                if notify.mode in (1, 2):
                    state.aidot_color_mode = notify.mode
                if notify.brightness_pct > 0:
                    state.lightness = max(1, round(notify.brightness_pct * 65535 / 100))
                if notify.kelvin is not None and 800 <= notify.kelvin <= 20000:
                    state.kelvin = notify.kelvin
                if notify.rgb is not None:
                    r, g, b = notify.rgb
                    if r or g or b:
                        h_hsv, s_hsv, _v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                        l_hsl = 1.0 - s_hsv / 2.0
                        s_hsl = 1.0 if s_hsv > 0.0 else 0.0
                        state.hue = round(h_hsv * 65535) % 65536
                        state.saturation = round(s_hsl * 65535)
                        state.hsl_lightness = round(l_hsl * 65535)
                return StatusUpdate(None)
    except MalformedPDUError:
        return None
    return None


class TidCounter:
    """Transaction identifiers for Set messages, counting up separately per destination.

    A node treats a repeated src+dst+TID within 6 s as a retransmission and does not apply it
    again, so a TID is never handed out twice to one destination inside that window.

    The counters live in memory and start at a random TID. The integration keeps one counter
    per network across reloads of its entry, so only a Home Assistant restart starts afresh:
    within 6 s of the last command that has a ~1/256 chance of reusing its TID, an accepted
    risk, since a restart takes longer than 6 s.
    """

    def __init__(
        self, start: int | None = None, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._start = start
        self._clock = clock
        self._last: dict[int, int] = {}
        self._used: dict[int, dict[int, float]] = {}

    def next(self, dst: int) -> int:
        now = self._clock()
        last = self._last.get(dst)
        if last is None:
            last = secrets.randbelow(256) if self._start is None else self._start & 0xFF
        tid = (last + 1) & 0xFF
        used = self._used.setdefault(dst, {})
        if tid in used and now - used[tid] < TID_WINDOW:
            raise MeshError(f"more than 256 commands to 0x{dst:04X} within {TID_WINDOW:g} s")
        used[tid] = now
        self._last[dst] = tid
        return tid


class NodeCommands:
    """Acknowledged commands for one node over the current proxy link.

    Statuses come back through the link's ``on_message`` callback, so the caller's state is
    updated there. These methods only send and wait for the acknowledgement.
    """

    def __init__(self, link: ProxyLink, node: MeshNode, quirks: Quirk, tids: TidCounter) -> None:
        self._link = link
        self._node = node
        self._quirks = quirks
        self._tids = tids

    def _address(self, role: str) -> int:
        return self._node.models.get(role, self._node.unicast)

    def _clamp(self, kelvin: int) -> int:
        return max(self._node.kelvin_min, min(self._node.kelvin_max, kelvin))

    async def _onoff(self, on: bool, transition_ms: int | None = None) -> AccessMessage:
        address = self._address(ROLE_ONOFF)
        access = onoff_set(on, self._tids.next(address), transition_ms=transition_ms)
        return await self._link.request(address, access, OP_ONOFF_STATUS)

    async def turn_on(
        self,
        *,
        currently_on: bool,
        lightness: int | None = None,
        hsl_lightness: int | None = None,
        kelvin: int | None = None,
        hue: int | None = None,
        saturation: int | None = None,
        transition_ms: int | None = None,
    ) -> None:
        models = self._node.models
        if lightness is not None and ROLE_LIGHTNESS not in models and ROLE_HSL not in models:
            lightness = None
        if kelvin is not None and not self._node.is_tunable:
            kelvin = None
        if hue is not None and ROLE_HSL not in models:
            hue = saturation = hsl_lightness = None
        if lightness is None and kelvin is None and hue is None:
            await self._onoff(True, transition_ms)
            return
        if kelvin is not None:
            kelvin = self._clamp(kelvin)
        # A Set while off is ignored by Tuya/AiDot; a temperature-only Set never turns a light on.
        # Nodes that control power via Generic OnOff also need OnOff ON first so their OnOff state
        # updates alongside the level/color change.
        if not currently_on and (
            Quirk.ON_BEFORE_SET in self._quirks
            or Quirk.OFF_VIA_ONOFF in self._quirks
            or lightness is None
        ):
            await self._onoff(True)
        if hue is not None and saturation is not None:
            address = models[ROLE_HSL]
            tid = self._tids.next(address)
            if Quirk.SEPARATE_HSL_BRIGHTNESS in self._quirks:
                color_lightness = 0x8000 if hsl_lightness is None else hsl_lightness
                access = hsl_set(
                    color_lightness,
                    hue,
                    saturation,
                    tid,
                    transition_ms=transition_ms,
                )
                await self._link.request(address, access, OP_HSL_STATUS)
                if lightness is not None and ROLE_LIGHTNESS in models:
                    dim_addr = models[ROLE_LIGHTNESS]
                    dim_access = lightness_set(
                        lightness, self._tids.next(dim_addr), transition_ms=transition_ms
                    )
                    await self._link.request(dim_addr, dim_access, OP_LIGHTNESS_STATUS)
            else:
                access = hsl_set(
                    0x7FFF if lightness is None else lightness,
                    hue,
                    saturation,
                    tid,
                    transition_ms=transition_ms,
                )
                await self._link.request(address, access, OP_HSL_STATUS)
        elif lightness is not None and kelvin is not None:
            address = models[ROLE_CTL]
            tid = self._tids.next(address)
            access = ctl_set(lightness, kelvin, tid, transition_ms=transition_ms)
            await self._link.request(address, access, OP_CTL_STATUS)
        elif lightness is not None and ROLE_LIGHTNESS in models:
            address = models[ROLE_LIGHTNESS]
            tid = self._tids.next(address)
            access = lightness_set(lightness, tid, transition_ms=transition_ms)
            await self._link.request(address, access, OP_LIGHTNESS_STATUS)
        elif lightness is not None and ROLE_HSL in models:
            address = models[ROLE_HSL]
            tid = self._tids.next(address)
            access = hsl_set(lightness, 0, 0, tid, transition_ms=transition_ms)
            await self._link.request(address, access, OP_HSL_STATUS)
        elif kelvin is not None:
            address = models[ROLE_CTL_TEMP]
            tid = self._tids.next(address)
            access = ctl_temperature_set(kelvin, tid, transition_ms=transition_ms)
            await self._link.request(address, access, OP_CTL_TEMP_STATUS)

    async def turn_off(self, *, transition_ms: int | None = None, onoff_only: bool = False) -> None:
        """Lightness 0 where the node has Lightness; ``onoff_only`` (a switch) forces OnOff."""
        if (
            onoff_only
            or Quirk.OFF_VIA_ONOFF in self._quirks
            or ROLE_LIGHTNESS not in self._node.models
        ):
            await self._onoff(False, transition_ms)
            return
        address = self._node.models[ROLE_LIGHTNESS]
        access = lightness_set(0, self._tids.next(address), transition_ms=transition_ms)
        await self._link.request(address, access, OP_LIGHTNESS_STATUS)

    async def probe(self) -> None:
        """Lightweight single-packet OnOff probe for checking whether an offline node woke up."""
        await self._link.request(self._address(ROLE_ONOFF), onoff_get(), OP_ONOFF_STATUS)

    async def refresh_sig(self) -> int:
        """Ask for SIG Mesh state only (OnOff, CTL, Lightness, HSL). Raises MeshTimeout if none."""
        models = self._node.models
        gets: list[tuple[int, bytes, int]] = [
            (self._address(ROLE_ONOFF), onoff_get(), OP_ONOFF_STATUS)
        ]
        if ROLE_CTL in models:
            gets.append((models[ROLE_CTL], ctl_get(), OP_CTL_STATUS))
        if (
            Quirk.SEPARATE_HSL_BRIGHTNESS in self._quirks
            and ROLE_LIGHTNESS in models
            and ROLE_CTL in models
        ):
            gets.append((models[ROLE_LIGHTNESS], lightness_get(), OP_LIGHTNESS_STATUS))
        if ROLE_HSL in models:
            gets.append((models[ROLE_HSL], hsl_get(), OP_HSL_STATUS))
        elif ROLE_CTL not in models and ROLE_LIGHTNESS in models:
            gets.append((models[ROLE_LIGHTNESS], lightness_get(), OP_LIGHTNESS_STATUS))
        answered = 0
        last_error: MeshTimeout | None = None
        for address, access, opcode in gets:
            try:
                await self._link.request(address, access, opcode)
            except MeshTimeout as err:
                last_error = err
                continue
            answered += 1
        if answered == 0 and last_error is not None:
            raise last_error
        return answered

    async def refresh_vendor(self) -> None:
        """Ask for slow-changing AiDot vendor telemetry (battery, solar, modes)."""
        vendor_gets: list[Callable[[int], bytes]] = []
        if Quirk.AIDOT_BATTERY in self._quirks:
            vendor_gets.append(aidot_battery_get)
        if Quirk.AIDOT_SOLAR in self._quirks:
            vendor_gets.extend(
                (aidot_illumination_get, aidot_detection_mode_get, aidot_energy_save_get)
            )
        if Quirk.AIDOT_EFFECTS in self._quirks:
            vendor_gets.append(aidot_color_mode_get)
        for build in vendor_gets:
            with contextlib.suppress(MeshTimeout):
                await self._link.request(
                    self._node.unicast,
                    build(self._tids.next(self._node.unicast)),
                    OP_AIDOT_VENDOR_STATUS,
                    attempts=1,
                )

    async def refresh(self) -> int:
        """Ask for SIG state, then AiDot vendor telemetry. Raises MeshTimeout if nothing answers."""
        answered = await self.refresh_sig()
        await self.refresh_vendor()
        return answered

    async def refresh_version(self) -> None:
        """Query AiDot firmware/protocol version once (property 0x0000)."""
        with contextlib.suppress(MeshTimeout):
            await self._link.request(
                self._node.unicast,
                aidot_version_get(self._tids.next(self._node.unicast)),
                OP_AIDOT_VENDOR_STATUS,
                attempts=1,
            )

    async def set_effect(
        self, effect: AidotEffect, *, currently_on: bool, dimming: int | None = None
    ) -> None:
        if not currently_on and (
            Quirk.ON_BEFORE_SET in self._quirks or Quirk.OFF_VIA_ONOFF in self._quirks
        ):
            await self._onoff(True)
        address = self._node.unicast
        access = aidot_custom_effect_set(self._tids.next(address), effect, dimming=dimming)
        await self._link.request(address, access, OP_AIDOT_VENDOR_STATUS)

    async def set_detection_mode(self, mode: int, *, tid: int | None = None) -> None:
        address = self._node.unicast
        set_tid = self._tids.next(address) if tid is None else tid
        access = aidot_detection_mode_set(set_tid, mode)
        await self._link.request(address, access, OP_AIDOT_VENDOR_STATUS)
        with contextlib.suppress(MeshTimeout):
            await self._link.request(
                address,
                aidot_detection_mode_get(self._tids.next(address)),
                OP_AIDOT_VENDOR_STATUS,
                attempts=1,
            )

    async def set_energy_save(
        self, enabled: bool, factor: int = DEFAULT_ENERGY_SAVE_FACTOR
    ) -> None:
        address = self._node.unicast
        access = aidot_energy_save_set(self._tids.next(address), enabled, factor)
        await self._link.request(address, access, OP_AIDOT_VENDOR_STATUS)
        with contextlib.suppress(MeshTimeout):
            await self._link.request(
                address,
                aidot_energy_save_get(self._tids.next(address)),
                OP_AIDOT_VENDOR_STATUS,
                attempts=1,
            )

    async def reset_node(self) -> None:
        """Config Node Reset (DevKey): the node leaves the network and forgets our keys.

        Only its Node Reset Status proves it did; without one this raises MeshTimeout.
        """
        await self._link.request(
            self._node.unicast,
            config_node_reset(),
            OP_NODE_RESET_STATUS,
            dev_key=self._node.dev_key,
        )

    async def identify(self, *, currently_on: bool) -> None:
        """Ask the node to show itself via Health Attention, falling back to blinking a light.

        Plugs never blink, since toggling one could switch off whatever is plugged in. Lights
        with ``Quirk.BLINK_FOR_IDENTIFY`` blink directly because their firmware acknowledges
        Health Attention without a visible indication.
        """
        if not self._node.is_light:
            if ROLE_HEALTH not in self._node.models:
                raise ValueError("identify needs Health Attention on a plug")
            await self._link.request(
                self._node.models[ROLE_HEALTH],
                health_attention_set(ATTENTION_SECONDS, ack=True),
                OP_HEALTH_ATTENTION_STATUS,
                timeout=ATTENTION_TIMEOUT,
                attempts=2,
            )
            return
        if ROLE_HEALTH in self._node.models and Quirk.BLINK_FOR_IDENTIFY not in self._quirks:
            try:
                await self._link.request(
                    self._node.models[ROLE_HEALTH],
                    health_attention_set(ATTENTION_SECONDS, ack=True),
                    OP_HEALTH_ATTENTION_STATUS,
                    timeout=ATTENTION_TIMEOUT,
                    attempts=2,
                )
            except MeshTimeout:
                pass  # unbound or ignored Health Server: fall back to blinking
            else:
                return
        address = self._address(ROLE_ONOFF)
        on = currently_on
        try:
            for _ in range(BLINKS * 2):
                on = not on
                await self._link.send(address, onoff_set(on, self._tids.next(address), ack=False))
                await asyncio.sleep(BLINK_INTERVAL)
        finally:
            if on != currently_on:  # cut short mid-blink: put the light back as it was
                # Best effort: the cancel or error that got us here is what the caller sees.
                with contextlib.suppress(Exception):
                    tid = self._tids.next(address)
                    await self._link.send(address, onoff_set(currently_on, tid, ack=False))
