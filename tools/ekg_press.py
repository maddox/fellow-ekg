#!/usr/bin/env python3
"""Send one simulated button press or dial turn to the kettle.

This CHANGES the kettle's state (it's like touching the controls), so it
only accepts the UI commands below, and requires --at-kettle to confirm
someone is physically there watching. It never sends heaton/heatoff or
any settings, Wi-Fi or firmware command.

Usage:
    python tools/ekg_press.py 192.168.30.22 right --at-kettle [--log session.jsonl]

Commands (from the firmware's `help`):
    1, 2        short press of button 1 / button 2
    1d, 1u      push / release button 1 (for long presses)
    2d, 2u      push / release button 2
    left, right rotate the dial one step
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fellow_ekg import EKGClient, EKGError  # noqa: E402

ALLOWED = {"1", "2", "1d", "1u", "2d", "2u", "left", "right"}


async def press(host: str, command: str) -> list[str]:
    async with EKGClient(host, timeout=5) as client:
        return await client.command(command)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host")
    parser.add_argument("command", choices=sorted(ALLOWED))
    parser.add_argument("--at-kettle", action="store_true",
                        help="confirm someone is at the kettle watching it")
    parser.add_argument("--log", type=Path, help="also record the press in this JSONL log")
    args = parser.parse_args()

    if not args.at_kettle:
        parser.error("refusing to touch the kettle's controls without --at-kettle")

    t = datetime.now().isoformat(timespec="milliseconds")
    try:
        output = asyncio.run(press(args.host, args.command))
    except EKGError as err:
        print(f"{t} {args.command}: FAILED {err}")
        sys.exit(1)
    print(f"{t} sent {args.command!r}: {output or 'ok'}")
    if args.log:
        with args.log.open("a") as log:
            log.write(json.dumps({"t": t, "event": "press", "command": args.command,
                                  "output": output}) + "\n")


if __name__ == "__main__":
    main()
