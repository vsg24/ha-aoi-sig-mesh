"""One coordinator per mesh network: the proxy connection, node states and persistence."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ADDRESS,
    CONF_APP_KEY,
    CONF_APP_KEY_INDEX,
    CONF_CONFIGURED,
    CONF_IDLE_TIMEOUT,
    CONF_IV_INDEX,
    CONF_MAC,
    CONF_NET_KEY,
    CONF_NET_KEY_INDEX,
    CONF_POLL_INTERVAL,
    CONF_PUBLISH_SETUP,
    CONF_ROLE,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PUBLISH_SETUP,
    DOMAIN,
    ISSUE_IV_INDEX_JUMP,
    ISSUE_KEYS_REJECTED,
    ISSUE_NO_PROXY,
    ISSUE_NODE_UNREADABLE,
    ROLE_LIGHT,
    ROLE_SWITCH,
    SUBENTRY_NODE,
)
from .mesh.configure import ConfigureError, configure_node
from .mesh.connection import ConnectionManager, MeshRadio, ProxyCandidate
from .mesh.control import NodeCommands, NodeState, TidCounter, apply_status, status_is_for
from .mesh.errors import LinkClosedError, MeshError, MeshTimeout, NoMeshLink, SeqNotSaved
from .mesh.models import (
    AIDOT_PROP_DETECTION_MODE_NEW,
    DEFAULT_ENERGY_SAVE_FACTOR,
    OP_AIDOT_VENDOR_STATUS,
    AidotEffect,
)
from .mesh.network import BeaconOutcome, MeshNetwork
from .mesh.node import ROLE_HEALTH, ROLE_HSL, ROLE_LIGHTNESS, ROLE_ONOFF, MeshNode
from .mesh.pdu import SecureBeacon
from .mesh.proxy import AccessMessage, ProxyLink
from .mesh.quirks import Quirk, is_vendor_opcode, quirks_for
from .store import NetworkStore, StateSaver

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

# Read at call time, so tests can shorten them with monkeypatch.
POLL_INTERVAL = timedelta(minutes=10)
VENDOR_POLL_INTERVAL = 1800.0  # seconds (30 min) between battery/solar/mode vendor polls
OFFLINE_POLL_INTERVAL = 1800.0  # seconds (30 min) between lightweight probes of unavailable nodes
RSSI_INTERVAL = timedelta(seconds=60)
ROAM_CHECK_INTERVAL = timedelta(seconds=10)
ROAM_GOOD_RSSI = -52  # dBm; already strong enough — do not disturb the active link
ROAM_RSSI_MARGIN = 12  # dB stronger required before considering a graceful handoff
ROAM_SUSTAIN = 30.0  # seconds a better path must stay stronger before roaming
ROAM_COOLDOWN = 600.0  # seconds between automatic roams (prevents oscillation)
ROAM_IDLE_QUIET = 5.0  # seconds after the last command before an idle handoff
REPLAY_SAVE_INTERVAL = timedelta(seconds=30)  # replay cache changes are saved in batches
SAVE_RETRY_MIN = 1.0  # seconds; a failed save is retried, doubling up to SAVE_RETRY_MAX
SAVE_RETRY_MAX = 60.0
CONFIGURE_RETRY_MIN = 5.0  # seconds; failed setup retries while connected, doubling up to MAX
CONFIGURE_RETRY_MAX = 60.0
LINK_DOWN_GRACE = 60.0  # seconds without a link before nodes go unavailable (covers proxy failover)
NO_PROXY_ISSUE_AFTER = 600.0  # seconds without a link before the repair issue
FAILURES_UNAVAILABLE = 3  # unanswered requests in a row
LINK_DEAD_TIMEOUTS = 2  # unanswered timeouts with zero replies before failing over the link
REFRESH_STAGGER = 0.3  # seconds between nodes when reading every node's state
COMMAND_CONNECT_TIMEOUT = 30.0
SAVE_WAIT = 10.0  # seconds a command waits for its seq block's save before giving up
CONFIGURE_TIMEOUT = 90.0
FOLLOW_UP_MARGIN = 0.5  # seconds after a transition ends before reading the final state


# What MeshNode.from_dict raises for a damaged subentry (OverflowError: int() of an infinity).
NODE_DATA_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OverflowError)


ROLES = (ROLE_LIGHT, ROLE_SWITCH)


def read_node(data: Any) -> MeshNode | None:
    """The node in subentry data, or None when the data is damaged.

    The MAC and role are checked here too, so a bad value skips the node instead of failing
    the whole network.
    """
    try:
        data = dict(data)
        mac, role = data.get(CONF_MAC), data.get(CONF_ROLE)
        if mac is not None and not isinstance(mac, str):
            return None
        if role is not None and role not in ROLES:
            return None
        return MeshNode.from_dict(data)
    except NODE_DATA_ERRORS:
        return None


def claimed_range(data: Any) -> tuple[int, int] | None:
    """(first address, count) a subentry claims, read as far as damaged data allows."""
    try:
        unicast = int(data["unicast"])
    except NODE_DATA_ERRORS:
        return None
    try:
        count = max(1, int(data.get("element_count", 1)))
    except NODE_DATA_ERRORS:
        count = 1
    return unicast, count


def default_role(node: MeshNode) -> str:
    return ROLE_LIGHT if node.is_light else ROLE_SWITCH


def node_role(data: Mapping[str, Any], node: MeshNode | None) -> str:
    """The stored role if it is one we know (an explicit None is missing), else what the node
    is; light when the node is unreadable."""
    role = data.get(CONF_ROLE)
    if isinstance(role, str) and role in ROLES:
        return role
    return default_role(node) if node is not None else ROLE_LIGHT


def capabilities(node: MeshNode) -> tuple[Any, ...]:
    """What decides which entities a node gets; a change needs a reload."""
    return (
        node.is_light,
        node.is_tunable,
        node.is_color,
        ROLE_LIGHTNESS in node.models,
        node.kelvin_min,
        node.kelvin_max,
        ROLE_HEALTH in node.models and not node.is_light,
    )


def held_networks(hass: HomeAssistant) -> set[str]:
    """Networks being imported from tuya_ble_mesh that must not connect yet.

    The device takes one Bluetooth connection. Until the import flow has disabled the old
    entry, that entry holds it, and its unload would drop ours mid-setup.
    """
    held: set[str] = hass.data.setdefault(DOMAIN, {}).setdefault("held", set())
    return held


def released_signal(network_id: str) -> str:
    return f"{DOMAIN}_released_{network_id}"


@callback
def release_network(hass: HomeAssistant, network_id: str) -> None:
    """Let a held network connect: its entry, if loaded, starts now; a later setup at once."""
    if network_id in held_networks(hass):
        held_networks(hass).discard(network_id)
        async_dispatcher_send(hass, released_signal(network_id))


def entry_device(
    hass: HomeAssistant, entry_id: str, identifier: tuple[str, str]
) -> dr.DeviceEntry | None:
    """The entry's device with ``identifier``.

    ``async_get_device`` is deprecated from Home Assistant 2026.8, and its replacement does not
    exist before then: this works on both.
    """
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    return next((device for device in devices if identifier in device.identifiers), None)


@dataclass
class NodeRecord:
    """A node subentry plus what we know about it at runtime."""

    subentry_id: str
    title: str
    node: MeshNode
    role: str
    mac: str | None
    configured: bool
    quirks: Quirk
    state: NodeState = field(default_factory=NodeState)  # confirmed plus optimistic
    confirmed: NodeState = field(default_factory=NodeState)  # only what statuses said
    generation: int = 0  # bumped by every status applied and every command started
    command_generation: int = 0  # the generation the newest command took
    pending: int = 0  # commands begun and not finished yet
    available: bool = True
    failures: int = 0
    last_seen: datetime | None = None
    last_vendor_poll: float | None = None  # time.monotonic() of last vendor telemetry refresh
    last_poll_attempt: float | None = None  # time.monotonic() of last poll attempt


class MeshCoordinator:
    """Owns the MeshNetwork, the ConnectionManager and every node's state."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        radio: MeshRadio,
        store: NetworkStore,
        state: dict[str, Any] | None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.radio = radio
        self.store = store
        self._saver = StateSaver(hass, store, self._on_saved, self._on_save_failed)
        self._save_retry: CALLBACK_TYPE | None = None
        self._save_backoff = SAVE_RETRY_MIN
        self._configure_retry: CALLBACK_TYPE | None = None
        self._configure_backoff = CONFIGURE_RETRY_MIN
        self._stopping = False
        self._stopped = asyncio.Event()  # set with _stopping: commands stop waiting for a link
        self._shutdown: asyncio.Task[None] | None = None
        self._save_failed = False  # a save failed since the last one that landed
        self._refreshing = 0  # running _async_refresh_all passes
        self._pass_lock = asyncio.Lock()  # one setup-and-read pass at a time
        data = entry.data
        if state is None:
            state = {
                "iv_index": int(data.get(CONF_IV_INDEX, 0)),
                "iv_update": False,
                "seq": 0,
                "replay": {},
            }
        self.network = MeshNetwork(
            net_key=bytes.fromhex(data[CONF_NET_KEY]),
            app_key=bytes.fromhex(data[CONF_APP_KEY]),
            address=int(data[CONF_ADDRESS]),
            net_key_index=int(data.get(CONF_NET_KEY_INDEX, 0)),
            app_key_index=int(data.get(CONF_APP_KEY_INDEX, 0)),
            state=state,
            on_persist=self._saver.save,
            persist_is_durable=False,
        )
        self.network_id = self.network.keys.network_id.hex()
        self.nodes: dict[str, NodeRecord] = {}
        unreadable: list[str] = []
        claimed: list[tuple[int, int]] = []
        for subentry_id, subentry in entry.subentries.items():
            if subentry.subentry_type != SUBENTRY_NODE:
                continue
            if (addresses := claimed_range(subentry.data)) is not None:
                claimed.append(addresses)
            node = read_node(subentry.data)
            if node is None:
                _LOGGER.error("%s: the saved device data is damaged; skipped", subentry.title)
                unreadable.append(subentry.title)
                continue
            self.nodes[subentry_id] = NodeRecord(
                subentry_id=subentry_id,
                title=subentry.title,
                node=node,
                role=node_role(subentry.data, node),
                mac=(subentry.data.get(CONF_MAC) or "").upper() or None,
                configured=bool(subentry.data.get(CONF_CONFIGURED, False)),
                quirks=quirks_for(node.cid, node.pid),
            )
        self._report_unreadable(unreadable)
        self._loaded = self._snapshot(entry)
        self._prune_replay(claimed)
        idle_minutes = float(entry.options.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT))
        self.manager = ConnectionManager(
            self.network,
            radio,
            dev_key_for=self._dev_key_for,
            node_addresses=self._node_addresses,
            node_unicasts=self._node_unicasts,
            on_connected=self._async_on_connected,
            on_disconnected=self._on_disconnected,
            on_message=self._on_message,
            on_beacon=self._on_beacon,
            on_connect_failed=self._on_connect_failed,
            idle_timeout=idle_minutes * 60,
        )
        # Kept across reloads of this entry, so a reload never restarts the TIDs (dropped in
        # async_remove_entry).
        self._tids: TidCounter = hass.data.setdefault(DOMAIN, {}).setdefault(
            entry.entry_id, TidCounter()
        )
        self._listeners: dict[str | None, list[CALLBACK_TYPE]] = {}
        self._follow_ups: dict[str, CALLBACK_TYPE] = {}
        self._ignored_detection_ack_tids: set[tuple[int, int]] = set()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._link_down_timer: CALLBACK_TYPE | None = None
        self._no_proxy_timer: CALLBACK_TYPE | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._heard = False
        self.rssi: int | None = None
        self.rssi_seen: float | None = None  # time.monotonic() of the advert
        self.proxy_address: str | None = None
        self.proxy_source: str | None = None
        self.proxy_source_name: str | None = None
        self._last_command_at: float = 0.0
        self._roam_since: float | None = None
        self._last_roam_at: float = -float("inf")
        self._link_timeouts: int = 0
        self._link_timeout_nodes: set[str] = set()
        self._idle_syncing: bool = False
        self._idle_sync_seq: int = 0
        self._idle_sync_force: bool = False
        self._idle_sync_done: asyncio.Event | None = None
        self.pending_iv_jump: SecureBeacon | None = None  # a TOO_FAR beacon awaiting the user

    # lookups

    @staticmethod
    def _snapshot(entry: ConfigEntry) -> tuple[dict[str, Any], bool, dict[str, tuple[Any, ...]]]:
        """What entities and connection settings are built from: options, roles, capabilities."""
        nodes: dict[str, tuple[Any, ...]] = {}
        for subentry_id, subentry in entry.subentries.items():
            if subentry.subentry_type != SUBENTRY_NODE:
                continue
            node = read_node(subentry.data)
            nodes[subentry_id] = (
                (
                    node_role(subentry.data, node),
                    *capabilities(node),
                    Quirk.AIDOT_BATTERY in quirks_for(node.cid, node.pid),
                    Quirk.AIDOT_SOLAR in quirks_for(node.cid, node.pid),
                )
                if node is not None
                else ()
            )
        return dict(entry.options), entry.pref_disable_polling, nodes

    def needs_reload(self) -> bool:
        """The entry changed in a way only a reload applies (nodes, roles, capabilities, options).

        Updates that only record setup progress (``configured``, a refined element count)
        leave the snapshot alone and keep the connection up.
        """
        return self._snapshot(self.entry) != self._loaded

    def _report_unreadable(self, titles: list[str]) -> None:
        issue_id = f"{ISSUE_NODE_UNREADABLE}_{self.entry.entry_id}"
        if not titles:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_NODE_UNREADABLE,
            translation_placeholders={"network": self.entry.title, "names": ", ".join(titles)},
        )

    def _prune_replay(self, claimed: list[tuple[int, int]]) -> None:
        """Forget replay entries of addresses no subentry claims (removed, maybe re-provisioned).

        A damaged subentry still claims its addresses: the node is still on the mesh. The
        change is saved by ``async_prime``, which writes the whole state.
        """
        for src in list(self.network.persistent_state()["replay"]):
            address = int(src)
            if not any(first <= address < first + count for first, count in claimed):
                self.network.forget_replay(address, 1)

    def _dev_key_for(self, address: int) -> bytes | None:
        record = self.record_for(address)
        return record.node.dev_key if record is not None else None

    def _node_addresses(self) -> set[str]:
        return {record.mac for record in self.nodes.values() if record.mac}

    def _node_unicasts(self) -> list[int]:
        return [record.node.unicast for record in self.nodes.values()]

    def record_for(self, address: int) -> NodeRecord | None:
        for record in self.nodes.values():
            if record.node.contains(address):
                return record
        return None

    @property
    def connected(self) -> bool:
        return self.manager.link is not None

    @property
    def connected_via(self) -> str | None:
        """The connected proxy: a node's name when it is one of ours, else its name or MAC."""
        proxy = self.manager.proxy
        if proxy is None:
            return None
        for record in self.nodes.values():
            if record.mac == proxy.address:
                return record.title
        return proxy.name or proxy.address

    @property
    def rssi_age(self) -> float | None:
        """Seconds since the proxy's advert behind ``rssi``."""
        if self.rssi_seen is None:
            return None
        return max(0.0, time.monotonic() - self.rssi_seen)

    # listeners

    @callback
    def async_add_listener(self, key: str | None, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call ``update`` when node ``key`` (a subentry id) or the network (None) changes."""
        self._listeners.setdefault(key, []).append(update)

        @callback
        def _remove() -> None:
            self._listeners[key].remove(update)

        return _remove

    @callback
    def _notify(self, key: str | None) -> None:
        for update in list(self._listeners.get(key, ())):
            update()

    @callback
    def _notify_all(self) -> None:
        for key in list(self._listeners):
            self._notify(key)

    # persistence

    @callback
    def _on_saved(self, state: dict[str, Any]) -> None:
        self.network.mark_persisted(state)
        self._save_backoff = SAVE_RETRY_MIN
        if not self._save_failed:
            return
        self._save_failed = False
        # Setup and reads were skipped (SeqNotSaved) while the saves failed: catch up now
        # rather than at the next drop. Without a link, the next connect does it anyway.
        if not self._stopping and (link := self.manager.link) is not None:
            self._spawn(self._async_connect_pass(link), "aoi_sig_mesh catch-up")

    @callback
    def _on_save_failed(self) -> None:
        """Without a retry ``next_seq`` never reserves again and every send is refused."""
        self._save_failed = True
        if self._stopping or self._save_retry is not None:
            return
        delay = self._save_backoff
        self._save_backoff = min(delay * 2, SAVE_RETRY_MAX)
        _LOGGER.warning("Retrying the mesh state save in %.0f s", delay)
        self._save_retry = async_call_later(self.hass, delay, self._retry_save)

    @callback
    def _retry_save(self, _now: datetime) -> None:
        self._save_retry = None
        self.network.prime()  # reserves again (or re-sends the current ceiling) and saves

    async def async_prime(self) -> None:
        """Reserve the next seq block and wait until it is on disk. Call before ``start``."""
        self.network.prime()
        await self._saver.async_flush()

    async def _async_save_state(self) -> None:
        """Write the whole state now and wait for it (and for any write still queued)."""
        self._saver.save(self.network.persistent_state())
        await self._saver.async_flush()

    @callback
    def _replay_tick(self, _now: datetime) -> None:
        if self.network.take_replay_dirty():
            self._saver.save(self.network.persistent_state())

    @callback
    def async_forget_node(self, unicast: int, element_count: int) -> None:
        """A node was reset or provisioned again: accept its restarted seq from now on."""
        if (link := self.manager.link) is not None:
            link.forget_node(unicast, element_count)
        else:
            self.network.forget_replay(unicast, element_count)

    # lifecycle

    def _poll_interval(self) -> timedelta | None:
        if self.entry.pref_disable_polling:
            return None
        poll_option = self.entry.options.get(CONF_POLL_INTERVAL)
        if poll_option is None:
            return POLL_INTERVAL
        poll_minutes = float(poll_option)
        return timedelta(minutes=poll_minutes) if poll_minutes > 0 else None

    @callback
    def start(self) -> None:
        self._link_down()
        self.manager.start()
        self._unsubs.append(
            async_track_time_interval(self.hass, self._replay_tick, REPLAY_SAVE_INTERVAL)
        )
        if (poll_interval := self._poll_interval()) is not None:
            self._unsubs.append(
                async_track_time_interval(self.hass, self._async_poll, poll_interval)
            )
        self._unsubs.append(async_track_time_interval(self.hass, self._rssi_tick, RSSI_INTERVAL))
        self._unsubs.append(
            async_track_time_interval(self.hass, self._roam_tick, ROAM_CHECK_INTERVAL)
        )
        self._unsubs.append(self.radio.subscribe(self._on_advert))

    async def async_shutdown(self) -> None:
        """Stop everything and write the mesh state (seq ceiling, IV, replay cache).

        A second call (HA stopping while the entry unloads) waits for the same shutdown.
        """
        if self._shutdown is None:
            self._stopping = True
            self._stopped.set()
            self._shutdown = self.hass.async_create_task(
                self._async_stop(), "aoi_sig_mesh shutdown"
            )
        await asyncio.shield(self._shutdown)

    async def _async_stop(self) -> None:
        self.network.close()  # a straggler (a task, a late Action) can no longer send
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for cancel in self._follow_ups.values():
            cancel()
        self._follow_ups.clear()
        self._cancel_link_timers()
        if self._save_retry is not None:
            self._save_retry()
            self._save_retry = None
        self._cancel_configure_retry()
        if self._idle_sync_done is not None:
            self._idle_sync_done.set()
            self._idle_sync_done = None
        await self.manager.stop()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.network.take_replay_dirty()  # the full state below includes the replay cache
        await self._async_save_state()

    def _spawn(self, coro: Awaitable[Any], name: str) -> None:
        task = self.entry.async_create_background_task(self.hass, coro, name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # connection events

    async def _async_on_connected(self, link: ProxyLink, proxy: ProxyCandidate) -> None:
        self._cancel_link_timers()
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_NO_PROXY}_{self.entry.entry_id}")
        self.proxy_address = proxy.address
        self.proxy_source = proxy.source
        self.proxy_source_name = proxy.source_name
        self._roam_since = None
        self._link_timeouts = 0
        self._link_timeout_nodes.clear()
        self.rssi, self.rssi_seen = proxy.rssi, proxy.seen
        self._update_rssi()
        self._notify(None)
        idle_sync = self._idle_syncing
        sync_seq = self._idle_sync_seq
        sync_force = self._idle_sync_force
        sync_done = self._idle_sync_done
        self._idle_syncing = False
        self._idle_sync_force = False
        self._idle_sync_done = None
        try:
            await self._async_connect_pass(link, is_poll=idle_sync, force=sync_force)
            self._check_keys()
        finally:
            if sync_done is not None:
                sync_done.set()
        if idle_sync and not any(record.pending for record in self.nodes.values()):
            self.manager.release_if_idle(sync_seq)

    async def _async_connect_pass(
        self, link: ProxyLink, *, is_poll: bool = False, force: bool = False
    ) -> None:
        """Set up the nodes that are not set up yet, then read every node's state.

        One pass at a time, so a catch-up after a failed save never sets up a node twice.
        """
        async with self._pass_lock:
            needs_retry = False
            for record in list(self.nodes.values()):
                if (
                    not record.configured
                    and link.is_connected
                    and not await self._async_configure(link, record)
                ):
                    needs_retry = True
            if needs_retry and link.is_connected:
                self._schedule_configure_retry()
            elif not any(not record.configured for record in self.nodes.values()):
                self._cancel_configure_retry()
            await self._async_refresh_all(link, is_poll=is_poll, force=force)

    @callback
    def _schedule_configure_retry(self) -> None:
        """Retry failed node setup while the proxy link stays up (idle_timeout=0 never drops)."""
        if self._stopping or self._configure_retry is not None:
            return
        delay = self._configure_backoff
        self._configure_backoff = min(delay * 2, CONFIGURE_RETRY_MAX)
        self._configure_retry = async_call_later(self.hass, delay, self._retry_configure)

    @callback
    def _cancel_configure_retry(self) -> None:
        if self._configure_retry is not None:
            self._configure_retry()
            self._configure_retry = None
        self._configure_backoff = CONFIGURE_RETRY_MIN

    @callback
    def _retry_configure(self, _now: datetime) -> None:
        self._configure_retry = None
        if self._stopping:
            return
        if (link := self.manager.link) is not None and any(
            not record.configured for record in self.nodes.values()
        ):
            self._spawn(self._async_connect_pass(link), "aoi_sig_mesh configure retry")

    @callback
    def _on_disconnected(self) -> None:
        # "Heard since connecting": reset here, not in _async_on_connected, because the
        # proxy's first beacon arrives while the link is still starting (before that runs).
        self._heard = False
        self._roam_since = None
        self._link_timeouts = 0
        self._link_timeout_nodes.clear()
        self._cancel_configure_retry()
        self._notify(None)
        if not self._stopping:
            self._link_down()

    @callback
    def _on_connect_failed(self) -> None:
        """A connect round found no proxy. Not idle by then: a command or start-up wanted one.

        With an idle timeout the timers the idle disconnect started have long run out (doing
        nothing, as we were idle), so start them again; a running pair is left alone, so the
        repair issue is not pushed back by every retry.
        """
        if self._stopping or self.manager.idle:
            return
        if self._link_down_timer is None and self._no_proxy_timer is None:
            self._link_down()

    @callback
    def _link_down(self) -> None:
        """Start the grace timer (nodes unavailable) and the no-proxy repair timer."""
        self._cancel_link_timers()
        self._link_down_timer = async_call_later(
            self.hass, LINK_DOWN_GRACE, self._link_down_expired
        )
        self._no_proxy_timer = async_call_later(
            self.hass, NO_PROXY_ISSUE_AFTER, self._no_proxy_expired
        )

    @callback
    def _cancel_link_timers(self) -> None:
        for timer in (self._link_down_timer, self._no_proxy_timer):
            if timer is not None:
                timer()
        self._link_down_timer = self._no_proxy_timer = None

    @callback
    def _link_down_expired(self, _now: datetime) -> None:
        self._link_down_timer = None
        if self.connected or self.manager.idle:
            return
        for record in self.nodes.values():
            record.available = False
        self._notify_all()

    @callback
    def _no_proxy_expired(self, _now: datetime) -> None:
        self._no_proxy_timer = None
        if self.connected or self.manager.idle:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_NO_PROXY}_{self.entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_NO_PROXY,
            translation_placeholders={
                "network": self.entry.title,
                "minutes": str(round(NO_PROXY_ISSUE_AFTER / 60)),
            },
        )

    def _check_keys(self) -> None:
        """Nothing decrypted since connecting (no status, no beacon): the keys are wrong."""
        if self._heard:
            return  # _on_heard already deleted the issue
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_KEYS_REJECTED}_{self.entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_KEYS_REJECTED,
            translation_placeholders={"network": self.entry.title},
        )

    # mesh traffic

    @callback
    def _on_heard(self) -> None:
        """Something decrypted: the keys are right and the active proxy link is alive."""
        self._link_timeouts = 0
        self._link_timeout_nodes.clear()
        if not self._heard:
            self._heard = True
            ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_KEYS_REJECTED}_{self.entry.entry_id}")

    @callback
    def _on_message(self, message: AccessMessage) -> None:
        self._on_heard()
        record = self.record_for(message.src)
        if record is None:
            return
        if is_vendor_opcode(message.opcode):
            if (
                Quirk.AIDOT_BATTERY in record.quirks
                or Quirk.AIDOT_SOLAR in record.quirks
                or Quirk.AIDOT_EFFECTS in record.quirks
            ) and message.opcode == OP_AIDOT_VENDOR_STATUS:
                _LOGGER.debug("AiDot vendor status from %s: %s", record.title, message.params.hex())
            else:
                if Quirk.IGNORE_VENDOR_OPCODES not in record.quirks:
                    _LOGGER.debug("Vendor opcode 0x%06X from %s", message.opcode, record.title)
                return
        record.last_seen = dt_util.utcnow()
        record.failures = 0
        record.available = True
        if (
            message.opcode == OP_AIDOT_VENDOR_STATUS
            and len(message.params) == 4
            and int.from_bytes(message.params[1:3], "little") == AIDOT_PROP_DETECTION_MODE_NEW
            and (message.src, message.params[0]) in self._ignored_detection_ack_tids
        ):
            # 0x0303 Set replies with a 1-byte status code (0x00 = OK), not the active mode;
            # ignore it so the follow-up Get updates detection_mode without a brief "Off" blip.
            self._notify(record.subentry_id)
            return
        onoff_authoritative = (
            Quirk.OFF_VIA_ONOFF in record.quirks and ROLE_ONOFF in record.node.models
        )
        separate_hsl_brightness = Quirk.SEPARATE_HSL_BRIGHTNESS in record.quirks
        prev_firmware = record.state.firmware_version
        # Seen (above) whichever element spoke; the state only from the one owning the model.
        update = (
            apply_status(
                record.state,
                message,
                onoff_authoritative=onoff_authoritative,
                separate_hsl_brightness=separate_hsl_brightness,
            )
            if status_is_for(record.node, message)
            else None
        )
        if update is not None:
            apply_status(
                record.confirmed,
                message,
                onoff_authoritative=onoff_authoritative,
                separate_hsl_brightness=separate_hsl_brightness,
            )
            record.generation += 1  # a failed command no longer reverts over this
        if (
            record.state.firmware_version is not None
            and record.state.firmware_version != prev_firmware
        ):
            self._update_device_info(record)
        self._notify(record.subentry_id)
        if update is not None and update.remaining_ms:
            self._schedule_follow_up(record, update.remaining_ms / 1000 + FOLLOW_UP_MARGIN)

    @callback
    def _on_beacon(self, beacon: SecureBeacon, outcome: BeaconOutcome) -> None:
        self._on_heard()
        issue_id = f"{ISSUE_IV_INDEX_JUMP}_{self.entry.entry_id}"
        if outcome is BeaconOutcome.TOO_FAR:
            # Proxies repeat their beacon every few seconds: warn once per IV index.
            pending = self.pending_iv_jump
            repeat = pending is not None and pending.iv_index == beacon.iv_index
            (_LOGGER.debug if repeat else _LOGGER.warning)(
                "%s: beacon IV index %d is more than one step past ours (%d); not applied",
                self.entry.title,
                beacon.iv_index,
                self.network.iv_index,
            )
            self.pending_iv_jump = beacon
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                data={"entry_id": self.entry.entry_id},
                translation_key=ISSUE_IV_INDEX_JUMP,
                translation_placeholders={
                    "network": self.entry.title,
                    "ours": str(self.network.iv_index),
                    "theirs": str(beacon.iv_index),
                },
            )
        elif outcome is BeaconOutcome.UPDATED:
            _LOGGER.info("%s: IV index now %d", self.entry.title, self.network.iv_index)
            self.pending_iv_jump = None
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    async def async_accept_iv_jump(self, beacon: SecureBeacon) -> None:
        """The user confirmed ``beacon`` (repair flow): adopt it and save it.

        Raises ``ValueError`` unless ``beacon`` is still the pending jump: the user agreed to
        that IV index, not to whichever one a proxy announced since.
        """
        if beacon != self.pending_iv_jump:
            raise ValueError("that IV index jump is no longer pending")
        old = self.network.iv_index
        self.network.accept_iv_jump(beacon)
        self.pending_iv_jump = None
        # Sends stay refused (SeqNotSaved) until the new block is on disk; a failed write is
        # retried by us (_on_save_failed), so nothing goes out before it lands.
        await self._saver.async_flush()
        if self.pending_iv_jump is None:  # a newer jump heard during the write keeps its issue
            ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_IV_INDEX_JUMP}_{self.entry.entry_id}")
        _LOGGER.warning(
            "%s: IV index jumped from %d to %d on request", self.entry.title, old, beacon.iv_index
        )

    @callback
    def _schedule_follow_up(self, record: NodeRecord, delay: float) -> None:
        if (cancel := self._follow_ups.pop(record.subentry_id, None)) is not None:
            cancel()

        @callback
        def _due(_now: datetime) -> None:
            self._follow_ups.pop(record.subentry_id, None)
            if (link := self.manager.link) is not None:
                self._spawn(self._async_refresh(link, record), "aoi_sig_mesh follow-up")

        self._follow_ups[record.subentry_id] = async_call_later(self.hass, delay, _due)

    # configuration and polling

    async def _async_configure(self, link: ProxyLink, record: NodeRecord) -> bool:
        node = replace(record.node, models=dict(record.node.models))
        before = capabilities(node)
        publish = bool(self.entry.options.get(CONF_PUBLISH_SETUP, DEFAULT_PUBLISH_SETUP))
        try:
            async with asyncio.timeout(CONFIGURE_TIMEOUT):
                result = await configure_node(link, self.network, node, publish=publish)
        except (ConfigureError, LinkClosedError, TimeoutError, SeqNotSaved) as err:
            if link.is_connected:
                _LOGGER.warning(
                    "%s: setup on the mesh failed, retrying in %.0f s: %s",
                    record.title,
                    self._configure_backoff,
                    err,
                )
            else:
                _LOGGER.warning(
                    "%s: setup on the mesh failed, retrying next connect: %s", record.title, err
                )
            return False
        finally:
            self.manager.touch()  # a long setup must not count as idle time
        _LOGGER.info(
            "%s: bound %s, publishing %s, %d-%d K",
            record.title,
            ", ".join(result.bound) or "nothing",
            ", ".join(result.published) or "nothing",
            node.kelvin_min,
            node.kelvin_max,
        )
        was_light, had_models = record.node.is_light, bool(record.node.models)
        record.node = node
        record.configured = True
        record.quirks = quirks_for(node.cid, node.pid)
        subentry = self.entry.subentries[record.subentry_id]
        data = {**subentry.data, **node.to_dict(), CONF_CONFIGURED: True}
        if capabilities(node) != before:
            _LOGGER.info("%s: Composition changed its capabilities", record.title)
        stored = subentry.data.get(CONF_ROLE)
        if stored not in ROLES or (had_models and node.is_light != was_light):
            # Automatic (no role yet), or a change of what an imported node is: the role
            # follows the node. A role chosen for a node whose models were unknown stays.
            record.role = default_role(node)
            data[CONF_ROLE] = record.role
        self.hass.config_entries.async_update_subentry(self.entry, subentry, data=data)
        self._update_device_info(record)
        return True

    @callback
    def _update_device_info(self, record: NodeRecord) -> None:
        """Composition supplies manufacturer, model and version without a reload."""
        identifier = (DOMAIN, f"{self.network_id}_{record.node.unicast:04x}")
        if (device := entry_device(self.hass, self.entry.entry_id, identifier)) is None:
            return
        from .entity import node_device_info  # entity imports this module

        info = node_device_info(self, record)
        info_dict = info.as_dict() if hasattr(info, "as_dict") else info
        dr.async_get(self.hass).async_update_device(
            device.id,
            manufacturer=info_dict.get("manufacturer"),
            model=info_dict.get("model"),
            sw_version=info_dict.get("sw_version"),
        )

    async def _async_refresh_all(
        self, link: ProxyLink, *, is_poll: bool = False, force: bool = False
    ) -> None:
        self._refreshing += 1
        try:
            for index, record in enumerate(list(self.nodes.values())):
                if index:
                    await asyncio.sleep(REFRESH_STAGGER)
                if not link.is_connected:
                    return
                await self._async_refresh(link, record, is_poll=is_poll, force=force)
        finally:
            self._refreshing -= 1

    async def _async_refresh(
        self, link: ProxyLink, record: NodeRecord, *, is_poll: bool = False, force: bool = False
    ) -> None:
        now = time.monotonic()
        has_vendor = bool(
            record.quirks & (Quirk.AIDOT_BATTERY | Quirk.AIDOT_SOLAR | Quirk.AIDOT_EFFECTS)
        )
        if (
            not force
            and is_poll
            and not record.available
            and record.last_poll_attempt is not None
            and now - record.last_poll_attempt < OFFLINE_POLL_INTERVAL
        ):
            return
        record.last_poll_attempt = now
        try:
            commands = NodeCommands(link, record.node, record.quirks, self._tids)
            if not force and is_poll and not record.available:
                await commands.probe()
                await commands.refresh()
                if has_vendor:
                    record.last_vendor_poll = now
            elif (
                not force
                and is_poll
                and has_vendor
                and record.last_vendor_poll is not None
                and now - record.last_vendor_poll < VENDOR_POLL_INTERVAL
            ):
                await commands.refresh_sig()
            else:
                await commands.refresh()
                if has_vendor:
                    record.last_vendor_poll = now
            if Quirk.AIDOT_EFFECTS in record.quirks and record.state.firmware_version is None:
                await commands.refresh_version()
        except (LinkClosedError, SeqNotSaved) as err:
            _LOGGER.debug("%s: refresh skipped: %s", record.title, err)
        except MeshTimeout:
            self._failed(record)
        finally:
            if not is_poll:
                self.manager.touch()  # only non-poll reads count as activity for idle_timeout

    async def _async_idle_sync(self, *, force: bool = False, wait_done: bool = False) -> None:
        """Briefly wake an idle-disconnected link to sync state & battery, then sleep again."""
        if self._stopping:
            return
        if self._idle_syncing:
            if wait_done and self._idle_sync_done is not None:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(COMMAND_CONNECT_TIMEOUT):
                        await self._idle_sync_done.wait()
            return
        if self._refreshing or not self.manager.idle:
            return
        done = asyncio.Event()
        self._idle_syncing = True
        self._idle_sync_seq = self.manager.activity_seq
        self._idle_sync_force = force
        self._idle_sync_done = done
        try:
            await self.manager.get_link(COMMAND_CONNECT_TIMEOUT, touch=False)
            if wait_done:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(COMMAND_CONNECT_TIMEOUT):
                        await done.wait()
        except MeshTimeout:
            self._idle_syncing = False
            self._idle_sync_force = False
            if self._idle_sync_done is done:
                self._idle_sync_done = None
            done.set()
            _LOGGER.debug("%s: idle sync skipped; no mesh proxy reachable", self.entry.title)
        except BaseException:
            self._idle_syncing = False
            self._idle_sync_force = False
            if self._idle_sync_done is done:
                self._idle_sync_done = None
            done.set()
            raise

    async def _async_poll(self, _now: datetime) -> None:
        if self.entry.pref_disable_polling:
            return
        if self._refreshing:
            _LOGGER.debug("%s: the last round of reads is still running", self.entry.title)
            return
        if (link := self.manager.link) is not None:
            if any(not record.configured for record in self.nodes.values()):
                self._spawn(self._async_connect_pass(link), "aoi_sig_mesh poll configure")
            else:
                self._spawn(self._async_refresh_all(link, is_poll=True), "aoi_sig_mesh poll")
        elif self.manager.idle and not self._idle_syncing and not self._stopping:
            self._spawn(self._async_idle_sync(), "aoi_sig_mesh idle sync")

    async def async_request_refresh(self, subentry_id: str | None = None) -> None:
        """Refresh one node (or all nodes) on demand, waking an idle link if needed."""
        if self._stopping:
            return
        if (link := self.manager.link) is not None:
            if subentry_id is not None and (record := self.nodes.get(subentry_id)) is not None:
                await self._async_refresh(link, record, is_poll=False, force=True)
            else:
                await self._async_refresh_all(link, is_poll=False, force=True)
            return
        if self.manager.idle or self._idle_syncing:
            await self._async_idle_sync(force=True, wait_done=True)

    @callback
    def _failed(self, record: NodeRecord) -> None:
        if self.connected and not self._stopping and record.available:
            self._link_timeouts += 1
            self._link_timeout_nodes.add(record.subentry_id)
            dead_link = len(self._link_timeout_nodes) >= LINK_DEAD_TIMEOUTS or (
                self.proxy_source is not None and self._link_timeouts >= LINK_DEAD_TIMEOUTS
            )
            if dead_link:
                dead_source = self.proxy_source
                for subentry_id in self._link_timeout_nodes:
                    if (
                        (node_rec := self.nodes.get(subentry_id)) is not None
                        and node_rec.available
                        and node_rec.failures > 0
                    ):
                        node_rec.failures -= 1
                self._link_timeouts = 0
                self._link_timeout_nodes.clear()
                _LOGGER.info(
                    "%s: active proxy link via %s is unresponsive; failing over",
                    self.entry.title,
                    self.proxy_source_name or dead_source or self.proxy_address,
                )
                self.manager.reconnect(dead_source=dead_source)
                return
        record.failures += 1
        if record.failures >= FAILURES_UNAVAILABLE and record.available:
            _LOGGER.info("%s: %d requests unanswered; unavailable", record.title, record.failures)
            record.available = False
            self._notify(record.subentry_id)

    # signal strength & graceful proxy roaming

    def _same_source(self, source: str | None) -> bool:
        return self.proxy_source is None or source is None or source == self.proxy_source

    @callback
    def _on_advert(self, candidate: ProxyCandidate) -> None:
        if (
            candidate.address == self.proxy_address
            and candidate.rssi is not None
            and self._same_source(candidate.source)
        ):
            self.rssi, self.rssi_seen = candidate.rssi, candidate.seen
            self._notify(None)

    @callback
    def _update_rssi(self) -> None:
        """HA's newest advert from the proxy; keep the last value when it has none."""
        if self.proxy_address is None:
            return
        seen = self.radio.last_seen(self.proxy_address)
        if (
            seen is not None
            and seen.rssi is not None
            and self._same_source(seen.source)
            and (self.rssi_seen is None or seen.seen >= self.rssi_seen)
        ):
            self.rssi, self.rssi_seen = seen.rssi, seen.seen

    @callback
    def _rssi_tick(self, _now: datetime) -> None:
        self._update_rssi()
        self._notify(None)

    def _is_idle_for_roam(self, now: float) -> bool:
        return (
            self._refreshing == 0
            and not self._pass_lock.locked()
            and not self._follow_ups
            and not any(record.pending > 0 for record in self.nodes.values())
            and now - self._last_command_at >= ROAM_IDLE_QUIET
        )

    @callback
    def _roam_tick(self, _now: datetime) -> None:
        """Gracefully switch to a much stronger Bluetooth adapter/proxy when idle."""
        if (
            self._stopping
            or not self.connected
            or self.manager.idle
            or self.rssi is None
            or self.rssi >= ROAM_GOOD_RSSI
        ):
            self._roam_since = None
            return
        now = time.monotonic()
        if now - self._last_roam_at < ROAM_COOLDOWN:
            self._roam_since = None
            return
        best: ProxyCandidate | None = None
        for candidate in self.manager.candidates():
            if candidate.rssi is None:
                continue
            different_source = (
                candidate.source is not None
                and self.proxy_source is not None
                and candidate.source != self.proxy_source
            )
            different_node = candidate.address != self.proxy_address
            if not (different_source or different_node):
                continue
            if candidate.rssi - self.rssi >= ROAM_RSSI_MARGIN:
                best = candidate
                break
        if best is None:
            self._roam_since = None
            return
        if self._roam_since is None:
            self._roam_since = now
            _LOGGER.debug(
                "%s: stronger proxy %s (%d dBm via %s) beats current %s (%d dBm via %s); "
                "waiting %.0fs to confirm",
                self.entry.title,
                best.address,
                best.rssi,
                best.source_name or best.source or "unknown",
                self.proxy_address,
                self.rssi,
                self.proxy_source_name or self.proxy_source or "unknown",
                ROAM_SUSTAIN,
            )
            return
        if now - self._roam_since < ROAM_SUSTAIN or not self._is_idle_for_roam(now):
            return
        self._last_roam_at = now
        self._roam_since = None
        _LOGGER.info(
            "%s: gracefully roaming from %s (%d dBm via %s) to %s (%d dBm via %s)",
            self.entry.title,
            self.proxy_address,
            self.rssi,
            self.proxy_source_name or self.proxy_source or "unknown",
            best.address,
            best.rssi,
            best.source_name or best.source or "unknown",
        )
        self.manager.reconnect()

    # commands (called by entities)

    async def _async_command(
        self,
        record: NodeRecord,
        action: Callable[[NodeCommands], Awaitable[None]],
        before: NodeState | None = None,
        generation: int = 0,
        *,
        count_miss: bool = True,
    ) -> None:
        """Run ``action``; on failure revert to ``before`` and raise a translated error.

        ``before`` and ``generation`` come from ``_begin``; without them nothing is reverted.
        With ``count_miss`` off, a timeout is not one of the misses that mark a node
        unavailable.
        """
        self._last_command_at = time.monotonic()
        try:
            if (link := await self._async_command_link()) is None:
                raise NoMeshLink("no mesh proxy connection")
            commands = NodeCommands(link, record.node, record.quirks, self._tids)
            try:
                await action(commands)
            except SeqNotSaved:  # the seq block's save is pending (or failed): save, retry once
                try:
                    async with asyncio.timeout(SAVE_WAIT):
                        await self._async_save_state()
                except TimeoutError as err:
                    raise SeqNotSaved("the mesh state save did not finish in time") from err
                await action(commands)
        except SeqNotSaved as err:  # the save still is not on disk
            self._revert(record, before, generation)
            raise self._error(record, "seq_not_saved") from err
        except MeshTimeout as err:  # before MeshError: an unanswered command counts as a miss
            self._revert(record, before, generation)
            if count_miss:
                self._failed(record)
            raise self._error(record, "command_failed") from err
        except LinkClosedError as err:  # no link, or it dropped: not the node's fault
            self._revert(record, before, generation)
            raise self._error(record, "not_connected") from err
        except MeshError as err:  # e.g. the TIDs ran out
            self._revert(record, before, generation)
            raise self._error(record, "command_failed") from err
        except BaseException:  # cancelled
            self._revert(record, before, generation)
            raise
        finally:
            self._last_command_at = time.monotonic()
            if before is not None:  # begun with _begin
                record.pending -= 1
        if before is not None and record.pending == 0:
            self._settle(record)
        self.manager.touch()

    async def _async_command_link(self) -> ProxyLink | None:
        """The link, waiting for a connect; None if none comes up in time or we are stopping."""
        if self._stopping:
            return None
        if (link := self.manager.link) is not None:
            self.manager.touch()
            return link
        getting = asyncio.create_task(self.manager.get_link(COMMAND_CONNECT_TIMEOUT))
        stopping = asyncio.create_task(self._stopped.wait())
        try:
            await asyncio.wait((getting, stopping), return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
            getting.cancel()  # no effect once it is done
        if not getting.done() or getting.cancelled():
            return None
        try:
            return getting.result()
        except MeshTimeout:
            return None

    def _error(self, record: NodeRecord, key: str) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": record.title},
        )

    @callback
    def _begin(self, record: NodeRecord) -> int:
        """A command starts (after its optimistic state): returns its generation."""
        record.generation += 1
        record.command_generation = record.generation
        record.pending += 1
        self._notify(record.subentry_id)
        return record.generation

    @callback
    def _settle(self, record: NodeRecord) -> None:
        """The last pending command succeeded: show what the node said.

        Every optimistic command is acknowledged, so its status is already in ``confirmed``;
        what is left in ``state`` is an older failed command's optimism (a status may carry
        only some fields, e.g. the temperature but not the brightness).
        """
        if record.state != record.confirmed:
            record.state = replace(record.confirmed)
            self._notify(record.subentry_id)

    @callback
    def _revert(self, record: NodeRecord, before: NodeState | None, generation: int) -> None:
        """Undo a failed command's optimistic state, but never over anything newer.

        No other command is pending: settle on what the node said (``before`` may still hold
        an older command's optimism, and that command has failed too). Otherwise: nothing
        happened since the command started, so restore ``before``; only statuses came in, so
        drop the optimistic fields still on top of them; or a newer command started, so its
        optimistic state stays.
        """
        if before is None:
            return
        if record.pending == 1:  # only this command (it is counted until it returns)
            record.state = replace(record.confirmed)
        elif record.generation == generation:
            record.state = before
        elif record.command_generation == generation:
            record.state = replace(record.confirmed)
        else:
            return
        self._notify(record.subentry_id)

    async def async_turn_on(
        self,
        subentry_id: str,
        *,
        lightness: int | None = None,
        hsl_lightness: int | None = None,
        kelvin: int | None = None,
        hue: int | None = None,
        saturation: int | None = None,
        preserve_hsl_color: bool = False,
        transition_ms: int | None = None,
    ) -> None:
        record = self.nodes[subentry_id]
        separate_hsl = Quirk.SEPARATE_HSL_BRIGHTNESS in getattr(record, "quirks", Quirk.NONE)
        if record.role == ROLE_SWITCH:  # a switch sends Generic OnOff only
            lightness = hsl_lightness = kelvin = hue = saturation = None
        if not separate_hsl:
            if hue is not None and lightness is None:
                lightness = (
                    min(record.state.lightness, 0x7FFF) if record.state.lightness else 0x7FFF
                )
            if (
                lightness is not None
                and kelvin is None
                and ROLE_HSL in record.node.models
                and preserve_hsl_color
                and hue is None
            ):
                if record.state.hue is not None and record.state.saturation is not None:
                    hue = record.state.hue
                    saturation = record.state.saturation
                elif ROLE_LIGHTNESS not in record.node.models:
                    hue = saturation = 0
        before = replace(record.state)
        currently_on = bool(record.confirmed.on)  # a pending command's optimism is no proof
        record.state.on = True
        if lightness is not None:
            record.state.lightness = lightness
        if hsl_lightness is not None:
            record.state.hsl_lightness = hsl_lightness
        if kelvin is not None and record.node.is_tunable:
            record.state.kelvin = max(record.node.kelvin_min, min(record.node.kelvin_max, kelvin))
            record.state.effect_slot = None
            record.confirmed.effect_slot = None
        if hue is not None:
            record.state.hue = hue
            record.state.saturation = saturation
            record.state.effect_slot = None
            record.confirmed.effect_slot = None
        if ROLE_HSL in record.node.models:
            _LOGGER.debug(
                "%s: light command lightness=%s hsl_lightness=%s kelvin=%s hue=%s saturation=%s",
                record.title,
                lightness,
                hsl_lightness,
                kelvin,
                hue,
                saturation,
            )
        generation = self._begin(record)
        await self._async_command(
            record,
            lambda commands: commands.turn_on(
                currently_on=currently_on,
                lightness=lightness,
                hsl_lightness=hsl_lightness,
                kelvin=kelvin,
                hue=hue,
                saturation=saturation,
                transition_ms=transition_ms,
            ),
            before,
            generation,
        )

    async def async_turn_off(self, subentry_id: str, *, transition_ms: int | None = None) -> None:
        record = self.nodes[subentry_id]
        onoff_only = record.role == ROLE_SWITCH
        before = replace(record.state)
        record.state.on = False
        generation = self._begin(record)
        await self._async_command(
            record,
            lambda commands: commands.turn_off(transition_ms=transition_ms, onoff_only=onoff_only),
            before,
            generation,
        )

    async def async_set_detection_mode(self, subentry_id: str, mode: int) -> None:
        record = self.nodes[subentry_id]
        before = replace(record.state)
        record.state.detection_mode = mode
        generation = self._begin(record)
        ack_key: tuple[int, int] | None = None

        async def _action(commands: NodeCommands) -> None:
            nonlocal ack_key
            tid = self._tids.next(record.node.unicast)
            ack_key = (record.node.unicast, tid)
            self._ignored_detection_ack_tids.add(ack_key)
            await commands.set_detection_mode(mode, tid=tid)

        try:
            await self._async_command(record, _action, before, generation)
        finally:
            if ack_key is not None:
                self._ignored_detection_ack_tids.discard(ack_key)

    async def async_set_effect(
        self, subentry_id: str, effect: AidotEffect, *, dimming: int | None = None
    ) -> None:
        record = self.nodes[subentry_id]
        before = replace(record.state)
        currently_on = bool(record.confirmed.on)
        record.state.on = True
        record.state.effect_slot = effect.slot_id
        generation = self._begin(record)

        async def _action(commands: NodeCommands) -> None:
            await commands.set_effect(effect, currently_on=currently_on, dimming=dimming)
            record.confirmed.on = True
            record.confirmed.effect_slot = effect.slot_id

        await self._async_command(record, _action, before, generation)

    async def async_set_energy_save(
        self, subentry_id: str, enabled: bool, *, factor: int | None = None
    ) -> None:
        record = self.nodes[subentry_id]
        before = replace(record.state)
        resolved_factor = (
            max(0, min(100, int(factor)))
            if factor is not None
            else (
                record.state.energy_save_factor
                if record.state.energy_save_factor is not None
                else DEFAULT_ENERGY_SAVE_FACTOR
            )
        )
        record.state.energy_save = enabled
        record.state.energy_save_factor = resolved_factor
        generation = self._begin(record)
        await self._async_command(
            record,
            lambda commands: commands.set_energy_save(enabled, resolved_factor),
            before,
            generation,
        )

    async def async_reset_node(self, subentry_id: str) -> None:
        """Ask the node to leave the network. Raises a translated HomeAssistantError unless
        it confirmed. Its address stays reserved in the AddressBook either way."""
        record = self.nodes[subentry_id]
        await self._async_command(record, lambda commands: commands.reset_node(), count_miss=False)
        # It forgot our keys and will count its seq from 0 if it is ever provisioned again.
        self.async_forget_node(record.node.unicast, record.node.element_count)

    @callback
    def async_setup_again(self, subentry_id: str) -> None:
        """Run the setup on the mesh again (Composition, AppKey, binds, publication, Health):
        now if connected, else on the next connect. The role is kept."""
        record = self.nodes[subentry_id]
        record.configured = False
        if (link := self.manager.link) is not None:
            self._spawn(self._async_connect_pass(link), "aoi_sig_mesh setup again")
        elif not self._stopping:  # idle or down: connect now, the connect pass sets it up
            self._spawn(self._async_nudge_connect(), "aoi_sig_mesh setup again connect")

    async def _async_nudge_connect(self) -> None:
        """Ask the manager for a link; its connect pass does the work. A miss is harmless: the
        node is set up on the next connect."""
        try:
            await self.manager.get_link(COMMAND_CONNECT_TIMEOUT)
        except MeshError as err:  # MeshTimeout, or a link that dropped at once
            _LOGGER.debug("%s: no connect for setup again: %s", self.entry.title, err)

    async def async_identify(self, subentry_id: str) -> None:
        record = self.nodes[subentry_id]
        currently_on = bool(record.confirmed.on)  # the blinks end where the node really is
        # Its only timeout is a plug's Health Attention, which an unbound Health Server drops
        # silently: that says nothing about whether the node is reachable.
        await self._async_command(
            record, lambda commands: commands.identify(currently_on=currently_on), count_miss=False
        )

    @callback
    def async_reconnect(self) -> None:
        self.manager.reconnect()
