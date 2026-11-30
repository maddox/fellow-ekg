# fellow-ekg

Async Python library for controlling a **Fellow Stagg EKG Pro** electric kettle
over your local network, with no cloud and no app.

The EKG Pro is discontinued and its app no longer works, but the kettle's
firmware still runs a small HTTP server with a debug command line. This
library wraps that interface so the kettle can be used from scripts and
Home Assistant.

> Not affiliated with or endorsed by Fellow. Use at your own risk; see
> [Safety](#safety).

## Features

- Find kettles on the LAN via mDNS
- Read firmware info, water temperature, target and boil temperatures, and kettle mode
- Turn the kettle on and off and set its target temperature, through the
  kettle's own controls, so it heats and holds exactly as if you'd used it by hand
- Fully async (`aiohttp`), and accepts a shared session, as Home Assistant expects
- Small: one required dependency (`aiohttp`), with `zeroconf` optional for discovery

## Installation

```bash
pip install "fellow-ekg[aiohttp,discovery] @ git+https://github.com/maddox/fellow-ekg"
```

Requires Python 3.11+. The package has no required dependencies on purpose,
so install the extras:

- `aiohttp`: the HTTP client. Required unless your environment already has
  aiohttp, as Home Assistant does.
- `discovery`: `zeroconf`, for mDNS discovery.

Why: Home Assistant installs integration requirements with
`uv pip install --upgrade`. That re-resolves every transitive dependency, and
a hard `aiohttp` requirement made uv try to upgrade `multidict` inside Home
Assistant's read-only system packages, which failed the install.

## Quick start

```python
import asyncio
from fellow_ekg import EKGClient, async_discover

async def main():
    kettles = await async_discover(timeout=5)
    print(kettles)

    async with EKGClient(kettles[0].host) as kettle:
        print(await kettle.get_firmware_info())
        state = await kettle.get_state()
        print(state.mode, state.temperature, state.target_temperature)
        # S_Off 26.04 96.11

asyncio.run(main())
```

## Discovery

Kettles advertise `_ekg._tcp.local.` over mDNS with a hostname like
`EKG-f0-73-3c.local.`. The suffix is the last three bytes of the MAC address
and is exposed as `unique_id`.

```python
await async_discover(timeout=5)
# [DiscoveredKettle(name='EKG', hostname='EKG-f0-73-3c.local.', host='192.168.30.22',
#                   mdns_port=8888, mac_suffix='f0:73:3c')]
```

The advertised port (8888) isn't the CLI; the client always talks to port 80.
Pass an existing `AsyncZeroconf` instance via `aiozc=` to reuse it.

## API

### `EKGClient(host, session=None, *, port=80, timeout=10)`

| Method | Kettle command | Returns / notes |
|---|---|---|
| `get_firmware_info()` | `GET /` | `FirmwareInfo(version, build_date, build_time, running_partition)`. No side effects; good for connection checks |
| `get_state()` | `state` | `EKGState`; see below. One request returns everything |
| `get_temperature()` | `state` | Current water temperature in °C (`float \| None`) |
| `turn_on()` | `2` | Presses the power button if the kettle is off. It heats to its set temperature, then holds. Returns the new `EKGState` |
| `turn_off()` | `2` | Presses the power button if the kettle is on |
| `set_target_temperature(celsius)` | `left`/`right` | Turns the dial until `target_temperature` is the closest step to `celsius`. Only works while the kettle is on |
| `press_power()` | `2` | One raw press of the power button, which toggles |
| `command(cmd)` | any | Escape hatch: returns output lines for any CLI command |
| `close()` | | Closes the session if the client created it |

Errors:

- `EKGConnectionError`: the kettle is unreachable, timed out, or returned an HTTP error
- `EKGCommandError`: the kettle rejected the command, or produced no output for it
- `EKGStateError`: the kettle can't do that right now. It's off the base, in
  the settings menu, off when you try to set the target, or it didn't respond
  to a press
- All inherit from `EKGError`

### `EKGState`

All temperatures are in °C, whatever the kettle's display units are.

| Property | Source line | Example |
|---|---|---|
| `mode` | `mode=S_Heat+tset` | `"S_Heat+tset"`, raw; see [Modes](#modes) |
| `base_mode` / `mode_overlay` | | `"S_Heat"` / `"tset"` |
| `is_on` | | `True` while starting, heating or holding, `False` when off, `None` while off the base |
| `is_heating` / `is_holding` / `off_base` | | `bool` |
| `display_units` | `units=0` | `"F"` (`0`) or `"C"` (`1`) |
| `temperature` | `tempr=26.110954 C` | `26.11`, the current water temperature. `None` off the base (`tempr=nan C`) |
| `target_temperature` | `temprT=96.111115 C` | `96.11`, the kettle's own target (set on the dial) |
| `boil_temperature` | `temprB=100.000000 C` | `100.0`, adjusted for the altitude setting |
| `display_setpoint` | `temps=205 F` | `(205.0, "F")`, the target as the display shows it |
| `screen` | `scrname=wnd` | `"wnd"` |
| `clock` | `clock=16:39` | `"16:39"` |
| `ble_connected` | `ble conn=0` | `False` |
| `kettle_flags` | `ketl= ho 0 wd 0 nw 0 ipb 0 bf 0 tr 0` | `{"ho": 0, ...}`; meanings unknown |
| `values` | every `key=value` line | `dict[str, str]`, verbatim |
| `raw` | all output lines | `list[str]` |

Full `state` output from a real kettle:

```
scrname=wnd
value=50663463
mode=S_Off
tempr=26.110954 C
temprB=100.000000 C
temprT=96.111115 C
ketl= ho 0 wd 0 nw 0 ipb 0 bf 0 tr 0
temps=205 F
tempsc=205 F
units=0
clock=16:39
ticks=-1430236073 -1439438423 -1430237792
ble conn=0
```

### Modes

Observed on firmware 1.2.5CL. A `+` suffix is a UI overlay on the base mode.

| Mode | Meaning |
|---|---|
| `S_Off` | Off |
| `S_StartupToTempr` | About 3 s right after power-on |
| `S_Heat` | Heating to the set temperature |
| `S_Hold` | At the set temperature and holding it |
| `S_Standby` | Lifted off the base. Returns to the previous mode when put back |
| `+tset` | The dial was just turned. Clears after about 2–3 s |
| `+menu` | The settings menu is open. `scrname` shows the page, e.g. `menu - units.png` |

Behavior worth knowing:

- Each dial click moves the setpoint 5 °F, with 212 °F at the top. The dial is
  ignored while the kettle is off.
- Button `2` is power. Button `1` does nothing while the kettle is off.
- In °C mode, `tempsc` shows garbage like `192 2C`. `temprT` is always correct.

### Discovery

- `async_discover(timeout=5.0, aiozc=None) -> list[DiscoveredKettle]`
- `kettle_from_service_info(info) -> DiscoveredKettle | None`: turns a zeroconf
  `ServiceInfo` into a `DiscoveredKettle`
- `SERVICE_TYPE = "_ekg._tcp.local."`

## Home Assistant

This library is meant to back a custom integration:

- Create the client with HA's shared session:
  `EKGClient(host, async_get_clientsession(hass))`
- Add `"zeroconf": ["_ekg._tcp.local."]` to `manifest.json` so HA discovers
  kettles automatically, and use `DiscoveredKettle.unique_id` as the config
  entry's unique ID
- Use `get_firmware_info()` in the config flow to check the connection
- Poll `get_state()` with a `DataUpdateCoordinator`

## Safety

The library drives the kettle only through its physical controls, so the
firmware stays in charge of heating, holding and its own protections.

The CLI also has `heaton`/`heatoff`, which switch the heater pin directly.
The library deliberately doesn't wrap them. On a real kettle, `heaton`
logged `set HEAT High` while the mode stayed `S_Off` and the display stayed
blank. The element can be on without the kettle or anything watching it
knowing. Don't use them.

## How it works

The kettle is an ESP32 that serves:

| Endpoint | What it is |
|---|---|
| `GET /` | Status page: firmware version, build date, OTA partition layout |
| `GET /cli?cmd=<command>` | Debug CLI. Returns an HTML form plus ESP-IDF log lines |
| `GET /api` | Exists, but its request format is unknown |

None of these require authentication. A CLI response looks like:

```
<form action="cli" method="GET">...</form>
I (2864731213) Cli: cmd len 5: 'state'
I (2864731223) Main: OTA vd 1 ldt 2765075 ...
scrname=wnd
mode=S_Off
I (2864731243) Cli: command 'state' ret 0
```

The page appears to show a shared log buffer that can include output from
earlier commands. The parser keeps only the lines between the *last* echo of
the command it sent and that command's `ret` trailer. It drops log lines from
other tasks, and raises an error if the echo is missing or `ret` isn't 0. It
never returns stale output. The client also sends commands one at a time.

The `temp` command looks like the obvious way to read temperature, but it only
reports statistics after `tstprd` has been set, and returns zeros otherwise.
The library reads temperature from `state` instead.

Firmware this was built against: `1.2.5CL CLI` (built Dec 10 2025), with
factory partition `1.1.14SSB`.

### Notable CLI commands

`help` lists about 80 commands. Highlights:

| Group | Commands |
|---|---|
| Read-only | `state`, `temp`, `prts` (settings), `prtclock`, `fwinfo`, `heapprt`, `logprt`, `bc` |
| Physical controls | `1`, `2` (short press), `1d`/`1u`, `2d`/`2u` (press/release), `left`/`right` (dial) |
| Settings | `setunitsc`/`setunitsf`, `setclock`, `setanalog`/`setdigital`, `setaltitudem`/`setaltitudef`, `setsetting` |
| Heater (raw GPIO, don't use) | `heaton`/`heatoff`, `warmon`/`warmoff`, `warmduty` |
| Wi-Fi / BLE | `wifiprt`, `wifioff`, `wifista`, `wifisap`, `provreset`, `bleen`/`bledis` |
| Firmware (dangerous) | `httpfw <url>`, `setpart`, `eraseotherpart`, `clrsettings`, `reset` |

The button and dial commands go through the kettle's normal UI logic, so
the library uses them for control.

## Security note

Anyone who can reach the kettle on port 80 can turn on the heater or flash new
firmware. Put it on an isolated IoT VLAN and block its internet access. Allow
only your Home Assistant host to reach it.

## Known gaps

- The `ketl` flags never changed during testing, so their meanings are unknown.
- What button `1` does while the kettle is on, and the long presses, haven't
  been mapped.
- The lowest dial setpoint hasn't been confirmed on a real kettle.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```

The tests use real responses captured from a kettle (`tests/fixtures/`) and a
fake kettle on localhost. They never touch a real device.
