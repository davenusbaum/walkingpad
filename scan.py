# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["bleak>=0.22"]
# ///
"""Find the walking pad over Bluetooth and show what it speaks.

  uv run scan.py                 # list nearby BLE devices (15s)
  uv run scan.py --dump <id>     # connect and list every service/characteristic
  uv run scan.py --watch <id>    # connect, subscribe to everything, print raw data

Close the PitPat app (and turn off Bluetooth on your phone) first: the pad
only accepts one connection at a time and stops advertising while connected.
"""
import argparse
import asyncio
from datetime import datetime

from bleak import BleakClient, BleakScanner

KNOWN = {
    "00001826-0000-1000-8000-00805f9b34fb": "FTMS (Fitness Machine) - Zwift can use this directly",
    "00001814-0000-1000-8000-00805f9b34fb": "RSC (Running Speed & Cadence) - Zwift can use this directly",
    "0000fff0-0000-1000-8000-00805f9b34fb": "FFF0 vendor serial (typical of PitPat/proprietary pads)",
    "0000fba0-0000-1000-8000-00805f9b34fb": "FBA0 vendor service (PitPat)",
    "0000180a-0000-1000-8000-00805f9b34fb": "Device Information",
}
NAME_HINTS = ("deer", "pitpat", "pit-pat", "treadmill", "walk", "ftms", "superun", "sperax", "run")


def label(uuid: str) -> str:
    return KNOWN.get(uuid.lower(), "")


async def scan(seconds: float) -> None:
    print(f"Scanning for {seconds:.0f}s...\n")
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    rows = sorted(found.values(), key=lambda da: da[1].rssi, reverse=True)
    for dev, adv in rows:
        name = adv.local_name or dev.name or ""
        uuids = [u.lower() for u in adv.service_uuids]
        likely = any(h in name.lower() for h in NAME_HINTS) or any(
            u in KNOWN and u != "0000180a-0000-1000-8000-00805f9b34fb" for u in uuids
        )
        if not name and not likely:
            continue
        print(f"{'>>' if likely else '  '} {name or '(no name)':<28} rssi {adv.rssi:>4}  id {dev.address}")
        for u in uuids:
            print(f"       service {u}  {label(u)}")
        for cid, data in adv.manufacturer_data.items():
            print(f"       mfr 0x{cid:04x}: {data.hex()}")
    print(f"\n{len(rows)} devices seen (unnamed ones hidden). '>>' marks likely candidates.")


async def dump(address: str) -> None:
    async with BleakClient(address, timeout=20) as client:
        print(f"Connected to {address}\n")
        for svc in client.services:
            print(f"service {svc.uuid}  {label(svc.uuid)}")
            for ch in svc.characteristics:
                line = f"    char {ch.uuid}  [{', '.join(ch.properties)}]"
                if "read" in ch.properties:
                    try:
                        val = await client.read_gatt_char(ch)
                        line += f"  = {val.hex()}  {bytes(val)!r}"
                    except Exception as e:  # some chars refuse reads
                        line += f"  (read failed: {e})"
                print(line)


async def watch(address: str, seconds: float) -> None:
    async with BleakClient(address, timeout=20) as client:
        print(f"Connected to {address}. Start the belt and change speed a few times.\n")

        def handler(ch, data: bytearray) -> None:
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            print(f"{ts}  {ch.uuid[4:8]}  {data.hex(' ')}")

        for svc in client.services:
            for ch in svc.characteristics:
                if "notify" in ch.properties or "indicate" in ch.properties:
                    try:
                        await client.start_notify(ch, handler)
                        print(f"subscribed {ch.uuid}")
                    except Exception as e:
                        print(f"could not subscribe {ch.uuid}: {e}")
        print()
        await asyncio.sleep(seconds)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dump", metavar="ID")
    p.add_argument("--watch", metavar="ID")
    p.add_argument("-t", "--time", type=float, default=None, help="seconds (scan 15, watch 60)")
    a = p.parse_args()
    if a.dump:
        asyncio.run(dump(a.dump))
    elif a.watch:
        asyncio.run(watch(a.watch, a.time or 60))
    else:
        asyncio.run(scan(a.time or 15))


if __name__ == "__main__":
    main()
