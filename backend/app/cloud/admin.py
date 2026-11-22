"""Owner administration of the cloud transfer budget, without touching database records.

    CLOUD_API_URL=... OWNER_TOKEN=... python -m app.cloud.admin budget show
    ... python -m app.cloud.admin budget record-meter 1.24GB   # Render dashboard figure
    ... python -m app.cloud.admin budget set-limit 3.5GiB       # at most the 4 GiB maximum
    ... python -m app.cloud.admin usage

Every change goes through the owner API and is recorded in ``budget_events``. There is no way
to reset the month's usage to zero: the month rolls over automatically at 00:00 UTC.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

import httpx

UNITS = {"": 1, "b": 1, "kb": 10**3, "mb": 10**6, "gb": 10**9, "kib": 2**10, "mib": 2**20, "gib": 2**30}


def parse_bytes(text: str) -> int:
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]*)\s*", text)
    if not match or match.group(2).lower() not in UNITS:
        raise argparse.ArgumentTypeError(f"not a size: {text!r} (examples: 1.24GB, 3.5GiB, 120000000)")
    return int(float(match.group(1)) * UNITS[match.group(2).lower()])


def human(value: int | None) -> str:
    if value is None:
        return "-"
    return f"{value / 2**30:.2f} GiB ({value:,} bytes)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cloud.admin")
    sub = parser.add_subparsers(dest="area", required=True)
    budget = sub.add_parser("budget")
    budget_sub = budget.add_subparsers(dest="action", required=True)
    budget_sub.add_parser("show")
    meter = budget_sub.add_parser("record-meter")
    meter.add_argument("size", type=parse_bytes)
    limit = budget_sub.add_parser("set-limit")
    limit.add_argument("size", type=parse_bytes)
    sub.add_parser("usage")
    args = parser.parse_args(argv)

    base = os.environ.get("CLOUD_API_URL", "").rstrip("/")
    token = os.environ.get("OWNER_TOKEN", "")
    if not base or not token:
        print("Set CLOUD_API_URL and OWNER_TOKEN in your shell (never commit them).", file=sys.stderr)
        return 2
    with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
        if args.area == "usage":
            response = client.get("/api/cloud/usage")
        elif args.action == "show":
            response = client.get("/api/cloud/budget")
        elif args.action == "record-meter":
            response = client.post("/api/cloud/budget/meter", json={"bytes": args.size})
        else:
            response = client.post("/api/cloud/budget/limit", json={"bytes": args.size})
    if response.status_code >= 400:
        print(f"Refused ({response.status_code}): {response.json().get('detail', response.text)}", file=sys.stderr)
        return 1
    data = response.json()
    if args.area == "budget":
        for key in ("month", "effective_used_bytes", "app_estimate_bytes", "meter_bytes", "limit_bytes",
                    "max_limit_bytes", "remaining_bytes"):
            value = data.get(key)
            print(f"{key:22} {human(value) if isinstance(value, int) else value}")
        print(f"{'meter_read_at':22} {data.get('meter_read_at') or 'never'}")
        print(f"{'blocked':22} {data.get('blocked')}   resets at {data.get('resets_at')}")
    else:
        print(json.dumps(data, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
