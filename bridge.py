# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["bleak", "bless"]
# ///
"""PitPat/DeerRun walking pad -> Zwift bridge.

Reads the pad's proprietary Bluetooth stream and re-broadcasts it as a standard
Running Speed & Cadence sensor (a "footpod"), which Zwift pairs as Run Speed.

  uv run bridge.py

Runs on macOS and on a Raspberry Pi (BlueZ). Zwift must be on a *different*
device than the one running this. Keep the PitPat phone app closed: the pad
only allows one connection.
"""
import argparse
import asyncio
import json
import math
import os
import signal
import struct
import subprocess
import sys
import time

from bleak import BleakClient, BleakScanner
from bless import BlessServer, GATTAttributePermissions, GATTCharacteristicProperties

PAD_NOTIFY = "0000fba2-0000-1000-8000-00805f9b34fb"

RSC_SERVICE = "00001814-0000-1000-8000-00805f9b34fb"
RSC_MEASUREMENT = "00002a53-0000-1000-8000-00805f9b34fb"
RSC_FEATURE = "00002a54-0000-1000-8000-00805f9b34fb"
SENSOR_LOCATION = "00002a5d-0000-1000-8000-00805f9b34fb"

# Treadmill profile, sent alongside the footpod one because it can carry incline
FTMS_SERVICE = "00001826-0000-1000-8000-00805f9b34fb"
FTMS_FEATURE = "00002acc-0000-1000-8000-00805f9b34fb"
TREADMILL_DATA = "00002acd-0000-1000-8000-00805f9b34fb"

STALE_AFTER = 3.0  # seconds without a pad frame before we report 0 speed


class State:
    speed_kmh = 0.0
    distance_m = 0
    incline = 0  # pad's incline level as shown on its display
    unit = "percent"  # what that level means
    adjust = False  # send Zwift an effort-equivalent flat speed when tilted
    bonus_m = 0.0  # extra distance credited by the adjustment
    last_frame = 0.0
    connected = False


def parse_frame(data: bytes, st: State) -> bool:
    """Status frame: 68 <len> 00 <speed u16 BE, m/h> <target u16> <distance u32 BE, m>
    <incline u8> <target incline u8> ... <sum> 43"""
    if len(data) < 13 or data[0] != 0x68 or data[1] != len(data) or data[-1] != 0x43:
        return False
    st.speed_kmh = struct.unpack_from(">H", data, 3)[0] / 1000
    st.distance_m = struct.unpack_from(">I", data, 7)[0]
    st.incline = data[11]
    st.last_frame = time.monotonic()
    return True


def live_speed(st: State) -> float:
    live = st.connected and time.monotonic() - st.last_frame < STALE_AFTER
    return st.speed_kmh if live else 0.0


def grade(st: State) -> float:
    """Slope as a fraction (0.04 = 4%)."""
    return math.tan(math.radians(st.incline)) if st.unit == "degrees" else st.incline / 100


def effort_factor(kmh: float, g: float) -> float:
    """How much more energy walking at this speed costs on slope g than on the flat.

    ACSM walking equation: VO2 = 0.1*S + 1.8*S*G + 3.5 (S in m/min).
    """
    s = kmh * 1000 / 60
    return (0.1 * s + 1.8 * s * g + 3.5) / (0.1 * s + 3.5) if s > 0 else 1.0


def sent_speed(st: State) -> float:
    """Speed reported to Zwift, km/h."""
    kmh = live_speed(st)
    return kmh * effort_factor(kmh, grade(st)) if st.adjust else kmh


def sent_distance(st: State) -> int:
    return st.distance_m + round(st.bonus_m)


def treadmill_data(st: State) -> bytearray:
    pct, deg = grade(st) * 100, math.degrees(math.atan(grade(st)))
    # flags 0x000C = total distance + inclination/ramp angle present
    return bytearray(
        struct.pack("<HH", 0x000C, round(sent_speed(st) * 100))  # speed in 0.01 km/h
        + sent_distance(st).to_bytes(3, "little")
        + struct.pack("<hh", round(pct * 10), round(deg * 10))  # 0.1 %, 0.1 degree
    )


def rsc_measurement(st: State, cadence: int) -> bytearray:
    kmh = sent_speed(st)
    speed = round(kmh / 3.6 * 256)  # 1/256 m/s
    # flags 0x02 = total distance present; walking (bit 2 clear)
    return bytearray(struct.pack("<BHBI", 0x02, speed, cadence if kmh > 0 else 0, sent_distance(st) * 10))


PAD_ADDRESS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pad_address")


def release_stale_pad() -> None:
    """Linux keeps a Bluetooth link open after the program that made it has gone.

    A pad that is still connected stops advertising, so a fresh bridge would never
    find it. Drop any link left over from a previous run before scanning.
    """
    if not sys.platform.startswith("linux"):
        return
    try:
        address = open(PAD_ADDRESS_FILE).read().strip()
        if address:
            subprocess.run(["bluetoothctl", "disconnect", address], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


async def pad_loop(st: State, name_prefix: str, verbose: bool) -> None:
    await asyncio.to_thread(release_stale_pad)
    while True:
        try:
            dev = await BleakScanner.find_device_by_filter(
                lambda d, adv: (adv.local_name or d.name or "").startswith(name_prefix), timeout=10
            )
            if dev is None:
                continue
            gone = asyncio.Event()
            async with BleakClient(dev, disconnected_callback=lambda _: gone.set()) as client:

                def on_data(_, data: bytearray) -> None:
                    if parse_frame(bytes(data), st) and verbose:
                        print(f"  pad {st.speed_kmh:4.1f} km/h  {st.distance_m} m  incline {st.incline}"
                              f"  -> Zwift {sent_speed(st):4.2f} km/h ({sent_speed(st) / 1.609344:.1f} mph)")

                await client.start_notify(PAD_NOTIFY, on_data)
                st.connected = True
                try:
                    with open(PAD_ADDRESS_FILE, "w") as f:
                        f.write(dev.address)
                except OSError:
                    pass
                print(f"Pad connected ({dev.name})")
                await gone.wait()
        except Exception as e:
            print(f"Pad error: {e}")
        finally:
            if st.connected:
                print("Pad disconnected, waiting for it to come back...")
            st.connected = False
        await asyncio.sleep(2)


async def main() -> None:
    # When stopped (the web switch sends SIGTERM), unwind normally so the pad is released
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", default="WalkingPad", help="name Zwift will show (10 chars max)")
    p.add_argument("--pad", default="PitPat", help="pad's Bluetooth name prefix")
    p.add_argument("--cadence", type=int, default=0, help="fixed cadence to report (the pad doesn't send one)")
    p.add_argument("--incline-unit", choices=["percent", "degrees"], default="percent",
                   help="what the pad's incline number means")
    p.add_argument("--grade-adjust", action="store_true",
                   help="when the pad is tilted, send Zwift the flat speed that costs the same effort "
                        "(inflates Zwift's distance; off by default)")
    p.add_argument("--status-file", help="write live status here as JSON each second (used by ui.py)")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args()

    st = State()
    st.unit, st.adjust = a.incline_unit, a.grade_adjust
    print(f"Grade adjust: {'ON' if st.adjust else 'off'} (incline read as {st.unit})")
    server = BlessServer(name=a.name, loop=asyncio.get_running_loop())
    server.read_request_func = lambda ch, **_: ch.value
    read = GATTCharacteristicProperties.read
    readable = GATTAttributePermissions.readable
    await server.add_new_service(RSC_SERVICE)
    await server.add_new_characteristic(
        RSC_SERVICE, RSC_MEASUREMENT, GATTCharacteristicProperties.notify, None, readable
    )
    # feature 0x0006: total distance + walk/run status supported
    await server.add_new_characteristic(RSC_SERVICE, RSC_FEATURE, read, bytearray(b"\x06\x00"), readable)
    await server.add_new_characteristic(RSC_SERVICE, SENSOR_LOCATION, read, bytearray(b"\x00"), readable)
    await server.add_new_service(FTMS_SERVICE)
    # features: total distance + inclination supported; no controllable targets
    await server.add_new_characteristic(
        FTMS_SERVICE, FTMS_FEATURE, read, bytearray(struct.pack("<II", 0x0000000C, 0)), readable
    )
    await server.add_new_characteristic(
        FTMS_SERVICE, TREADMILL_DATA, GATTCharacteristicProperties.notify, None, readable
    )
    await server.start(prioritize_local_name=False)  # keep the service UUID in the advert
    if sys.platform == "darwin":
        # bless advertises the 16-byte form of the UUID, which doesn't fit beside the
        # name and isn't what Zwift filters on. Re-advertise with the 2-byte form.
        from CoreBluetooth import (
            CBUUID,
            CBAdvertisementDataLocalNameKey,
            CBAdvertisementDataServiceUUIDsKey,
        )

        pm = server.peripheral_manager_delegate.peripheral_manager
        pm.stopAdvertising()
        pm.startAdvertising_(
            {
                CBAdvertisementDataLocalNameKey: a.name,
                CBAdvertisementDataServiceUUIDsKey: [
                    CBUUID.UUIDWithString_("1814"),
                    CBUUID.UUIDWithString_("1826"),
                ],
            }
        )
        await asyncio.sleep(1)
        print(f"macOS advertising: {bool(pm.isAdvertising())}")
    print(f'Advertising as "{a.name}" - pair it in Zwift under Run Speed.')

    pad = asyncio.create_task(pad_loop(st, a.pad, a.verbose))
    names = {"2A53": "footpod speed", "2ACD": "treadmill data (speed + incline)"}
    seen = None
    try:
        while True:
            if sys.platform == "darwin":  # show which of our streams the app is listening to
                subs = getattr(server.peripheral_manager_delegate, "_central_subscriptions", {})
                now = sorted({str(c).upper()[-4:] if len(str(c)) == 4 else str(c).upper()[4:8]
                              for chars in subs.values() for c in chars})
                if now != seen:
                    seen = now
                    print("App is listening to: " + (", ".join(names.get(c, c) for c in now) or "nothing"))
            server.get_characteristic(RSC_MEASUREMENT).value = rsc_measurement(st, a.cadence)
            server.update_value(RSC_SERVICE, RSC_MEASUREMENT)
            server.get_characteristic(TREADMILL_DATA).value = treadmill_data(st)
            server.update_value(FTMS_SERVICE, TREADMILL_DATA)
            if a.status_file:
                status = {
                    "ts": time.time(),
                    "pad_connected": st.connected,
                    "speed_kmh": live_speed(st),
                    "sent_kmh": sent_speed(st),
                    "distance_m": st.distance_m,
                    "incline": st.incline,
                    "listening": bool(seen) if seen is not None else None,
                }
                tmp = a.status_file + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(status, f)
                os.replace(tmp, a.status_file)
            await asyncio.sleep(1)
            if st.adjust:  # credit the extra distance for the second just sent
                st.bonus_m += (sent_speed(st) - live_speed(st)) / 3.6
    finally:
        pad.cancel()  # leaving the pad connection block disconnects it cleanly
        await asyncio.gather(pad, return_exceptions=True)
        await server.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
