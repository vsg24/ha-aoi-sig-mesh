"""Diagnostic sensors: signal strength (with its age), connected via, last seen."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.aoi_sig_mesh import coordinator as coordinator_module
from custom_components.aoi_sig_mesh.const import DOMAIN
from custom_components.aoi_sig_mesh.coordinator import MeshCoordinator
from custom_components.aoi_sig_mesh.sensor import ATTR_AGE, SignalStrengthSensor
from tests.sim.mesh_sim import SimMesh, SimNode
from tests.sim.sim_radio import BULB_MAC, SimRadio

from .conftest import NETWORK_ID, make_entry, node_data, setup_entry, until

SIGNAL = "sensor.home_mesh_signal_strength"
VIA = "sensor.home_mesh_connected_via"
FOREIGN = "AA:BB:CC:00:00:01"  # a proxy that is not one of our nodes


async def test_signal_strength_follows_the_proxy_adverts(
    hass: HomeAssistant, radio: SimRadio, bulb_entry: Any
) -> None:
    assert hass.states.get(SIGNAL).state == "-60"

    radio.advertise(rssi=-71)
    await hass.async_block_till_done()

    state = hass.states.get(SIGNAL)
    assert state.state == "-71"
    assert state.attributes["unit_of_measurement"] == "dBm"
    assert state.attributes["age"] == 0


async def test_signal_strength_keeps_the_last_value_and_shows_its_age(
    hass: HomeAssistant, radio: SimRadio, bulb_entry: Any
) -> None:
    """While connected the proxy stops advertising; the last RSSI stays, with its age."""
    coordinator: MeshCoordinator = bulb_entry.runtime_data
    radio.forget()
    coordinator.rssi_seen -= 125  # the advert was heard two minutes ago

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    state = hass.states.get(SIGNAL)
    assert state.state == "-60"
    assert state.attributes["age"] >= 125


async def test_age_is_not_recorded() -> None:
    assert ATTR_AGE in SignalStrengthSensor._unrecorded_attributes


async def test_connected_via_names_our_own_node(hass: HomeAssistant, bulb_entry: Any) -> None:
    state = hass.states.get(VIA)

    assert state.state == "Desk lamp"
    assert state.attributes["address"] == BULB_MAC


async def test_last_seen_is_disabled_by_default(hass: HomeAssistant, bulb_entry: Any) -> None:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{NETWORK_ID}_00b0_last_seen"
    )

    assert entity_id is not None
    assert (
        er.async_get(hass).async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    )
    assert hass.states.get(entity_id) is None


async def _enable_last_seen(hass: HomeAssistant, entry: Any) -> str:
    """Enable the (disabled by default) last-seen sensor and reload so it is added."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{NETWORK_ID}_00b0_last_seen")
    registry.async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return entity_id


async def test_last_seen_reports_when_the_node_was_last_heard(
    hass: HomeAssistant, bulb_entry: Any
) -> None:
    started = dt_util.utcnow()
    entity_id = await _enable_last_seen(hass, bulb_entry)
    coordinator: MeshCoordinator = bulb_entry.runtime_data
    record = next(iter(coordinator.nodes.values()))

    await until(lambda: record.last_seen is not None and hass.states.get(entity_id).state)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.attributes["device_class"] == "timestamp"
    assert dt_util.parse_datetime(state.state) == record.last_seen.replace(microsecond=0)
    assert record.last_seen >= started


async def test_last_seen_stays_available_while_the_node_is_unavailable(
    hass: HomeAssistant, radio: SimRadio, bulb_entry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coordinator_module, "LINK_DOWN_GRACE", 0.1)
    entity_id = await _enable_last_seen(hass, bulb_entry)
    coordinator: MeshCoordinator = bulb_entry.runtime_data
    record = next(iter(coordinator.nodes.values()))
    await until(lambda: record.last_seen is not None)
    heard = record.last_seen

    radio.forget()
    radio.transports[-1].drop()
    await until(lambda: not record.available)
    await hass.async_block_till_done()

    assert hass.states.get("light.desk_lamp").state == "unavailable"
    shown = dt_util.parse_datetime(hass.states.get(entity_id).state)
    assert shown == heard.replace(microsecond=0)  # a timestamp state is shown to the second


async def test_connected_via_clears_on_disconnect(
    hass: HomeAssistant, radio: SimRadio, bulb_entry: Any
) -> None:
    coordinator: MeshCoordinator = bulb_entry.runtime_data
    radio.forget()
    radio.transports[-1].drop()
    await until(lambda: not coordinator.connected)

    await until(lambda: hass.states.get(VIA).state == "unknown")
    assert hass.states.get(VIA).attributes["address"] is None


@pytest.mark.parametrize(("name", "shown"), [("Hall proxy", "Hall proxy"), (None, FOREIGN)])
async def test_connected_via_a_foreign_proxy_shows_its_name_else_its_mac(
    hass: HomeAssistant,
    sim: SimMesh,
    bulb: SimNode,
    radio: SimRadio,
    name: str | None,
    shown: str,
) -> None:
    """A proxy that is not one of our nodes: its advertised name, or its MAC without one."""
    radio.advertise(FOREIGN, name=name)
    entry = make_entry(("Desk lamp", node_data(bulb)))
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected)
    await hass.async_block_till_done()

    state = hass.states.get(VIA)
    assert state.state == shown
    assert state.attributes["address"] == FOREIGN
    await hass.config_entries.async_unload(entry.entry_id)


async def test_battery_sensor_is_created_for_aidot_sl5c_and_updates(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
) -> None:
    from custom_components.aoi_sig_mesh.mesh.models import OP_AIDOT_VENDOR_STATUS
    from custom_components.aoi_sig_mesh.mesh.proxy import AccessMessage

    lamp = sim.add_node("hsl", unicast=0x00B0)
    radio.advertise()
    data = {**node_data(lamp), "cid": 0x0504, "pid": 0x6212}
    entry = make_entry(("Spotlight", data))
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{NETWORK_ID}_00b0_battery"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "unknown"

    coordinator._on_message(
        AccessMessage(
            src=0x00B0,
            dst=0x0001,
            opcode=OP_AIDOT_VENDOR_STATUS,
            params=bytes.fromhex("0100100001024b01"),  # 75%, charging=True, external=False
            dev_key=False,
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "75"
    assert state.attributes["device_class"] == "battery"
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["charging"] is True
    assert state.attributes["external_power"] is False
    await hass.config_entries.async_unload(entry.entry_id)


async def test_aidot_sl5c_solar_binary_sensors_select_and_energy_save_switch(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
) -> None:
    lamp = sim.add_node("hsl", unicast=0x00B0, aidot_solar=True)
    lamp.battery = 65
    lamp.charging = True
    lamp.external_power = False
    lamp.solar_light = True
    lamp.detection_mode = 10  # solar_luminance
    lamp.energy_save = False
    lamp.energy_save_factor = 80
    radio.advertise()
    data = {**node_data(lamp), "cid": 0x0504, "pid": 0x6212}
    entry = make_entry(("Spotlight", data))
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected)

    registry = er.async_get(hass)
    charging_id = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{NETWORK_ID}_00b0_charging"
    )
    solar_id = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{NETWORK_ID}_00b0_solar_light"
    )
    mode_id = registry.async_get_entity_id("select", DOMAIN, f"{NETWORK_ID}_00b0_detection_mode")
    energy_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{NETWORK_ID}_00b0_energy_save_mode"
    )
    assert all((charging_id, solar_id, mode_id, energy_id))

    await until(
        lambda: (
            hass.states.get(charging_id).state == "on"
            and hass.states.get(solar_id).state == "on"
            and hass.states.get(mode_id).state == "solar_luminance"
            and hass.states.get(energy_id).state == "off"
        )
    )
    await hass.async_block_till_done()

    assert hass.states.get(charging_id).attributes["device_class"] == "battery_charging"
    assert hass.states.get(charging_id).attributes["external_power"] is False
    assert hass.states.get(solar_id).attributes["device_class"] == "light"
    assert hass.states.get(mode_id).attributes["options"] == ["solar_luminance", "solar_light"]
    assert hass.states.get(energy_id).attributes["energy_saving_factor"] == 80

    seen_modes: list[str] = []
    unsub = hass.bus.async_listen(
        "state_changed",
        lambda event: (
            seen_modes.append(event.data["new_state"].state)
            if event.data.get("entity_id") == mode_id and event.data.get("new_state") is not None
            else None
        ),
    )
    try:
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": mode_id, "option": "solar_light"},
            blocking=True,
        )
    finally:
        unsub()
    assert lamp.detection_mode == 11
    assert hass.states.get(mode_id).state == "solar_light"
    assert "off" not in seen_modes

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": energy_id},
        blocking=True,
    )
    assert lamp.energy_save is True
    assert hass.states.get(energy_id).state == "on"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": energy_id},
        blocking=True,
    )
    assert lamp.energy_save is False
    assert hass.states.get(energy_id).state == "off"

    # Energy saving level number slider
    factor_id = registry.async_get_entity_id(
        "number", DOMAIN, f"{NETWORK_ID}_00b0_energy_save_factor"
    )
    assert factor_id is not None
    assert hass.states.get(factor_id).state == "80.0"
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": factor_id, "value": 60},
        blocking=True,
    )
    assert lamp.energy_save_factor == 60
    assert lamp.energy_save is False
    assert hass.states.get(factor_id).state == "60.0"

    # Firmware version updated in device registry & light effects work end-to-end
    from homeassistant.helpers import device_registry as dr

    light_id = registry.async_get_entity_id("light", DOMAIN, f"{NETWORK_ID}_00b0_light")
    assert light_id is not None
    await until(
        lambda: (
            dr.async_get(hass).async_get(registry.async_get(light_id).device_id).sw_version
            == "2.1.5"
        )
    )
    assert "Rainbow" in hass.states.get(light_id).attributes["effect_list"]
    assert hass.states.get(light_id).attributes["battery_level"] == 65

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": light_id, "effect": "Rainbow"},
        blocking=True,
    )
    assert lamp.effect_slot == 7
    assert hass.states.get(light_id).attributes["effect"] == "Rainbow"

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": light_id, "effect": "off"},
        blocking=True,
    )
    assert hass.states.get(light_id).attributes.get("effect") is None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_non_aidot_node_does_not_create_solar_entities(
    hass: HomeAssistant, bulb_entry: Any
) -> None:
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("binary_sensor", DOMAIN, f"{NETWORK_ID}_00b0_charging") is None
    )
    assert (
        registry.async_get_entity_id("binary_sensor", DOMAIN, f"{NETWORK_ID}_00b0_solar_light")
        is None
    )
    assert (
        registry.async_get_entity_id("select", DOMAIN, f"{NETWORK_ID}_00b0_detection_mode") is None
    )
    assert (
        registry.async_get_entity_id("switch", DOMAIN, f"{NETWORK_ID}_00b0_energy_save_mode")
        is None
    )


async def test_graceful_roam_upgrades_to_stronger_proxy_when_idle(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When connected through a weak local adapter, roam once a stronger proxy sustains +12 dB."""
    monkeypatch.setattr(coordinator_module, "ROAM_SUSTAIN", 0.05)
    monkeypatch.setattr(coordinator_module, "ROAM_IDLE_QUIET", 0.0)
    monkeypatch.setattr(coordinator_module, "ROAM_COOLDOWN", 600.0)
    lamp = sim.add_node("hsl", unicast=0x00B0)
    radio.advertise(BULB_MAC, rssi=-68, source="AA:AA:AA:AA:AA:01", source_name="hci0")
    entry = make_entry(("Yard 1", node_data(lamp, mac=BULB_MAC)))
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected and coordinator.proxy_source == "AA:AA:AA:AA:AA:01")
    await until(lambda: coordinator._refreshing == 0 and not coordinator._pass_lock.locked())
    assert hass.states.get(VIA).attributes["adapter"] == "hci0"

    # Stronger ESPHome proxy hears the same spotlight at -40 dBm (+28 dB):
    # active link RSSI must NOT be masked by the other scanner's advert.
    radio.advertise(BULB_MAC, rssi=-40, source="AA:AA:AA:AA:AA:02", source_name="c5-proxy")
    await hass.async_block_till_done()
    assert coordinator.rssi == -68

    # First roam tick starts the sustain timer (does not switch immediately).
    initial_connects = len(radio.connects)
    coordinator._roam_tick(dt_util.utcnow())
    assert len(radio.connects) == initial_connects

    # Wait past ROAM_SUSTAIN, but hold a pending command: must wait until idle.
    await asyncio.sleep(0.06)
    record = next(iter(coordinator.nodes.values()))
    record.pending = 1
    coordinator._roam_tick(dt_util.utcnow())
    assert len(radio.connects) == initial_connects

    # Once idle, next tick gracefully hands off to c5-proxy.
    record.pending = 0
    coordinator._roam_tick(dt_util.utcnow())
    await until(lambda: coordinator.connected and coordinator.proxy_source == "AA:AA:AA:AA:AA:02")
    assert coordinator.rssi == -40
    assert hass.states.get(VIA).attributes["adapter"] == "c5-proxy"

    # Now at -40 dBm (>= ROAM_GOOD_RSSI) and inside cooldown: another scanner never causes flap.
    connects_after_roam = len(radio.connects)
    radio.advertise(BULB_MAC, rssi=-25, source="AA:AA:AA:AA:AA:03", source_name="other-proxy")
    coordinator._roam_tick(dt_util.utcnow())
    await asyncio.sleep(0.06)
    coordinator._roam_tick(dt_util.utcnow())
    assert len(radio.connects) == connects_after_roam
    await hass.config_entries.async_unload(entry.entry_id)


async def test_dead_proxy_link_fails_over_to_healthy_scanner_without_unavailable(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
) -> None:
    """Two unanswered timeouts on a half-open proxy link trigger immediate failover to hci0."""
    lamp1 = sim.add_node("hsl", unicast=0x00B0)
    lamp2 = sim.add_node("hsl", unicast=0x00C0)
    mac2 = "DC:23:50:00:00:20"
    radio.advertise(BULB_MAC, rssi=-45, source="AA:AA:AA:AA:AA:02", source_name="c5-proxy")
    radio.advertise(mac2, rssi=-80, source="AA:AA:AA:AA:AA:01", source_name="hci0")
    entry = make_entry(
        ("Yard 1", node_data(lamp1, mac=BULB_MAC)),
        ("Yard 2", node_data(lamp2, mac=mac2)),
    )
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected and coordinator.proxy_source == "AA:AA:AA:AA:AA:02")
    await until(lambda: coordinator._refreshing == 0 and not coordinator._pass_lock.locked())

    rec1, rec2 = list(coordinator.nodes.values())
    # Simulate two timeouts with zero replies while c5-proxy's TCP socket is still half-open.
    coordinator._failed(rec1)
    coordinator._failed(rec2)

    # Dead scanner AA:...:02 is deprioritized, so failover connects to mac2 via hci0 immediately.
    await until(lambda: coordinator.connected and coordinator.proxy_source == "AA:AA:AA:AA:AA:01")
    assert rec1.available is True
    assert rec2.available is True
    assert hass.states.get(VIA).attributes["adapter"] == "hci0"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_offline_node_polling_backs_off_and_ignores_dead_link(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline/depleted nodes are skipped until OFFLINE_POLL_INTERVAL and use a single probe."""
    monkeypatch.setattr(coordinator_module, "OFFLINE_POLL_INTERVAL", 1800.0)
    monkeypatch.setattr(coordinator_module, "VENDOR_POLL_INTERVAL", 1800.0)
    lamp = sim.add_node("hsl", unicast=0x00B0, aidot_solar=True)
    radio.advertise(BULB_MAC, rssi=-60, source="AA:AA:AA:AA:AA:01", source_name="hci0")
    data = {**node_data(lamp, mac=BULB_MAC), "cid": 0x0504, "pid": 0x6212}
    entry = make_entry(("Yard 4", data))
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected and coordinator._refreshing == 0)
    record = next(iter(coordinator.nodes.values()))
    assert record.last_vendor_poll is not None

    # Mark node unavailable (e.g. battery hit 9% cutoff) and silence it.
    record.available = False
    sim.silent = True
    before_packets = len(lamp.received)
    before_connects = len(radio.connects)

    # Poll inside OFFLINE_POLL_INTERVAL: skipped completely (zero wasted mesh traffic).
    await coordinator._async_refresh(coordinator.manager.link, record, is_poll=True)
    assert len(lamp.received) == before_packets
    assert len(radio.connects) == before_connects

    # Even if two offline failures happen, they must NOT trigger dead-link reconnect.
    coordinator._failed(record)
    coordinator._failed(record)
    assert len(radio.connects) == before_connects
    await hass.config_entries.async_unload(entry.entry_id)


async def test_idle_network_wakes_on_poll_to_sync_autonomous_changes(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
) -> None:
    """An idle-disconnected network briefly wakes on POLL_INTERVAL to pick up local state."""
    from custom_components.aoi_sig_mesh.const import CONF_IDLE_TIMEOUT, CONF_PUBLISH_SETUP

    lamp = sim.add_node("hsl", unicast=0x00B0, aidot_solar=True)
    radio.advertise(BULB_MAC, rssi=-60, source="AA:AA:AA:AA:AA:01", source_name="hci0")
    data = {**node_data(lamp, mac=BULB_MAC), "cid": 0x0504, "pid": 0x6212}
    entry = make_entry(
        ("Yard 3", data),
        options={CONF_IDLE_TIMEOUT: 0.005, CONF_PUBLISH_SETUP: True},  # 0.3s idle disconnect
    )
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected and coordinator._refreshing == 0)
    await until(lambda: coordinator.manager.idle and not coordinator.connected)

    # Light turns itself on autonomously (e.g. Dusk-to-Dawn) while HA is idle-disconnected.
    lamp.on = True
    lamp.battery = 42
    async_fire_time_changed(hass, dt_util.utcnow() + coordinator_module.POLL_INTERVAL)
    await until(lambda: next(iter(coordinator.nodes.values())).state.on is True)
    # Then returns cleanly to idle sleep.
    await until(lambda: coordinator.manager.idle and not coordinator.connected)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_idle_sync_disconnects_immediately_without_waiting_for_idle_timeout(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
) -> None:
    """An idle-sync poll drops the BLE link right after syncing instead of waiting idle_timeout."""
    from custom_components.aoi_sig_mesh.const import (
        CONF_IDLE_TIMEOUT,
        CONF_POLL_INTERVAL,
        CONF_PUBLISH_SETUP,
    )

    lamp = sim.add_node("hsl", unicast=0x00B0, aidot_solar=True)
    radio.advertise(BULB_MAC, rssi=-60, source="AA:AA:AA:AA:AA:01", source_name="hci0")
    data = {**node_data(lamp, mac=BULB_MAC), "cid": 0x0504, "pid": 0x6212}
    entry = make_entry(
        ("Yard 3", data),
        options={
            CONF_IDLE_TIMEOUT: 0.005,  # 0.3s to reach initial idle
            CONF_POLL_INTERVAL: 120,
            CONF_PUBLISH_SETUP: True,
        },
    )
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected and coordinator._refreshing == 0)
    await until(lambda: coordinator.manager.idle and not coordinator.connected)

    # Raise idle_timeout to 60s before the background poll so waiting out idle_timeout would fail.
    coordinator.manager._idle_timeout = 60.0
    lamp.on = True
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=120))
    await until(lambda: next(iter(coordinator.nodes.values())).state.on is True)
    await until(lambda: coordinator.manager.idle and not coordinator.connected, timeout=2.0)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_update_entity_refreshes_on_demand_while_idle(
    hass: HomeAssistant,
    sim: SimMesh,
    radio: SimRadio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """homeassistant.update_entity wakes an idle link, forces fresh telemetry, and sleeps again."""
    from homeassistant.setup import async_setup_component

    from custom_components.aoi_sig_mesh.const import (
        CONF_IDLE_TIMEOUT,
        CONF_POLL_INTERVAL,
        CONF_PUBLISH_SETUP,
    )

    assert await async_setup_component(hass, "homeassistant", {})
    monkeypatch.setattr(coordinator_module, "VENDOR_POLL_INTERVAL", 1800.0)
    lamp = sim.add_node("hsl", unicast=0x00B0, aidot_solar=True)
    lamp.battery = 50
    radio.advertise(BULB_MAC, rssi=-60, source="AA:AA:AA:AA:AA:01", source_name="hci0")
    data = {**node_data(lamp, mac=BULB_MAC), "cid": 0x0504, "pid": 0x6212}
    entry = make_entry(
        ("Yard 3", data),
        options={
            CONF_IDLE_TIMEOUT: 0.005,
            CONF_POLL_INTERVAL: 0,  # periodic polling off
            CONF_PUBLISH_SETUP: True,
        },
    )
    coordinator = await setup_entry(hass, entry)
    await until(lambda: coordinator.connected and coordinator._refreshing == 0)
    await until(lambda: coordinator.manager.idle and not coordinator.connected)

    coordinator.manager._idle_timeout = 60.0
    lamp.battery = 37
    lamp.on = True
    battery_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{NETWORK_ID}_00b0_battery"
    )
    assert battery_id is not None

    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": [battery_id]},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(battery_id).state == "37"
    assert next(iter(coordinator.nodes.values())).state.on is True
    await until(lambda: coordinator.manager.idle and not coordinator.connected, timeout=2.0)
    await hass.config_entries.async_unload(entry.entry_id)
