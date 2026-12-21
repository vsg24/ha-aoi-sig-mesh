"""Bring a provisioned node into service: composition, AppKey, binds, publication, range."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from . import proxy
from .config import (
    OP_APPKEY_STATUS,
    OP_COMPOSITION_STATUS,
    OP_MODEL_APP_STATUS,
    OP_PUBLICATION_STATUS,
    STATUS_SUCCESS,
    CompositionData,
    config_appkey_add,
    config_composition_get,
    config_model_app_bind,
    config_model_publication_set,
    parse_composition_status,
    parse_status_code,
)
from .errors import LinkClosedError, MeshError, MeshTimeout, SeqNotSaved
from .models import (
    KELVIN_MAX,
    KELVIN_MIN,
    MODEL_GENERIC_ONOFF_SERVER,
    MODEL_HEALTH_SERVER,
    MODEL_LIGHT_CTL_SERVER,
    MODEL_LIGHT_CTL_TEMP_SERVER,
    MODEL_LIGHT_HSL_SERVER,
    MODEL_LIGHT_LIGHTNESS_SERVER,
    OP_CTL_STATUS,
    OP_CTL_TEMP_RANGE_STATUS,
    OP_CTL_TEMP_STATUS,
    OP_HSL_STATUS,
    OP_LIGHTNESS_STATUS,
    OP_ONOFF_STATUS,
    ctl_get,
    ctl_temperature_get,
    ctl_temperature_range_get,
    hsl_get,
    lightness_get,
    onoff_get,
    parse_ctl_temperature_range_status,
)
from .network import MeshNetwork
from .node import (
    ROLE_CTL,
    ROLE_CTL_TEMP,
    ROLE_HEALTH,
    ROLE_HSL,
    ROLE_LIGHTNESS,
    ROLE_ONOFF,
    MeshNode,
)
from .proxy import ProxyLink

_LOGGER = logging.getLogger(__name__)

STATUS_KEY_INDEX_ALREADY_STORED = 0x06  # a DIFFERENT key is stored at that index
COMPOSITION_ATTEMPTS = 2  # try Composition Data Get twice before falling back to AppKey Add
PROBE_ATTEMPTS = 1  # single-attempt probes for auto-bound / skip-composition firmware
RANGE_ATTEMPTS = 2
CONFIG_TIMEOUT_MULTIPLIER = 2.0  # segmented Composition/AppKey exchanges need more headroom

# Generic OnOff first: it is the one model every light and plug has.
BIND_ORDER: tuple[tuple[str, int], ...] = (
    (ROLE_ONOFF, MODEL_GENERIC_ONOFF_SERVER),
    (ROLE_LIGHTNESS, MODEL_LIGHT_LIGHTNESS_SERVER),
    (ROLE_CTL, MODEL_LIGHT_CTL_SERVER),
    (ROLE_CTL_TEMP, MODEL_LIGHT_CTL_TEMP_SERVER),
    (ROLE_HSL, MODEL_LIGHT_HSL_SERVER),
)


class ConfigureError(MeshError):
    """A required configuration step failed; ``step`` names it."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(f"{step}: {message}")
        self.step = step


@dataclass
class ConfigureResult:
    bound: list[str] = field(default_factory=list)
    published: list[str] = field(default_factory=list)
    kelvin_range: tuple[int, int] | None = None
    health_bound: bool = False  # Health Server, bound for identify only (never published)


async def configure_node(
    link: ProxyLink, network: MeshNetwork, node: MeshNode, *, publish: bool
) -> ConfigureResult:
    """Read Composition, add our AppKey, bind it, point publication at us, read the range.

    Composition and AppKey Add are required (ConfigureError). Binds, publication and the
    temperature range are best effort: a node that refuses them still works by polling.
    Health Server is bound last, for identify's Attention; without it identify blinks.
    Updates ``node`` in place (element count, CID/PID/VID, models, kelvin range).
    """
    dev_key = node.dev_key
    config_timeout = proxy.REQUEST_TIMEOUT * CONFIG_TIMEOUT_MULTIPLIER
    composition: CompositionData | None = None
    composition_err: Exception | None = None
    try:
        reply = await link.request(
            node.unicast,
            config_composition_get(0),
            OP_COMPOSITION_STATUS,
            dev_key=dev_key,
            timeout=config_timeout,
            attempts=COMPOSITION_ATTEMPTS,
        )
        composition = parse_composition_status(reply.params)
    except (LinkClosedError, SeqNotSaved):
        raise
    except MeshTimeout as err:
        # Some firmware (e.g. Linkind/AiDot PHYPLUS) ignores Composition Data Get and expects
        # Config AppKey Add directly. Try AppKey Add before giving up on the node.
        composition_err = err
        _LOGGER.debug(
            "Node 0x%04X: Composition Data Get timed out; trying AppKey Add directly",
            node.unicast,
        )
    except (MeshError, ValueError) as err:
        raise ConfigureError("composition", str(err)) from err

    try:
        reply = await link.request(
            node.unicast,
            config_appkey_add(network.net_key_index, network.app_key_index, network.app_key),
            OP_APPKEY_STATUS,
            dev_key=dev_key,
            timeout=config_timeout,
        )
        status = parse_status_code(reply.params)
    except (LinkClosedError, SeqNotSaved):
        raise
    except MeshError as err:
        if composition_err is not None:
            raise ConfigureError("composition", str(composition_err)) from err
        raise ConfigureError("appkey", str(err)) from err
    if status == STATUS_KEY_INDEX_ALREADY_STORED:
        # The spec answers Success when the same key is already stored at this index, so 0x06
        # means a different key sits there and the node would never decrypt our commands.
        raise ConfigureError(
            "appkey",
            f"a different AppKey is already stored at index {network.app_key_index}; "
            "reset the device or re-key it",
        )
    if status != STATUS_SUCCESS:
        raise ConfigureError("appkey", f"status 0x{status:02X}")

    auto_bound = False
    if composition is None:
        # Try Composition Data Get once more now that the AppKey is installed.
        try:
            reply = await link.request(
                node.unicast,
                config_composition_get(0),
                OP_COMPOSITION_STATUS,
                dev_key=dev_key,
                timeout=proxy.REQUEST_TIMEOUT,
                attempts=PROBE_ATTEMPTS,
            )
            composition = parse_composition_status(reply.params)
        except (LinkClosedError, SeqNotSaved):
            raise
        except (MeshError, ValueError):
            pass

    if composition is not None:
        node.apply_composition(composition)
    else:
        probed = await _probe_models(link, node)
        if not probed:
            raise ConfigureError("composition", str(composition_err))
        node.models = probed
        auto_bound = True
        _LOGGER.info(
            "Node 0x%04X: Composition Data unanswered; discovered auto-bound models: %s",
            node.unicast,
            ", ".join(sorted(probed)),
        )

    result = ConfigureResult()
    bindable = [role for role, _ in BIND_ORDER if role in node.models]
    if auto_bound:
        # Models were discovered via AppKey-secured Get requests, proving the firmware
        # auto-bound them when AppKey Add succeeded.
        result.bound.extend(bindable)
    else:
        for role, model_id in BIND_ORDER:
            if role not in node.models:
                continue
            element = node.models[role]
            if await _config_step(
                link,
                node,
                config_model_app_bind(element, network.app_key_index, model_id),
                OP_MODEL_APP_STATUS,
                f"bind {role}",
                timeout=config_timeout,
            ):
                result.bound.append(role)
        if bindable and not result.bound:
            if await _verify_auto_bound(link, node, bindable):
                auto_bound = True
                result.bound.extend(bindable)
                _LOGGER.info(
                    "Node 0x%04X: Model App Bind unanswered, but AppKey access works (auto-bound)",
                    node.unicast,
                )
            else:
                raise ConfigureError("bind", "no model could be bound to the AppKey")

    if publish:
        pub_timeout = proxy.REQUEST_TIMEOUT if auto_bound else config_timeout
        pub_attempts = PROBE_ATTEMPTS if auto_bound else None
        for role, model_id in BIND_ORDER:
            if role not in result.bound:
                continue
            access = config_model_publication_set(
                node.models[role], network.address, network.app_key_index, model_id
            )
            if await _config_step(
                link,
                node,
                access,
                OP_PUBLICATION_STATUS,
                f"publication {role}",
                timeout=pub_timeout,
                attempts=pub_attempts,
            ):
                result.published.append(role)
            elif auto_bound:
                # Auto-bound firmware that skips Config steps also ignores Publication Set;
                # stop after the first unanswered request instead of stalling setup.
                break

    if ROLE_CTL in result.bound or ROLE_CTL_TEMP in result.bound:
        result.kelvin_range = await _read_range(link, node, result.bound)
        if result.kelvin_range is not None:
            node.kelvin_min, node.kelvin_max = result.kelvin_range

    if ROLE_HEALTH in node.models and not auto_bound:
        result.health_bound = await _config_step(
            link,
            node,
            config_model_app_bind(
                node.models[ROLE_HEALTH], network.app_key_index, MODEL_HEALTH_SERVER
            ),
            OP_MODEL_APP_STATUS,
            "bind health",
        )
    return result


async def _config_step(
    link: ProxyLink,
    node: MeshNode,
    access: bytes,
    opcode: int,
    what: str,
    *,
    timeout: float | None = None,
    attempts: int | None = None,
) -> bool:
    try:
        reply = await link.request(
            node.unicast, access, opcode, dev_key=node.dev_key, timeout=timeout, attempts=attempts
        )
        status = parse_status_code(reply.params)
    except (LinkClosedError, SeqNotSaved):
        raise  # the setup was interrupted, not refused: it must run again on the next connect
    except MeshError as err:
        _LOGGER.warning("Node 0x%04X: %s failed: %s", node.unicast, what, err)
        return False
    if status != STATUS_SUCCESS:
        _LOGGER.warning("Node 0x%04X: %s rejected (status 0x%02X)", node.unicast, what, status)
        return False
    return True


async def _probe_one(link: ProxyLink, address: int, access: bytes, status_opcode: int) -> bool:
    """True when ``address`` answers an AppKey-secured Get with ``status_opcode``."""
    try:
        await link.request(
            address,
            access,
            status_opcode,
            timeout=proxy.REQUEST_TIMEOUT,
            attempts=PROBE_ATTEMPTS,
        )
    except (LinkClosedError, SeqNotSaved):
        raise
    except MeshError:
        return False
    return True


async def _probe_models(link: ProxyLink, node: MeshNode) -> dict[str, int]:
    """Discover auto-bound SIG models via AppKey-secured Get requests."""
    found: dict[str, int] = {}
    primary = node.unicast
    probes: tuple[tuple[str, bytes, int], ...] = (
        (ROLE_ONOFF, onoff_get(), OP_ONOFF_STATUS),
        (ROLE_LIGHTNESS, lightness_get(), OP_LIGHTNESS_STATUS),
        (ROLE_CTL, ctl_get(), OP_CTL_STATUS),
        (ROLE_HSL, hsl_get(), OP_HSL_STATUS),
    )
    for role, request, status_opcode in probes:
        if await _probe_one(link, primary, request, status_opcode):
            found[role] = primary
    if ROLE_CTL in found:
        # Standard SIG Mesh hosts Light CTL Temperature Server on a secondary element when
        # present; check secondary elements first, then fall back to the primary element.
        candidates = [*(primary + idx for idx in range(1, node.element_count)), primary]
        for address in candidates:
            if await _probe_one(link, address, ctl_temperature_get(), OP_CTL_TEMP_STATUS):
                found[ROLE_CTL_TEMP] = address
                break
    return found


async def _verify_auto_bound(link: ProxyLink, node: MeshNode, bindable: list[str]) -> bool:
    """True if the node already answers AppKey-secured Get requests without Model App Bind."""
    probes: dict[str, tuple[bytes, int]] = {
        ROLE_ONOFF: (onoff_get(), OP_ONOFF_STATUS),
        ROLE_LIGHTNESS: (lightness_get(), OP_LIGHTNESS_STATUS),
        ROLE_HSL: (hsl_get(), OP_HSL_STATUS),
        ROLE_CTL: (ctl_get(), OP_CTL_STATUS),
        ROLE_CTL_TEMP: (ctl_temperature_get(), OP_CTL_TEMP_STATUS),
    }
    for role in bindable:
        probe = probes.get(role)
        if probe is not None and await _probe_one(link, node.models[role], probe[0], probe[1]):
            return True
    return False


async def _read_range(link: ProxyLink, node: MeshNode, bound: list[str]) -> tuple[int, int] | None:
    """The CTL server owns the range; some Tuya firmware answers on the temperature element."""
    roles = [role for role in (ROLE_CTL, ROLE_CTL_TEMP) if role in bound]
    for address in dict.fromkeys(node.models[role] for role in roles):
        try:
            reply = await link.request(
                address,
                ctl_temperature_range_get(),
                OP_CTL_TEMP_RANGE_STATUS,
                attempts=RANGE_ATTEMPTS,
            )
            status = parse_ctl_temperature_range_status(reply.params)
        except (LinkClosedError, SeqNotSaved):
            raise  # interrupted, not refused
        except MeshError:
            continue
        low = max(KELVIN_MIN, status.min_kelvin)
        high = min(KELVIN_MAX, status.max_kelvin)
        if status.status_code == STATUS_SUCCESS and low < high:
            return low, high
    return None
