"""Home Assistant Bluetooth as a mesh.connection.MeshRadio."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any

import bleak_retry_connector
from bleak_retry_connector import establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .const import PROVISIONING_SERVICE_UUID, PROXY_SERVICE_UUID
from .gatt import BleakGattTransport
from .mesh.connection import ProxyCandidate
from .mesh.errors import MeshError
from .mesh.provisioner import UnprovisionedDevice, parse_provisioning_service_data
from .mesh.quirks import CID_AIDOT

# Needs at least 3 attempts so habluetooth's failure penalty (0.51/failure -> 1.02 after 2)
# routes Attempt 3 away from a half-open dead ESPHome proxy to local hci0.
CONNECT_ATTEMPTS = 3
AIDOT_ADV_MANUFACTURER_ID = 0x2304  # PHYPLUS / AiDot unprovisioned BLE Mesh advert company ID


def candidate_from_info(
    info: bluetooth.BluetoothServiceInfoBleak, *, source_name: str | None = None
) -> ProxyCandidate:
    source = getattr(info, "source", None)
    return ProxyCandidate(
        address=info.address.upper(),
        name=info.name or None,
        rssi=info.rssi,
        service_data=info.service_data.get(PROXY_SERVICE_UUID),
        seen=info.time,
        source=source,
        source_name=source_name,
    )


def _is_proxy(info: bluetooth.BluetoothServiceInfoBleak) -> bool:
    return PROXY_SERVICE_UUID in info.service_uuids or PROXY_SERVICE_UUID in info.service_data


class HaBluetoothRadio:
    """Adverts from every HA scanner (local adapter and ESPHome proxies); bleak connections
    through ``establish_connection``, which follows HA's connection-slot rules."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._avoid_sources: dict[str, float] = {}
        self.last_connect_source: str | None = None
        self.last_connect_source_name: str | None = None

    def avoid_source(self, source: str, seconds: float) -> None:
        """Temporarily prefer other Bluetooth scanners over ``source`` when connecting."""
        self._avoid_sources[source] = time.monotonic() + seconds

    def _active_avoid_sources(self) -> set[str]:
        now = time.monotonic()
        self._avoid_sources = {src: exp for src, exp in self._avoid_sources.items() if exp > now}
        return set(self._avoid_sources)

    def _ble_device(self, address: str) -> tuple[Any, str | None]:
        avoid = self._active_avoid_sources()
        if avoid:
            scanner_devices_fn = getattr(bluetooth, "async_scanner_devices_by_address", None)
            if callable(scanner_devices_fn):
                with contextlib.suppress(Exception):
                    devices = scanner_devices_fn(self._hass, address, connectable=True)
                    healthy = [
                        sd
                        for sd in devices
                        if getattr(getattr(sd, "scanner", None), "source", None) not in avoid
                    ]
                    if healthy:
                        chosen = healthy[0]
                        src = getattr(getattr(chosen, "scanner", None), "source", None)
                        return chosen.ble_device, src
        device = bluetooth.async_ble_device_from_address(self._hass, address, connectable=True)
        src = None
        details = getattr(device, "details", None)
        if isinstance(details, dict):
            src = details.get("source")
        return device, src

    def _scanner_name(self, source: str | None) -> str | None:
        if not source:
            return None
        with contextlib.suppress(Exception):
            scanner = bluetooth.async_scanner_by_source(self._hass, source)
            if scanner is not None and getattr(scanner, "name", None):
                return str(scanner.name)
        return None

    def proxies(self) -> list[ProxyCandidate]:
        return [
            candidate_from_info(info, source_name=self._scanner_name(getattr(info, "source", None)))
            for info in bluetooth.async_discovered_service_info(self._hass, connectable=True)
            if _is_proxy(info)
        ]

    def last_seen(self, address: str) -> ProxyCandidate | None:
        info = bluetooth.async_last_service_info(self._hass, address, connectable=False)
        if info is None:
            return None
        return candidate_from_info(
            info, source_name=self._scanner_name(getattr(info, "source", None))
        )

    def subscribe(self, callback_: Callable[[ProxyCandidate], None]) -> Callable[[], None]:
        @callback
        def _on_advert(
            info: bluetooth.BluetoothServiceInfoBleak, _change: bluetooth.BluetoothChange
        ) -> None:
            callback_(
                candidate_from_info(
                    info, source_name=self._scanner_name(getattr(info, "source", None))
                )
            )

        return bluetooth.async_register_callback(
            self._hass,
            _on_advert,
            bluetooth.BluetoothCallbackMatcher(service_uuid=PROXY_SERVICE_UUID, connectable=True),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )

    def unprovisioned(self) -> list[UnprovisionedDevice]:
        """Factory-reset nodes advertising 0x1827, strongest first."""
        found = []
        for info in bluetooth.async_discovered_service_info(self._hass, connectable=True):
            data = info.service_data.get(PROVISIONING_SERVICE_UUID)
            parsed = parse_provisioning_service_data(data) if data is not None else None
            if parsed is None:
                continue
            scanner = bluetooth.async_scanner_by_source(self._hass, info.source)
            mfg = getattr(info, "manufacturer_data", None) or {}
            cid_hint = CID_AIDOT if (CID_AIDOT in mfg or AIDOT_ADV_MANUFACTURER_ID in mfg) else None
            found.append(
                UnprovisionedDevice(
                    address=info.address.upper(),
                    name=info.name or None,
                    rssi=info.rssi,
                    uuid=parsed[0],
                    oob_info=parsed[1],
                    remote=isinstance(scanner, bluetooth.BaseHaRemoteScanner),
                    cid_hint=cid_hint,
                )
            )
        found.sort(key=lambda d: -999 if d.rssi is None else d.rssi, reverse=True)
        return found

    async def connect(self, address: str) -> BleakGattTransport:
        info = None
        with contextlib.suppress(RuntimeError):
            info = bluetooth.async_last_service_info(self._hass, address, connectable=True)
        # Skip the GATT service cache if we have not seen a 0x1828 proxy advert yet (e.g.
        # immediately after PB-GATT provisioning when the device just swapped 0x1827 -> 0x1828).
        use_cache = info is not None and _is_proxy(info)
        return await self._connect(
            address,
            BleakGattTransport(),
            f"AoI mesh proxy {address}",
            use_services_cache=use_cache,
        )

    async def connect_provisioning(self, address: str) -> BleakGattTransport:
        """A PB-GATT connection: separate from the network's proxy link, never cached."""
        return await self._connect(
            address,
            BleakGattTransport.provisioning(),
            f"AoI mesh provisioning {address}",
            use_services_cache=False,
        )

    async def _connect(
        self,
        address: str,
        transport: BleakGattTransport,
        name: str,
        *,
        use_services_cache: bool = True,
    ) -> BleakGattTransport:
        device, source = self._ble_device(address)
        if device is None:
            raise MeshError(f"{address} is not in range of any connectable Bluetooth adapter")
        self.last_connect_source = source
        self.last_connect_source_name = self._scanner_name(source)

        def _next_device() -> Any:
            nxt, nxt_src = self._ble_device(address)
            if nxt is not None:
                self.last_connect_source = nxt_src
                self.last_connect_source_name = self._scanner_name(nxt_src)
                return nxt
            return device

        client = await establish_connection(
            # Looked up now: HA's bluetooth manager swaps this attribute for its own wrapper.
            bleak_retry_connector.BleakClientWithServiceCache,
            device,
            name,
            disconnected_callback=transport.handle_disconnect,
            max_attempts=CONNECT_ATTEMPTS,
            use_services_cache=use_services_cache,
            ble_device_callback=_next_device,
        )
        connected_scanner = getattr(client, "_connected_scanner", None)
        if connected_scanner is not None and getattr(connected_scanner, "source", None):
            self.last_connect_source = str(connected_scanner.source)
            self.last_connect_source_name = (
                str(connected_scanner.name)
                if getattr(connected_scanner, "name", None)
                else self._scanner_name(self.last_connect_source)
            )
        try:
            await transport.async_attach(client)
        except BaseException:  # includes CancelledError: ConnectionManager cancels connects
            # Shielded, so a second cancel cannot leave the client connected.
            await asyncio.shield(asyncio.ensure_future(transport.close()))
            raise
        return transport
