#!/usr/bin/env python3
"""Read-only monitor for mapping the kettle's modes and flags.

Polls `state` (the only command it sends) and records:

- every change to any field except the ones that tick on their own
  (temperature, clock, tick counters), with the full raw state;
- a temperature sample whenever it moves 0.5 °C, and at least every 10 s,
  so heating and hold curves can be reconstructed.

Output: one JSON object per line (JSONL) in the log file, plus a short
human-readable line on stdout.

Usage:
    python tools/ekg_monitor.py 192.168.30.22 session.jsonl [--interval 0.5]

Mark what you're doing with --note from another terminal; the line is
written to the same log with a timestamp:
    python tools/ekg_monitor.py --note "step 5: pressed start" session.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fellow_ekg import EKGClient, EKGError  # noqa: E402

# Fields that change without any user action; excluded from change detection.
NOISY = {"tempr", "clock", "ticks", "value"}
TEMP_DELTA = 0.5
TEMP_EVERY = 10.0


def now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def write(log, record: dict) -> None:
    log.write(json.dumps(record) + "\n")
    log.flush()


async def monitor(host: str, path: Path, interval: float) -> None:
    with path.open("a") as log:
        async with EKGClient(host, timeout=3) as client:
            await _loop(client, host, path, interval, log)


async def _loop(client: EKGClient, host: str, path: Path, interval: float, log) -> None:
    last_fields: dict[str, str] | None = None
    last_temp: float | None = None
    last_temp_at = 0.0
    errors = 0

    write(log, {"t": now(), "event": "start", "host": host})
    print(f"{now()} monitoring {host} -> {path} (Ctrl-C to stop)", flush=True)
    while True:
        try:
            state = await client.get_state()
            errors = 0
        except EKGError as err:
            errors += 1
            write(log, {"t": now(), "event": "error", "error": str(err)})
            if errors in (1, 10) or errors % 60 == 0:
                print(f"{now()} error ({errors}x): {err}", flush=True)
            await asyncio.sleep(max(interval, 1.0))
            continue

        fields = {k: v for k, v in state.values.items() if k not in NOISY}
        temp = state.temperature
        mono = time.monotonic()

        if fields != last_fields:
            changed = None
            if last_fields is not None:
                changed = {
                    k: [last_fields.get(k), fields.get(k)]
                    for k in sorted(set(fields) | set(last_fields))
                    if last_fields.get(k) != fields.get(k)
                }
            write(log, {"t": now(), "event": "change", "temp": temp,
                        "changed": changed, "values": state.values})
            summary = ", ".join(f"{k}: {a} -> {b}" for k, (a, b) in (changed or {}).items())
            temp_text = f"{temp:6.1f}°C" if temp is not None else "   ?°C"
            print(f"{now()} {state.mode or '?':>10} {temp_text}  {summary or 'initial state'}", flush=True)
            last_fields = fields

        if temp is not None and (
            last_temp is None
            or abs(temp - last_temp) >= TEMP_DELTA
            or mono - last_temp_at >= TEMP_EVERY
        ):
            write(log, {"t": now(), "event": "temp", "temp": temp, "mode": state.mode})
            last_temp, last_temp_at = temp, mono

        await asyncio.sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host", nargs="?", help="kettle IP or hostname")
    parser.add_argument("log", type=Path, help="JSONL log file (appended)")
    parser.add_argument("--interval", type=float, default=0.5, help="poll interval in seconds")
    parser.add_argument("--note", help="append a timestamped note to the log and exit")
    args = parser.parse_args()

    if args.note:
        with args.log.open("a") as log:
            write(log, {"t": now(), "event": "note", "note": args.note})
        print(f"{now()} noted: {args.note}")
        return
    if not args.host:
        parser.error("host is required unless --note is given")
    try:
        asyncio.run(monitor(args.host, args.log, args.interval))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
