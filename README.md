# walkingpad

Bridge a DeerRun / PitPat walking pad to Zwift.

These pads speak a proprietary Bluetooth protocol that Zwift can't read. `bridge.py` connects to the pad, decodes its status stream, and re-broadcasts it as a standard footpod, so Zwift pairs it as a Run Speed source and records your desk walks.

It runs on macOS or on a Raspberry Pi. A small web page (`ui.py`) turns the bridge on and off from your phone.

## What you need

- A walking pad that advertises over Bluetooth with a name starting `PitPat` (tested with a DeerRun pad that shows up as `PitPat-T01`).
- A Mac or a Raspberry Pi with Bluetooth, within a few metres of the pad. Tested on macOS and on a Pi 4 running Raspberry Pi OS Lite (Debian 13).
- [uv](https://docs.astral.sh/uv/), which installs the Python dependencies (`bleak`, `bless`) on first run. Python 3.11 to 3.13.
- Zwift on a **different** device from the one running the bridge.

The pad accepts only one Bluetooth connection, so keep the PitPat phone app closed while the bridge is running.

## Quick start

```
uv run bridge.py -v
```

Start the pad, then in Zwift choose Run and pair **WalkingPad** as the Run Speed source. With `-v` the bridge prints each reading it receives and what it sends on.

Options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--name` | `WalkingPad` | Name Zwift shows. Keep it to 10 characters or fewer. |
| `--pad` | `PitPat` | Prefix of the pad's Bluetooth name. |
| `--cadence` | `0` | Fixed cadence to report; the pad doesn't send one. |
| `--grade-adjust` | off | Credit incline as extra speed (see below). |
| `--incline-unit` | `percent` | Whether the pad's incline number is `percent` or `degrees`. |
| `--status-file` | none | Write live status as JSON each second (used by `ui.py`). |
| `-v` | off | Print every reading. |

## Web switch

```
python3 ui.py
```

Open `http://<machine>:8080`. The page starts and stops the bridge, shows whether the pad is connected and its current speed, and has toggles for grade adjust and the incline unit. It restarts the bridge if it dies and remembers the last setting in `settings.json`, so the bridge comes back after a reboot.

`--port` takes one or more ports, for example `--port 80 8080`.

There is no login. Anyone on your network can flip the switch. It can only turn the bridge on or off; nothing here can move the pad.

## Incline and grade adjust

The pad reports its incline level and the bridge passes it on, but in testing Zwift ignored treadmill incline when counting calories.

`--grade-adjust` works around that. When the pad is tilted, the bridge sends Zwift the flat speed that costs the same effort, using the ACSM walking equation:

```
VO2 = 0.1·S + 1.8·S·G + 3.5        (S in m/min, G as a fraction)
```

For example, 3.5 km/h at a 2% incline is sent as about 4.3 km/h. This inflates the speed and distance Zwift records, which is why it is off by default.

Whether the pad's incline number is a percentage or degrees is not confirmed; `percent` is an assumption.

## Running on a Raspberry Pi

Copy `bridge.py`, `ui.py` and `scan.py` to a folder such as `~/walkpad`, install uv, and run the web switch as a systemd user service.

`~/.config/systemd/user/walkpad.service`:

```ini
[Unit]
Description=Walking pad to Zwift bridge (web switch)
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 %h/walkpad/ui.py --port 8080
WorkingDirectory=%h/walkpad
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

```
loginctl enable-linger $USER
systemctl --user daemon-reload
systemctl --user enable --now walkpad.service
```

To serve on port 80 without root, allow unprivileged low ports and add `80` to `--port`:

```
echo 'net.ipv4.ip_unprivileged_port_start=80' | sudo tee /etc/sysctl.d/50-walkpad.conf
sudo sysctl --system
```

If Bluetooth is soft-blocked on a fresh install, run `sudo rfkill unblock bluetooth`.

### Use Ethernet if you can

On a Pi 4, Wi-Fi and Bluetooth share one radio chip. With the Pi on 2.4 GHz Wi-Fi, the Bluetooth link to the pad dropped repeatedly mid-walk (the pad beeps on each drop and reconnect, and Zwift loses the speed) and the Pi fell off the network. Wiring the Pi to Ethernet and turning Wi-Fi off is the suggested fix:

```
sudo nmcli radio wifi off
```

The shared radio is the suspected cause, not a proven one.

## Finding and inspecting a pad

`scan.py` is the discovery tool used to work out the protocol:

```
uv run scan.py                 # list nearby Bluetooth devices
uv run scan.py --dump <id>     # list a device's services and characteristics
uv run scan.py --watch <id>    # subscribe to everything and print raw data
```

## Protocol notes

The pad advertises a vendor service `FBA0` and streams status frames as notifications on characteristic `FBA2`, with no handshake needed.

| Bytes | Field |
| --- | --- |
| 0 | `0x68` start marker |
| 1 | Frame length |
| 3–4 | Speed, big-endian, metres per hour |
| 5–6 | Target speed |
| 7–10 | Distance, big-endian, metres |
| 11 | Incline level |
| 12 | Target incline |
| last | `0x43` end marker (preceded by a checksum) |

The bridge re-broadcasts this as two standard services: Running Speed and Cadence (`1814`), which is the one Zwift pairs as a footpod, and Fitness Machine treadmill data (`1826`), which also carries incline.

The pad does not report cadence. The bridge only reads; it never sends the pad speed or incline commands.

## Troubleshooting

- **Zwift doesn't list WalkingPad.** Check that Zwift is in Run mode and on a different device from the bridge. On macOS, allow Bluetooth access for the terminal when prompted.
- **The bridge can't find the pad.** Something else is connected to it; a connected pad stops advertising. Close the PitPat app. On a Pi, check `bluetoothctl devices Connected`: BlueZ can keep a link open after the bridge exits. The bridge drops that stale link itself at startup, using the address it saved in `pad_address`.
- **"PitPat-World" in the phone's Bluetooth list** is the pad itself, not the bridge.
- **Safari won't open the web switch.** Type the `http://` prefix; it tries HTTPS otherwise.

## License

MIT. See [LICENSE](LICENSE).
