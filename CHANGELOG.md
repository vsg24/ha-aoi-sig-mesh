# Changelog

## 0.1.0

First release.

- Lights (on/off, brightness, colour temperature, transitions) and plugs over Bluetooth SIG Mesh, through one proxy connection per network.
- Create a network, import from nRF Mesh, or move from Tuya BLE Mesh without re-pairing.
- Add factory-reset devices from Bluetooth discovery or Add device. Manage device: change type, run setup again, reset and remove.
- Signal strength, connected-via and last-seen sensors; identify and reconnect buttons; repairs; diagnostics without keys.
- Tested on Home Assistant 2026.5 and 2026.10, with no deprecated calls.


## 0.2.9

- Make the background poll interval configurable in **Network options** (`poll_interval`, 0–1440 minutes, default 10; `0` disables periodic polling).
- Release the Bluetooth proxy link immediately once a background idle-sync poll completes (unless a command touched the link in the meantime) instead of holding the link open for the full `idle_timeout`.
- Honor Home Assistant's **System options → Enable polling for changes** (`pref_disable_polling`) and reload automatically when toggled.
- Implement `async_update` on entities so calling `homeassistant.update_entity` refreshes state and vendor telemetry on demand (including waking an idle-disconnected network and returning it to sleep).

## 0.2.8

- Increase `COMMAND_CONNECT_TIMEOUT` from 15s to 30s so on-demand wakeups from idle succeed reliably even over weaker local Bluetooth links (`~-81 dBm`).
- Shorten `POLL_INTERVAL` (and idle wake-to-sync interval) from 15 minutes to 10 minutes for faster state synchronization while keeping 30-minute vendor telemetry throttling and offline-node backoff.

## 0.2.7

- Briefly wake idle-disconnected networks (`idle_timeout > 0`) on the 15-minute `POLL_INTERVAL` to sync autonomous on/off changes (such as Dusk-to-Dawn lighting) and battery/solar telemetry before returning to idle sleep, while still respecting offline-node backoff and vendor-poll throttling.

## 0.2.6

- Add an automatic frontend tile battery badge (`tile-battery.js`) so any light tile card (`hui-tile-card`, including Home Assistant's built-in Lights and Overview dashboards) displays a compact battery icon and percentage whenever that lamp's device reports a battery sensor (or `battery_level` attribute).
- Expose `battery_level` as a state attribute on battery-powered AiDot light entities.

## 0.2.5

- Drastically reduce battery drain on solar/battery BLE Mesh lights: increase background `POLL_INTERVAL` from 1 minute to 15 minutes (since `0x0302` pushes live state changes immediately) and throttle slow-changing vendor telemetry (`battery`, `solar_light`, `detection_mode`, `energy_save`, `color_mode`) to every 30 minutes.
- Back off offline (`unavailable`) nodes to a single lightweight `OnOff Get` probe every 30 minutes instead of flooding sleeping/depleted lights with 9 retried requests every poll, and exclude already-`unavailable` nodes from dead-link failover counting.
- Stop background periodic polls from resetting `idle_timeout` so configuring "Disconnect when idle" cleanly lets the active proxy spotlight sleep.

## 0.2.4

- Fix failover past a half-open dead ESPHome proxy: restore `CONNECT_ATTEMPTS = 3` and `CONNECT_TIMEOUT = 65s` so `habluetooth`'s failure penalty (`2 * 0.51 > 1.0`) routes Attempt 3 to local `hci0` instead of stalling across every node until ESPHome's TCP socket expires.
- Extend `LINK_DOWN_GRACE` to `60s` so entities stay available across the ~43s half-open proxy failover window, and read the actual connected scanner on attach so `Connected via`'s `adapter` attribute immediately reflects the fallback adapter.

## 0.2.3

- Detect unresponsive/half-open Bluetooth proxy links quickly (2 consecutive unanswered mesh timeouts with zero replies) and immediately fail over without waiting for ESPHome's TCP keepalive timeout or marking all nodes unavailable.
- Temporarily avoid the unresponsive Bluetooth scanner for 60s on failover (preferring healthy scanners such as local `hci0` via `async_scanner_devices_by_address`), and tighten per-candidate connect timeout (`20s`) and attempts (`2`) so fallback stays well within the 30s availability grace window.

## 0.2.2

- Add graceful Bluetooth proxy auto-roaming and fast fallback: track the active Bluetooth adapter/scanner (`adapter` attribute on **Connected via**), keep `Signal strength` scoped to the active scanner, gracefully hand off when idle if a clearly stronger proxy/adapter (`>= +12 dB`, current `< -52 dBm`) is sustained for 30s (with 10-minute anti-flapping cooldown), and wake immediately on alternate-scanner adverts after a drop.
- Parse unsolicited AiDot device status push notifications (`0x0302`) so autonomous or physical-button on/off, brightness, color temperature, and RGB changes update Home Assistant immediately instead of waiting for the 1-minute poll.
- Relabel SL5C detection mode `solar_light` from "Light (Manual)" to "Light (Scheduled)" to reflect its internal schedule behavior.

## 0.2.1

- Fix AiDot active color mode (`0x0100`) value mapping to match Linkind SL5C firmware (`1` = White/CCT, `2` = Color/RGB).
- Avoid Home Assistant 2026.12 `DeviceInfo.get()` deprecation warnings when updating firmware version in the device registry.

## 0.2.0

- Add native dynamic Light Effects (`Rainbow`, `Sunset`, `Ocean`, `Forest`, `Warm Breath`, `Color Breath`, `Christmas`, `Halloween`, `Party`, plus `off`) to Linkind / AiDot (`CID 0x0504`) lights via AiDot vendor property `0x020A`.
- Query real firmware and protocol version (`0x0000`) on connect and display the actual firmware version in Home Assistant Device Info (`sw_version`).
- Sync active color mode (`0x0100`) on startup/refresh so Home Assistant knows whether a spotlight is in White (CCT) or Color (RGB) mode.
- Add an **Energy saving level** (`number`) slider entity (`10–100%`) for tuning the SL5C energy-saving dimming factor (`0x0203`).

## 0.1.9

- Invert the Linkind / AiDot SL5C `Solar light` binary sensor (`0x0306`): firmware reports bit 0 = `1` when dark (dusk triggered) and `0` when ambient light is detected, so `Solar light` now accurately shows "Light detected" in daylight and "No light" in darkness.
- Reduce the periodic status poll interval from 5 minutes to 1 minute so autonomous Dusk-to-Dawn and physical-button changes show up promptly in Home Assistant on devices that ignore SIG Mesh publication setup.

## 0.1.8

- Fix brightness and color accuracy for Linkind / AiDot (`CID 0x0504`) lights (`Quirk.SEPARATE_HSL_BRIGHTNESS`): convert Home Assistant HSV `(H, S)` into full-brightness SIG Mesh HSL (`L = 0x8000..0xFFFF`, `S = 0xFFFF`) for `Light HSL Set`, and send brightness changes independently via `Light Lightness Set` (`0..65535`) without altering color chromaticity or switching color modes.

## 0.1.7

- Narrow the SL5C Detection mode select options to the two modes supported by the SL5C solar spotlight firmware (`solar_luminance` / "Luminance (Dusk to Dawn)" and `solar_light` / "Light (Manual)"), while still preserving any other mode if reported by a device.
- Ignore the `0x0303` Set status acknowledgement byte (`0x00`) during detection mode changes so Home Assistant waits for the follow-up Get without briefly flashing "Off".

## 0.1.6

- Add Charging and Solar light binary sensors, a Detection mode select entity, and an Energy saving mode switch for Linkind / AiDot SL5C solar spotlights (`CID 0x0504`, `PID 0x6212`) via the AiDot vendor protocol (`0xF01102` / `0xF11102` / `0xF21102`, properties `0x0306`, `0x0303`, and `0x0203`).

## 0.1.5

- Add a Battery sensor (percentage, plus charging and external power attributes) for Linkind / AiDot SL5C solar spotlights (`CID 0x0504`, `PID 0x6212`), polled via the AiDot vendor battery property (`0xF11102` / `0xF21102`, property `0x1000`).

## 0.1.4

- Hand off dual-service (`0x1827` + `0x1828`) BLE Mesh devices directly to `0x1828` on the same connection right after PB-GATT `PROV_COMPLETE`, sending Proxy Filter and `Config AppKey Add` before disconnecting so Linkind / AiDot SL5C lights commit provisioning instead of timing out and resetting.
- Fall back to `Config AppKey Add` and AppKey-secured SIG model probing (`OnOff`, `Lightness`, `CTL`, `CTL Temp`, `HSL`) when firmware ignores `Config Composition Data Get` and auto-binds models on `AppKey Add` (as used by Linkind / AiDot PHYPLUS `NEW_PROTOCOL` devices), and carry a `CID 0x0504` hint from `0x2304`/`0x0504` unprovisioned manufacturer data so AiDot quirks apply immediately.

## 0.1.3

- Fall back to connecting directly to known node MACs when no `0x1828` proxy advertisement has been seen yet in passive scans, skip the BLE GATT service cache on those connects so newly provisioned nodes immediately discover `0x1828`, and log available GATT services if `0x1828` is absent.
- Fix Home Assistant 2026.12 `DeviceInfo` dataclass deprecation warnings.

## 0.1.2

- Fix Linkind / AiDot SL5C (`CID 0x0504`) quirks: enable `ON_BEFORE_SET`, `IGNORE_VENDOR_OPCODES`, and `BLINK_FOR_IDENTIFY` across all PHYPLUS/AiDot PIDs so turning on with brightness/color works from off and Identify blinks visibly.
- Automatically retry failed post-provisioning mesh setup (`configure_node`) with backoff while the proxy link remains connected, fail setup if zero models could be bound, and send partial Segment Block Acks with increased Config timeouts so freshly provisioned lamps reliably finish onboarding (stop flashing and switch from temporary switch/plug to light).
- Scope `onoff_authoritative` status handling to `OFF_VIA_ONOFF` devices so spec-compliant lights do not snap back in Home Assistant after Lightness/CTL/HSL commands.
- Map RGB/HS brightness (`0–255`) to SIG Mesh HSL lightness `0–32767` (`0x7FFF`) so colors stay saturated at full brightness instead of washing out to white.
- Restore Health Attention identify on standard lights (fixing broken identify tests) while keeping direct blink identify for AiDot lights, and include `ROLE_HSL` in nRF Mesh drivable roles.

## 0.1.1

- Add SIG Mesh HSL/RGB color control and preserving the selected color when adjusting brightness.
- Fix lights being incorrectly reported as on after a status poll.
- Add a quirk for AiDot Solar Spotlights [SL5C] (CID `0x0504`, PID `0x6212`) to send Generic OnOff OFF when turning the lights off, instead of setting brightness to zero and dimming them to minimum.
- RGB Color controls tested with Otdair branded RGB flood lights which originally runs on the Tuya API as well with the AiDot Solar Spotlight
- Tested on Home Assistant 2026.11.1 .



