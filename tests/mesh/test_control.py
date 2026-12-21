import asyncio

import pytest

from mesh import control, proxy
from mesh.config import OP_NODE_RESET
from mesh.control import (
    NodeCommands,
    NodeState,
    StatusUpdate,
    TidCounter,
    apply_status,
    status_is_for,
)
from mesh.errors import MeshError, MeshTimeout
from mesh.models import (
    OP_CTL_SET,
    OP_CTL_STATUS,
    OP_CTL_TEMP_SET,
    OP_CTL_TEMP_STATUS,
    OP_HEALTH_ATTENTION_SET,
    OP_HSL_SET,
    OP_HSL_STATUS,
    OP_LIGHTNESS_SET,
    OP_LIGHTNESS_STATUS,
    OP_ONOFF_SET,
    OP_ONOFF_SET_UNACK,
    OP_ONOFF_STATUS,
    ctl_set,
    onoff_set,
)
from mesh.network import MeshNetwork
from mesh.node import MeshNode
from mesh.proxy import AccessMessage, ProxyLink
from mesh.quirks import AIDOT_SOLAR_SPOTLIGHTS_SL5C, Quirk, quirks_for
from tests.sim.mesh_sim import APP_KEY, CLIENT, NET_KEY, SimMesh, run


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(proxy, "REQUEST_TIMEOUT", 0.2)
    monkeypatch.setattr(control, "BLINK_INTERVAL", 0.0)
    monkeypatch.setattr(control, "ATTENTION_TIMEOUT", 0.1)


def node_for(sim_node, **overrides) -> MeshNode:
    node = MeshNode(unicast=sim_node.unicast, element_count=1, dev_key=sim_node.dev_key)
    node.apply_composition(sim_node.composition())
    for key, value in overrides.items():
        setattr(node, key, value)
    return node


async def open_link(sim, state=None):
    network = MeshNetwork(net_key=NET_KEY, app_key=APP_KEY, address=CLIENT)
    state = NodeState() if state is None else state
    link = ProxyLink(
        network,
        sim.connect(),
        dev_key_for=sim.dev_key_for,
        on_message=lambda message: apply_status(state, message),
    )
    await link.start()
    return link, state


def sets(sim_node):
    return [(dst, opcode) for dst, opcode, _ in sim_node.received if opcode != 0x8201]


def msg(opcode, params):
    return AccessMessage(0x00B0, CLIENT, opcode, bytes.fromhex(params), dev_key=False)


def test_apply_status_prefers_target_and_keeps_lightness_while_off():
    state = NodeState()
    assert apply_status(state, msg(OP_LIGHTNESS_STATUS, "0080")) == StatusUpdate(None)
    assert (state.on, state.lightness) == (True, 0x8000)
    update = apply_status(state, msg(OP_LIGHTNESS_STATUS, "00800000" + "0a"))
    assert update == StatusUpdate(1000)
    assert (state.on, state.lightness) == (False, 0x8000)
    apply_status(state, msg(OP_CTL_STATUS, "ffffa00f"))
    assert (state.on, state.lightness, state.kelvin) == (True, 0xFFFF, 4000)
    apply_status(state, msg(OP_CTL_TEMP_STATUS, "8c0a0000"))
    assert state.kelvin == 2700
    apply_status(state, msg(OP_ONOFF_STATUS, "00"))
    assert state.on is False


def test_apply_status_ignores_other_and_malformed_messages():
    state = NodeState()
    assert apply_status(state, msg(0x8007, "05")) is None
    assert apply_status(state, msg(OP_LIGHTNESS_STATUS, "00")) is None
    assert state == NodeState()


@pytest.mark.parametrize(
    ("opcode", "params"),
    [
        (OP_ONOFF_STATUS, ""),
        (OP_ONOFF_STATUS, "0001"),
        (OP_ONOFF_STATUS, "00010a00"),
        (OP_CTL_STATUS, "ffffa0"),
        (OP_CTL_STATUS, "ffffa00f00"),
        (OP_CTL_STATUS, "ffffa00fffffa00f"),
        (OP_CTL_TEMP_STATUS, "8c0a00"),
        (OP_CTL_TEMP_STATUS, "8c0a000000"),
        (OP_CTL_TEMP_STATUS, "8c0a00008c0a0000"),
    ],
)
def test_apply_status_ignores_a_status_of_the_wrong_length(opcode, params):
    state = NodeState()
    assert apply_status(state, msg(opcode, params)) is None
    assert state == NodeState()


@pytest.mark.parametrize(
    ("opcode", "params", "expected", "remaining_ms"),
    [
        # present off, target on, 0x05 = 5 x 100 ms
        (OP_ONOFF_STATUS, "000105", NodeState(on=True), 500),
        # 0x3F steps means the remaining time is unknown
        (OP_ONOFF_STATUS, "00013f", NodeState(on=True), None),
        (OP_ONOFF_STATUS, "01007f", NodeState(on=False), None),
        # present 0x1000 / 2700 K, target 0x8000 / 4000 K, 0x41 = 1 x 1 s
        (OP_CTL_STATUS, "00108c0a0080a00f41", NodeState(True, 0x8000, 4000), 1000),
        (OP_CTL_STATUS, "00108c0a0000a00f3f", NodeState(False, None, 4000), None),
        # present 2700 K, target 6500 K (Delta UV 0), 0x81 = 1 x 10 s
        (OP_CTL_TEMP_STATUS, "8c0a0000641900" + "0081", NodeState(kelvin=6500), 10_000),
        (OP_CTL_TEMP_STATUS, "8c0a0000641900" + "00ff", NodeState(kelvin=6500), None),
    ],
)
def test_apply_status_reads_the_long_forms_and_prefers_the_target(
    opcode, params, expected, remaining_ms
):
    state = NodeState()
    assert apply_status(state, msg(opcode, params)) == StatusUpdate(remaining_ms)
    assert state == expected


def test_a_status_counts_only_from_the_element_hosting_its_model():
    sim = SimMesh()
    bulb = node_for(sim.add_node("ctl"))  # OnOff, Lightness, CTL on 0x00B0; CTL Temp on 0x00B1

    def status(src, opcode, params="01"):
        return AccessMessage(src, CLIENT, opcode, bytes.fromhex(params), dev_key=False)

    assert status_is_for(bulb, status(0x00B0, OP_ONOFF_STATUS))
    assert not status_is_for(bulb, status(0x00B1, OP_ONOFF_STATUS))
    assert status_is_for(bulb, status(0x00B1, OP_CTL_TEMP_STATUS))
    assert not status_is_for(bulb, status(0x00B0, OP_CTL_TEMP_STATUS))
    assert not status_is_for(bulb, status(0x00B1, OP_LIGHTNESS_STATUS))
    assert status_is_for(bulb, status(0x00B1, 0x8007))  # not a state status: not checked
    # An imported node knows only its unicast: commands and their answers use it.
    bare = MeshNode(unicast=0x00B0, element_count=1, dev_key=bytes(16))
    assert status_is_for(bare, status(0x00B0, OP_ONOFF_STATUS))


def test_tid_counter_counts_up_per_destination_and_wraps():
    tids = TidCounter(start=254)
    assert [tids.next(0x00B0), tids.next(0x00B0), tids.next(0x00B0)] == [255, 0, 1]
    assert [tids.next(0x00B1), tids.next(0x00B0)] == [255, 2]


def test_tid_counter_never_repeats_a_tid_to_one_destination_within_six_seconds():
    now = [100.0]
    tids = TidCounter(start=0, clock=lambda: now[0])
    seen = [tids.next(0x00B0) for _ in range(256)]
    assert len(set(seen)) == 256
    with pytest.raises(MeshError):
        tids.next(0x00B0)  # 257 commands in under 6 s would reuse a TID
    assert tids.next(0x00C0) == 1  # other destinations are unaffected
    now[0] += 6.0
    assert tids.next(0x00B0) == seen[0]


def test_the_sim_does_not_reapply_a_repeated_tid_but_still_answers():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl", configured=True)
        link, state = await open_link(sim)
        await link.request(bulb.unicast, onoff_set(True, 7), OP_ONOFF_STATUS)
        bulb.on = False  # a wall switch, between the two copies
        reply = await link.request(bulb.unicast, onoff_set(True, 7), OP_ONOFF_STATUS)
        assert reply.params[0] == 0  # answered with the current state, not applied again
        assert (bulb.on, bulb.retransmissions) == (False, 1)
        await link.request(bulb.unicast, onoff_set(True, 8), OP_ONOFF_STATUS)
        assert bulb.on
        await link.close()

    run(scenario())


def test_the_sim_reads_the_tid_where_each_set_carries_it():
    """CTL Set has its TID after Delta UV; reading Delta UV instead made every CTL Set
    after the first look like a retransmission."""

    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl", configured=True)
        link, state = await open_link(sim)
        await link.request(bulb.unicast, ctl_set(0x8000, 3000, 1), OP_CTL_STATUS)
        await link.request(bulb.unicast, ctl_set(0x8000, 4000, 2), OP_CTL_STATUS)
        assert (bulb.kelvin, bulb.retransmissions) == (4000, 0)
        await link.close()

    run(scenario())


def test_tuya_brightness_while_off_sends_onoff_first():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl", tuya_quirks=True)
        link, state = await open_link(sim)
        node = node_for(bulb)
        commands = NodeCommands(link, node, quirks_for(node.cid, node.pid), TidCounter())
        await commands.turn_on(currently_on=False, lightness=0x8000)
        assert sets(bulb) == [(0x00B0, OP_ONOFF_SET), (0x00B0, OP_LIGHTNESS_SET)]
        assert (bulb.on, bulb.lightness) == (True, 0x8000)
        assert (state.on, state.lightness) == (True, 0x8000)

    run(scenario())


def test_tuya_brightness_and_temperature_while_off_sends_onoff_first():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl", tuya_quirks=True)
        link, state = await open_link(sim)
        node = node_for(bulb)
        commands = NodeCommands(link, node, quirks_for(node.cid, node.pid), TidCounter())
        await commands.turn_on(currently_on=False, lightness=0x8000, kelvin=3000)
        assert sets(bulb) == [(0x00B0, OP_ONOFF_SET), (0x00B0, OP_CTL_SET)]
        assert (bulb.on, bulb.lightness, bulb.kelvin) == (True, 0x8000, 3000)
        assert (state.on, state.lightness, state.kelvin) == (True, 0x8000, 3000)

    run(scenario())


def test_tuya_brightness_while_already_on_skips_onoff():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl", tuya_quirks=True)
        bulb.on = True
        link, state = await open_link(sim)
        node = node_for(bulb)
        commands = NodeCommands(link, node, quirks_for(node.cid, node.pid), TidCounter())
        await commands.turn_on(currently_on=True, lightness=0x4000)
        assert sets(bulb) == [(0x00B0, OP_LIGHTNESS_SET)]
        assert (state.on, state.lightness) == (True, 0x4000)

    run(scenario())


def test_tuya_turn_off_uses_generic_onoff():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl", tuya_quirks=True)
        bulb.on = True
        link, state = await open_link(sim)
        node = node_for(bulb)
        await NodeCommands(link, node, quirks_for(node.cid, node.pid), TidCounter()).turn_off()
        assert sets(bulb) == [(0x00B0, OP_ONOFF_SET)]
        assert bulb.on is False
        assert state.on is False

    run(scenario())


def test_spec_light_turns_off_with_lightness_zero_and_on_with_a_set():
    async def scenario():
        sim = SimMesh()
        lamp = sim.add_node("lightness")
        lamp.on = True
        link, state = await open_link(sim)
        commands = NodeCommands(link, node_for(lamp), Quirk.NONE, TidCounter())
        await commands.turn_off()
        assert lamp.on is False
        assert state.on is False
        await commands.turn_on(currently_on=False, lightness=0x4000)
        assert sets(lamp) == [(0x00B0, OP_LIGHTNESS_SET), (0x00B0, OP_LIGHTNESS_SET)]
        assert (lamp.on, lamp.lightness) == (True, 0x4000)

    run(scenario())


def test_temperature_only_while_off_turns_on_first_and_clamps():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        link, state = await open_link(sim)
        commands = NodeCommands(link, node_for(bulb), Quirk.NONE, TidCounter())
        await commands.turn_on(currently_on=False, kelvin=9000)
        assert sets(bulb) == [(0x00B0, OP_ONOFF_SET), (0x00B1, OP_CTL_TEMP_SET)]
        assert (bulb.on, bulb.kelvin) == (True, 6500)
        assert state.kelvin == 6500

    run(scenario())


def test_brightness_and_temperature_together_use_one_ctl_set():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        bulb.on = True
        link, state = await open_link(sim)
        commands = NodeCommands(link, node_for(bulb), Quirk.NONE, TidCounter())
        await commands.turn_on(currently_on=True, lightness=0x2000, kelvin=3000, transition_ms=500)
        assert sets(bulb) == [(0x00B0, OP_CTL_SET)]
        assert (bulb.lightness, bulb.kelvin) == (0x2000, 3000)
        assert (state.lightness, state.kelvin) == (0x2000, 3000)

    run(scenario())


def test_onoff_only_turns_a_dimmable_light_off_with_generic_onoff():
    async def scenario():
        sim = SimMesh()
        lamp = sim.add_node("lightness")
        lamp.on = True
        link, state = await open_link(sim)
        commands = NodeCommands(link, node_for(lamp), Quirk.NONE, TidCounter())
        await commands.turn_off(onoff_only=True)
        assert sets(lamp) == [(0x00B0, OP_ONOFF_SET)]
        assert lamp.on is False
        assert state.on is False

    run(scenario())


def test_plug_only_ever_gets_onoff():
    async def scenario():
        sim = SimMesh()
        plug = sim.add_node("onoff")
        link, state = await open_link(sim)
        commands = NodeCommands(link, node_for(plug), Quirk.NONE, TidCounter())
        await commands.turn_on(currently_on=False, lightness=0x2000, kelvin=3000)
        await commands.turn_off()
        assert sets(plug) == [(0x00B0, OP_ONOFF_SET), (0x00B0, OP_ONOFF_SET)]
        assert state.on is False

    run(scenario())


def test_refresh_reads_onoff_and_ctl():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        bulb.on, bulb.lightness, bulb.kelvin = True, 0x1234, 3100
        link, state = await open_link(sim)
        answered = await NodeCommands(link, node_for(bulb), Quirk.NONE, TidCounter()).refresh()
        assert answered == 2
        assert (state.on, state.lightness, state.kelvin) == (True, 0x1234, 3100)

    run(scenario())


def test_refresh_of_a_silent_node_raises_timeout():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        link, _ = await open_link(sim)
        sim.silent = True
        with pytest.raises(MeshTimeout):
            await NodeCommands(link, node_for(bulb), Quirk.NONE, TidCounter()).refresh()

    run(scenario(), timeout=10)


def test_identify_uses_acknowledged_health_attention_when_bound():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        link, _ = await open_link(sim)
        await NodeCommands(link, node_for(bulb), Quirk.NONE, TidCounter()).identify(
            currently_on=False
        )
        await asyncio.sleep(0.01)
        assert sets(bulb) == [(0x00B0, OP_HEALTH_ATTENTION_SET)]  # answered: no blink
        assert bulb.attention == 5

    run(scenario())


def test_identify_blinks_a_light_whose_health_is_not_bound_and_restores_it():
    """Real nodes drop AppKey messages to an unbound model: no answer means blink instead."""

    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        bulb.bindings.discard((0x00B0, 0x0002))
        bulb.on = True
        link, _ = await open_link(sim)
        await NodeCommands(link, node_for(bulb), Quirk.NONE, TidCounter()).identify(
            currently_on=True
        )
        await asyncio.sleep(0.01)
        attention = [s for s in sets(bulb) if s[1] == OP_HEALTH_ATTENTION_SET]
        assert attention and bulb.attention == 0
        assert sets(bulb)[len(attention) :] == [(0x00B0, OP_ONOFF_SET_UNACK)] * 6
        assert bulb.on is True

    run(scenario())


def test_identify_on_a_plug_whose_health_is_not_bound_fails_without_toggling():
    async def scenario():
        sim = SimMesh()
        plug = sim.add_node("onoff", health=True)
        plug.bindings.discard((plug.unicast, 0x0002))
        link, _ = await open_link(sim)
        with pytest.raises(MeshTimeout):
            await NodeCommands(link, node_for(plug), Quirk.NONE, TidCounter()).identify(
                currently_on=True
            )
        assert {opcode for _, opcode in sets(plug)} == {OP_HEALTH_ATTENTION_SET}

    run(scenario())


def test_identify_blinks_a_light_without_health_and_restores_it():
    async def scenario():
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        bulb.on = True
        link, _ = await open_link(sim)
        node = node_for(bulb)
        node.models.pop("health")
        await NodeCommands(link, node, Quirk.NONE, TidCounter()).identify(currently_on=True)
        await asyncio.sleep(0.01)
        assert sets(bulb) == [(0x00B0, OP_ONOFF_SET_UNACK)] * 6
        assert bulb.on is True

    run(scenario())


def test_identify_cancelled_mid_blink_restores_the_light(monkeypatch):
    async def scenario():
        monkeypatch.setattr(control, "BLINK_INTERVAL", 5.0)
        sim = SimMesh()
        bulb = sim.add_node("ctl")
        bulb.on = True
        link, _ = await open_link(sim)
        node = node_for(bulb)
        node.models.pop("health")
        commands = NodeCommands(link, node, Quirk.NONE, TidCounter())
        task = asyncio.ensure_future(commands.identify(currently_on=True))
        async with asyncio.timeout(1.0):
            while bulb.on:  # the first blink turned it off
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with asyncio.timeout(1.0):
            while not bulb.on:
                await asyncio.sleep(0.01)
        assert sets(bulb) == [(0x00B0, OP_ONOFF_SET_UNACK)] * 2
        await link.close()

    run(scenario())


def test_identify_refuses_a_plug_without_health():
    async def scenario():
        sim = SimMesh()
        plug = sim.add_node("onoff")
        link, _ = await open_link(sim)
        with pytest.raises(ValueError):
            await NodeCommands(link, node_for(plug), Quirk.NONE, TidCounter()).identify(
                currently_on=True
            )
        assert sets(plug) == []

    run(scenario())


def test_reset_node_waits_for_the_node_reset_status():
    async def scenario():
        sim = SimMesh()
        plug = sim.add_node("onoff")
        link, _ = await open_link(sim)
        await NodeCommands(link, node_for(plug), Quirk.NONE, TidCounter()).reset_node()
        assert plug.reset
        assert [opcode for _, opcode, _ in plug.received] == [OP_NODE_RESET]

    run(scenario())


def test_reset_node_without_a_status_times_out():
    async def scenario():
        sim = SimMesh()
        plug = sim.add_node("onoff")
        link, _ = await open_link(sim)
        sim.silent = True
        with pytest.raises(MeshTimeout):
            await NodeCommands(link, node_for(plug), Quirk.NONE, TidCounter()).reset_node()

    run(scenario(), timeout=10)


def test_aidot_sl5c_turns_on_before_hsl_and_blinks_for_identify():
    async def scenario():
        sim = SimMesh()
        lamp = sim.add_node("hsl", tuya_quirks=True)
        link, state = await open_link(sim)
        node = node_for(lamp)
        quirks = quirks_for(*AIDOT_SOLAR_SPOTLIGHTS_SL5C)
        commands = NodeCommands(link, node, quirks, TidCounter())
        await commands.turn_on(
            currently_on=False, hsl_lightness=0x8000, hue=21845, saturation=0xFFFF
        )
        assert sets(lamp) == [(0x00B0, OP_ONOFF_SET), (0x00B0, OP_HSL_SET)]
        assert (lamp.on, lamp.lightness, lamp.hue, lamp.saturation) == (True, 0x8000, 21845, 0xFFFF)
        assert (state.on, state.hsl_lightness, state.hue) == (True, 0x8000, 21845)

        # Brightness-only uses Light Lightness Set independently of HSL color
        lamp.received.clear()
        await commands.turn_on(currently_on=True, lightness=0x4000)
        assert sets(lamp) == [(0x00B0, OP_LIGHTNESS_SET)]
        assert lamp.lightness == 0x4000
        assert (lamp.hue, lamp.saturation) == (21845, 0xFFFF)

        lamp.received.clear()
        await commands.turn_off()
        assert sets(lamp) == [(0x00B0, OP_ONOFF_SET)]
        assert lamp.on is False

        lamp.received.clear()
        await commands.identify(currently_on=False)
        await asyncio.sleep(0.01)
        assert sets(lamp) == [(0x00B0, OP_ONOFF_SET_UNACK)] * 6
        assert lamp.attention == 0
        assert lamp.on is False

    run(scenario())


def test_hsl_only_node_lightness_falls_back_to_hsl_set():
    async def scenario():
        sim = SimMesh()
        lamp = sim.add_node("hsl")
        lamp.on = True
        link, _ = await open_link(sim)
        node = node_for(lamp)
        node.models.pop("lightness")
        await NodeCommands(link, node, Quirk.NONE, TidCounter()).turn_on(
            currently_on=True, lightness=0x4000
        )
        assert sets(lamp) == [(0x00B0, OP_HSL_SET)]
        assert lamp.lightness == 0x4000

    run(scenario())


def test_apply_status_onoff_authoritative_prevents_false_on():
    state = NodeState(on=False)
    apply_status(state, msg(OP_LIGHTNESS_STATUS, "0080"), onoff_authoritative=True)
    assert (state.on, state.lightness) == (False, 0x8000)
    apply_status(state, msg(OP_HSL_STATUS, "ff7f3412ffff"), onoff_authoritative=True)
    assert (state.on, state.lightness, state.hue, state.saturation) == (
        False,
        0x7FFF,
        0x1234,
        0xFFFF,
    )
    apply_status(state, msg(OP_LIGHTNESS_STATUS, "0080"), onoff_authoritative=False)
    assert state.on is True


def test_aidot_battery_codec_and_apply_status():
    from mesh.models import (
        OP_AIDOT_VENDOR_STATUS,
        aidot_battery_get,
        parse_aidot_battery_status,
    )

    assert aidot_battery_get(0x2A) == bytes.fromhex("f111022a0010")

    # 85% battery, charging=True (bit 0), external_power=False (bit 1)
    parsed = parse_aidot_battery_status(bytes.fromhex("2a00100001025501"))
    assert parsed is not None
    assert (parsed.level, parsed.charging, parsed.external_power) == (85, True, False)

    # 1-byte battery payload without flags
    parsed1 = parse_aidot_battery_status(bytes.fromhex("2a001000010140"))
    assert parsed1 is not None
    assert (parsed1.level, parsed1.charging, parsed1.external_power) == (64, None, None)

    # Unrelated property ID or non-zero status is ignored
    assert parse_aidot_battery_status(bytes.fromhex("2a010100010140")) is None
    assert parse_aidot_battery_status(bytes.fromhex("2a001001010140")) is None

    state = NodeState()
    update = apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "2a00100001025503"))
    assert update is not None
    assert (state.battery, state.charging, state.external_power) == (85, True, True)


def test_aidot_solar_codecs_and_apply_status():
    from mesh.models import (
        OP_AIDOT_VENDOR_STATUS,
        aidot_detection_mode_get,
        aidot_detection_mode_set,
        aidot_energy_save_get,
        aidot_energy_save_set,
        aidot_illumination_get,
        parse_aidot_detection_mode_status,
        parse_aidot_energy_save_status,
        parse_aidot_illumination_status,
    )

    assert aidot_illumination_get(0x11) == bytes.fromhex("f11102110603")
    assert aidot_detection_mode_get(0x12) == bytes.fromhex("f1110212030300")
    assert aidot_detection_mode_set(0x13, 1) == bytes.fromhex("f0110213030381")
    assert aidot_detection_mode_set(0x14, 0) == bytes.fromhex("f0110214030380")
    assert aidot_energy_save_get(0x15) == bytes.fromhex("f11102150302")
    assert aidot_energy_save_set(0x16, True, 80) == bytes.fromhex("f011021603020150")
    assert aidot_energy_save_set(0x17, False, 60) == bytes.fromhex("f01102170302003c")

    assert parse_aidot_illumination_status(bytes.fromhex("11060300")) is True
    assert parse_aidot_illumination_status(bytes.fromhex("11060301")) is False
    assert parse_aidot_illumination_status(bytes.fromhex("11001001")) is None

    assert parse_aidot_detection_mode_status(bytes.fromhex("12030304")) == 4
    assert parse_aidot_detection_mode_status(bytes.fromhex("12030381")) == 1
    assert parse_aidot_detection_mode_status(bytes.fromhex("120b0100010102")) == 2
    assert parse_aidot_detection_mode_status(bytes.fromhex("1203030102")) is None

    es = parse_aidot_energy_save_status(bytes.fromhex("150302000150"))
    assert es is not None
    assert (es.enabled, es.factor) == (True, 80)
    assert parse_aidot_energy_save_status(bytes.fromhex("15030200")) is None
    assert parse_aidot_energy_save_status(bytes.fromhex("150302010150")) is None

    state = NodeState()
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "11060300")) is not None
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "12030304")) is not None
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "15030200014b")) is not None
    assert (
        state.solar_light,
        state.detection_mode,
        state.energy_save,
        state.energy_save_factor,
    ) == (
        True,
        4,
        True,
        75,
    )


def test_aidot_solar_refresh_and_commands():
    async def scenario():
        sim = SimMesh()
        lamp = sim.add_node("hsl", tuya_quirks=True, aidot_solar=True)
        lamp.battery = 72
        lamp.charging = True
        lamp.external_power = False
        lamp.solar_light = True
        lamp.detection_mode = 1
        lamp.energy_save = False
        lamp.energy_save_factor = 80
        link, state = await open_link(sim)
        node = node_for(lamp)
        quirks = quirks_for(*AIDOT_SOLAR_SPOTLIGHTS_SL5C)
        commands = NodeCommands(link, node, quirks, TidCounter())

        await commands.refresh()
        assert (state.battery, state.charging, state.external_power) == (72, True, False)
        assert (state.solar_light, state.detection_mode, state.energy_save) == (True, 1, False)
        assert state.energy_save_factor == 80

        await commands.set_detection_mode(4)
        assert lamp.detection_mode == 4
        assert state.detection_mode == 4

        await commands.set_energy_save(True, 80)
        assert lamp.energy_save is True
        assert state.energy_save is True
        assert state.energy_save_factor == 80

    run(scenario())


def test_aidot_version_color_mode_and_effects_codecs():
    from mesh.models import (
        AIDOT_EFFECTS_BY_NAME,
        OP_AIDOT_VENDOR_STATUS,
        aidot_color_mode_get,
        aidot_custom_effect_get,
        aidot_custom_effect_set,
        aidot_version_get,
        parse_aidot_color_mode_status,
        parse_aidot_custom_effect_status,
        parse_aidot_version_status,
    )

    assert aidot_version_get(0x21) == bytes.fromhex("f11102210000")
    assert aidot_color_mode_get(0x22) == bytes.fromhex("f11102220001")
    assert aidot_custom_effect_get(0x23) == bytes.fromhex("f11102230a02")

    warm = AIDOT_EFFECTS_BY_NAME["Warm Breath"]
    # slot 11 (0x0b), mode 0 | count 1 -> 0x01, speed 1, step: CCT 27 -> 0x9b, dim 80 -> 0x50
    assert aidot_custom_effect_set(0x24, warm, dimming=80) == bytes.fromhex(
        "f01102240a020b01019b50"
    )

    ver = parse_aidot_version_status(bytes.fromhex("2100000001040201050a"))
    assert ver is not None
    assert (ver.version, ver.protocol_version) == ("2.1.5", 10)
    assert parse_aidot_color_mode_status(bytes.fromhex("22000100010101")) == 1
    assert parse_aidot_color_mode_status(bytes.fromhex("22000100010102")) == 2
    assert parse_aidot_custom_effect_status(bytes.fromhex("230a02000b")) == 11

    state = NodeState()
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "2100000001040201050a")) is not None
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "22000100010101")) is not None
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "230a02000b")) is not None
    assert (state.firmware_version, state.protocol_version) == ("2.1.5", 10)
    assert (state.aidot_color_mode, state.effect_slot) == (1, 11)


def test_aidot_device_status_notify_0x0302():
    from mesh.models import OP_AIDOT_VENDOR_STATUS, parse_aidot_device_status_notify

    # White/CCT ON 100% 3000K: tid=15, prop=0302, mode=01, flags=e4 (on|100), kelvin=0bb8 (3000)
    white_on = parse_aidot_device_status_notify(bytes.fromhex("15020301e4b80b"))
    assert white_on is not None
    assert (white_on.mode, white_on.on, white_on.brightness_pct, white_on.kelvin) == (
        1,
        True,
        100,
        3000,
    )

    # White/CCT OFF 100% 3000K
    white_off = parse_aidot_device_status_notify(bytes.fromhex("1602030164b80b"))
    assert white_off is not None
    assert (white_off.mode, white_off.on, white_off.brightness_pct, white_off.kelvin) == (
        1,
        False,
        100,
        3000,
    )

    # Color/RGB ON 100% cyan (0, 199, 255)
    color_on = parse_aidot_device_status_notify(bytes.fromhex("29020302e400c7ff"))
    assert color_on is not None
    assert (color_on.mode, color_on.on, color_on.brightness_pct, color_on.rgb) == (
        2,
        True,
        100,
        (0, 199, 255),
    )

    state = NodeState()
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "15020301e4b80b")) is not None
    assert (state.on, state.aidot_color_mode, state.kelvin, state.lightness) == (
        True,
        1,
        3000,
        65535,
    )
    assert apply_status(state, msg(OP_AIDOT_VENDOR_STATUS, "2b0203026400c7ff")) is not None
    assert (state.on, state.aidot_color_mode) == (False, 2)
    assert state.hue is not None and state.saturation == 65535 and state.hsl_lightness == 32768
