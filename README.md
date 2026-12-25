<picture>
  <img
    src="https://raw.githubusercontent.com/vsg24/ha-aoi-sig-mesh/add-rgb/custom_components/aoi_sig_mesh/brand/outlined_logo@2x.png"
    alt="AoI Bluetooth SIG Mesh"
    height="96"
  />
</picture>

# AoI Bluetooth SIG Mesh (`vsg24` Fork)

[![Release](https://img.shields.io/github/v/release/vsg24/ha-aoi-sig-mesh)](https://github.com/vsg24/ha-aoi-sig-mesh/releases)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![Tests](https://github.com/vsg24/ha-aoi-sig-mesh/actions/workflows/tests.yml/badge.svg)](https://github.com/vsg24/ha-aoi-sig-mesh/actions/workflows/tests.yml)
[![Validate](https://github.com/vsg24/ha-aoi-sig-mesh/actions/workflows/validate.yml/badge.svg)](https://github.com/vsg24/ha-aoi-sig-mesh/actions/workflows/validate.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Control Bluetooth SIG Mesh lights and plugs from Home Assistant completely locally — no vendor hub, no cloud, and no account.

Maintained by [@vsg24](https://github.com/vsg24), extending the upstream AoI Bluetooth SIG Mesh project with full **Linkind / AiDot SL5C Smart Solar Spotlight** support, graceful **ESPHome Bluetooth proxy roaming & failover**, **battery-friendly polling**, and an automatic **light tile battery badge**.

<img alt="Turning a Bluetooth SIG Mesh bulb on, dimming it and changing its colour temperature from Home Assistant" src="https://raw.githubusercontent.com/vsg24/ha-aoi-sig-mesh/d9babd701c2f0e3245ea758d7d6da7194c0fe802/docs/demo.gif" width="600">

## Features

- **On/off plugs** (Generic OnOff) become switches.
- **Dimmable lights** (Light Lightness) become lights with brightness and transitions.
- **Tunable-white lights** (Light CTL) support colour temperature within the range the light reports.
- **RGB lights** (Light HSL) support hue and saturation control.
- **One Bluetooth connection serves the whole network.** Commands to any device go through whichever mesh node is in range (a "proxy").
- **Graceful Bluetooth proxy auto-roaming & failover:**
  - Automatically upgrades when idle to a stronger Bluetooth proxy or local adapter (e.g., an ESPHome Bluetooth proxy) when the new path is at least 12 dB stronger (and current RSSI is below -52 dBm) for 30 seconds, with a 10-minute anti-flapping cooldown.
  - Detects unresponsive / half-open proxy links after 2 consecutive unanswered timeouts and fails over to a healthy adapter (such as local `hci0`) within the 60-second availability grace window.
  - Reports the active Bluetooth adapter on **Connected via** (`adapter` attribute) and scopes **Signal strength** to the active scanner.
- **Linkind / AiDot (`CID 0x0504`, `PID 0x6212`) SL5C Smart Solar Spotlight support:**
  - Seamless PB-GATT (`0x1827`) to Proxy (`0x1828`) handoff and auto-bound model probing on provisioning.
  - Independent colour chromaticity and brightness control (full-brightness HSV-to-HSL colour with separate `Light Lightness` dimming so dimming never shifts colour).
  - **9 built-in dynamic light effects** (`0x020A`): `Rainbow`, `Sunset`, `Ocean`, `Forest`, `Warm Breath`, `Color Breath`, `Christmas`, `Halloween`, `Party`, plus `off`.
  - **True White (CCT) vs. Color (RGB) mode sync** (`0x0100`) on connect and refresh.
  - **Instant push updates** (`0x0302`) for autonomous or physical-button on/off, brightness, CCT, and RGB changes.
  - **Real firmware version** (`0x0000`) shown in Home Assistant Device Info.
  - **Battery & solar entities:** `Battery` sensor (`0x1000`, with `charging` and `external_power` attributes, plus `battery_level` on the light entity), `Charging` and `Solar light` (`0x0306`) binary sensors, `Detection mode` select (`0x0303`: `Luminance (Dusk to Dawn)` and `Light (Scheduled)`), and `Energy saving mode` switch + `Energy saving level` (`10–100%`) slider (`0x0203`).
- **Solar / battery-friendly power management:**
  - 10-minute background polling with 30-minute vendor telemetry throttling and 30-minute single-packet probing for offline/depleted lights.
  - When **Disconnect when idle** (`idle_timeout > 0`) is set, the integration sleeps between commands and briefly wakes every 10 minutes to sync autonomous Dusk-to-Dawn changes and battery telemetry, with a 30-second on-demand connect timeout for weak links.
- **Automatic light tile battery badge:**
  - Built-in frontend module (`tile-battery.js`) automatically renders a compact, colour-coded battery icon and percentage inside Home Assistant `hui-tile-card` tiles (including the built-in Lights and Overview dashboards) for any lamp whose device reports a battery sensor or `battery_level` attribute.

**Not in this version:** mesh groups and scenes (use Home Assistant groups instead), Bluetooth remotes, devices that require an OOB code to pair, more than one key per network, and Telink's proprietary mesh.

## Install

You need Home Assistant 2026.5 or newer with Bluetooth set up: a local adapter, an ESPHome Bluetooth proxy with active connections enabled, or both.

[![Open your Home Assistant and show this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=vsg24&repository=ha-aoi-sig-mesh&category=integration)

1. Select the button above to open this repository in HACS. Or, in HACS, open the menu, choose **Custom repositories**, and add `https://github.com/vsg24/ha-aoi-sig-mesh` as an **Integration**.
2. Download **AoI Bluetooth SIG Mesh** and restart Home Assistant.

## Create a network

[![Open your Home Assistant and add this integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=aoi_sig_mesh)

Select the button above, or go to Settings > Devices & services > **Add integration** > AoI Bluetooth SIG Mesh. Choose **Create a new network** and give the network a name.

Home Assistant creates new random keys and keeps them in its own storage. Nothing is sent anywhere.

## Add a device

**From discovery:** factory-reset the light or plug (see its manual; it usually blinks fast once reset). Within a minute, Settings > Devices & services shows **Discovered**. Choose it, then pick the network to add it to (or name a new one) and the device type. **Automatic** works out the type from what the device reports.

**From the network:** on the network's entry, choose **Add device** and pick the device from the list.

Pairing usually takes 10–30 seconds, and up to a minute or two through a slow proxy. The first connection afterwards sets the device up, so its entity can take up to a minute to start working. A tap in that time may flip back once.

If pairing fails:
- **It stopped answering through an ESPHome Bluetooth proxy:** pairing through a proxy is fragile. Move the device near the Home Assistant machine's own Bluetooth adapter and try again.
- **It took the network's keys but did not confirm:** factory-reset it and add it again. It gets a new address, which is expected: the old one stays reserved in case the device still holds it.
- **It needs a code (OOB authentication):** this version supports only devices that pair without a code.

Devices already in one of your networks never show in the list. A device added to a mesh by another app (such as nRF Mesh or AiDot) can still appear there, because Home Assistant remembers its earlier factory-reset adverts. Adding it fails cleanly. Factory-reset it first, or import the nRF Mesh network instead.

## Import from nRF Mesh

If your devices are already in a network made with the nRF Mesh app, bring that network in without resetting anything.

In nRF Mesh, open Settings > **Export**, export everything (including the device keys) as JSON, and paste the file's contents into **Import from nRF Mesh**.

The export holds your network keys, so delete it once the import is done. Home Assistant gets its own address in the network, so it never clashes with the phone. If the network is in the middle of an IV Update when you export it, the export loses that state. Home Assistant picks it up again from the network's beacon the first time it connects.

## Move from Tuya BLE Mesh

If a SIG Mesh device runs on the `tuya_ble_mesh` custom integration today, **Import from Tuya BLE Mesh** copies its keys and device across. Nothing is reset or re-paired.

Leave **Disable the old entry** on. The old entry is disabled, because the two integrations would fight over the device's Bluetooth connection. The new network connects only once the old entry has let go. If both stay enabled, the connection keeps passing between them, and a tap can hang for 15 seconds and then flip back.

`tuya_ble_mesh` has one entry per device, so import them one at a time. The first import creates the network; each later device from the same mesh joins it.

- **The device that creates the network** keeps its entity ids. Each old entity is renamed to `<entity_id>_tuya_ble_mesh` and the new one takes over its id, so dashboards, automations and voice assistants keep working.
- **A device that joins an existing network** gets new entity ids. Update the dashboards and automations that use it.

**To go back:**
- For the device that created the network: delete the new network entry (only while it holds no other devices), then enable the old entry again. The entity ids return to the old integration.
- For a device that joined: delete it from the network without resetting it (not **Reset and remove**, which wipes its keys), then enable its old entry again. Its old entity ids were never taken, so they work again as they were.

## Manage a device

On the device, choose **Manage device**:
- **Change device type:** for example, show a plug that drives a lamp as a light.
- **Run setup again:** repeat the setup for a device that was reset by hand or misbehaves. It keeps its type.
- **Reset and remove:** sends the device a factory reset, then removes it. If the device doesn't confirm (it is unplugged or out of range), nothing is deleted unless you tick **Delete it here even if it does not confirm**. Then factory-reset the device by hand before you use it again.

Deleting a device any other way removes it from Home Assistant but leaves it holding the network keys.

## Entities

- **Each device:** its light or switch, an **Identify** button, and a **Last seen** sensor (disabled by default).
  - Identify asks the device to show itself.
  - A light that ignores the request blinks three times and returns to how it was.
- **Linkind / AiDot SL5C solar spotlights also add:**
  - **Battery** sensor (percentage, plus `charging` and `external_power` attributes)
  - **Charging** and **Solar light** binary sensors
  - **Detection mode** select (`Luminance (Dusk to Dawn)` / `Light (Scheduled)`)
  - **Energy saving mode** switch and **Energy saving level** (`10–100%`) number slider
  - **Light effects** (`Rainbow`, `Sunset`, `Ocean`, `Forest`, `Warm Breath`, `Color Breath`, `Christmas`, `Halloween`, `Party`, `off`) and `battery_level` attribute on the light entity
- **Each network:** **Signal strength**, **Connected via** (which proxy node and Bluetooth `adapter` the network is using), and a **Reconnect** button.

## Options

- **Disconnect when idle:** minutes without commands before the Bluetooth connection is closed.
  - `0` (the default) keeps the link open continuously so changes made at the device show up immediately.
  - A positive value (such as `2` minutes for battery/solar lights) lets the active proxy node sleep between commands and briefly wakes every 10 minutes to sync autonomous state and battery telemetry.
- **Ask devices to report changes:** when a device is set up, its status reports are pointed at Home Assistant. This is on by default.

## Troubleshooting

- **Repairs.** These appear under Settings > Repairs:
  - **"No mesh proxy in range":** no device of the network has been heard for a while. Check power, battery charge and distance, or add a Bluetooth proxy nearer the devices.
  - **"Keys rejected":** the network no longer accepts our keys, probably because it was reset or set up again with another app. Remove the network and import it again.
  - **"IV index jumped":** another controller moved the network forward by more than one step. The repair shows the new value and asks before adopting it.
  - **"Device data damaged":** a device's stored data can't be read, so it was skipped. Delete it from the network and import it again. If it was not imported, factory-reset it and add it again.
- **SL5C turns off after 30 seconds when switched on manually:** check that **Detection mode** is set to **Luminance (Dusk to Dawn)** rather than **Light (Scheduled)**, which only allows a brief temporary override outside an internal schedule.
- **SL5C appears dimmer than 100% after running for hours:** the spotlight's internal discharge curve throttles physical LED output as the battery drops (while still reporting 100% logical lightness over SIG Mesh), and shuts down its Bluetooth radio around 9% battery until recharged by sunlight or USB-C.
- **ESPHome Bluetooth proxies** work seamlessly for everyday control with automatic roaming and fallback to local adapters. Pairing new devices is most reliable near a local adapter.
- **Diagnostics** (on the network's entry) never contain keys or device MACs.

## What is tested on hardware

The mesh code is checked against the sample data in the Bluetooth Mesh specification. The Home Assistant side is tested end to end against a simulated mesh (`1,086` automated tests). On real devices:

| What | Status |
|---|---|
| Linkind SL5C Smart Solar Spotlights (`CID 0x0504`, `PID 0x6212`, fw `3.6.8`) | works: factory-reset provisioning, on/off, independent RGB & brightness, CCT, 9 native effects, colour mode sync, instant `0x0302` push updates, battery, charging, solar light, detection mode, energy saving mode & level, firmware version |
| ESPHome Bluetooth Proxy (`esp32-c5`) + local `hci0` roaming & failover | works: automatic idle upgrade to proxy, automatic fallback on disconnect/unplug, idle sleep with 10-minute wake-to-sync |
| Tuya tunable-white bulb, moved from Tuya BLE Mesh | works: on/off, brightness, colour temperature |
| Tuya RGB Bluetooth mesh lights (sold as Otdair) | works: on/off, brightness, hue and saturation |
| On/off plugs | untested on hardware: reports welcome |
| nRF Mesh import | untested on hardware: reports welcome |

Reports go in the issue tracker at `https://github.com/vsg24/ha-aoi-sig-mesh/issues`.

## Credits

- Forked and extended by **[@vsg24](https://github.com/vsg24)** from the AoI Bluetooth SIG Mesh project by **Pratik Thorat (Arena of Innovation)** and RGB contributions by **gitagogaming**.
- The mesh protocol code started from [tuya-ble-mesh](https://github.com/11z4t/tuya-ble-mesh) by 11z4t (MIT). Thank you.

Bug reports, device reports and code are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately, as [SECURITY.md](SECURITY.md) explains.

## Disclaimer

This is an independent project. It is not affiliated with, endorsed by or supported by the Bluetooth SIG, Tuya, Linkind, AiDot, Nordic Semiconductor, Home Assistant or the Open Home Foundation. Bluetooth® is a registered trademark of Bluetooth SIG, Inc. Other names are trademarks of their owners and are used only to say what this works with.

It switches mains-powered and battery-powered devices. It is provided as is, without warranty (see [LICENSE](LICENSE)): use it at your own risk, and do not rely on it where a device failing to switch could cause harm.

## Licence

MIT. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
