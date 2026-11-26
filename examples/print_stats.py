#!/usr/bin/env python3
"""Read a stats JSON document on stdin and print one row per lap."""
from __future__ import annotations

import json
import sys


def main() -> int:
    stats = json.load(sys.stdin)
    print(
        f"race={stats.get('race_id')} runners={stats.get('runner_count')} "
        f"total_laps={stats.get('total_laps')}"
    )
    for lap in stats.get("laps", []):
        print(
            "  lap {lap}: samples={samples} pending={pending} "
            "average_duration_ms={avg}".format(
                lap=lap["lap"],
                samples=lap["sample_count"],
                pending=lap["pending_count"],
                avg=lap["average_duration_ms"],
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
