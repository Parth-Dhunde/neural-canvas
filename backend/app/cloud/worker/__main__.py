"""Start the GPU worker: ``python -m app.cloud.worker [--forever] [--once]``.

Reads CLOUD_API_URL, WORKER_TOKEN and WORKER_ID from the process environment only; no file is
read. Export them first, e.g. ``set -a; . ../../cloud-setup/worker.env; set +a`` (that file lives
outside Git). Refuses to start unless its root is the isolated ``cloud-worker/jobs`` folder.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cloud.worker")
    parser.add_argument("--forever", action="store_true", help="keep polling instead of exiting after 30 idle minutes")
    parser.add_argument("--once", action="store_true", help="process at most one job, then exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    api_url = os.environ.get("CLOUD_API_URL", "").rstrip("/")
    token = os.environ.get("WORKER_TOKEN", "")
    worker_id = os.environ.get("WORKER_ID", "")
    problems = []
    if not api_url.startswith("https://") and not api_url.startswith("http://127.0.0.1"):
        problems.append("CLOUD_API_URL must be the https:// URL of the Render API")
    if len(token) < 32:
        problems.append("WORKER_TOKEN is missing or too short")
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", worker_id):
        problems.append("WORKER_ID must be 1-64 characters of a-z, 0-9, _ or -")
    if problems:
        print("Worker refused to start: " + "; ".join(problems), file=sys.stderr)
        return 2

    # Same effect as activating the virtual environment: engine settings such as
    # INSTANT_NGP_PYTHON=python3 must resolve to this environment's interpreter, as they do
    # for the local backend started from an activated venv.
    bin_dir = os.path.dirname(sys.executable)
    if bin_dir and os.environ.get("PATH", "").split(os.pathsep)[0] != bin_dir:
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

    from app.cloud.worker.isolation import IsolationError, prepare_root

    try:
        root = prepare_root()
    except IsolationError as exc:
        print(f"Worker refused to start: {exc}", file=sys.stderr)
        return 2
    from app.cloud.worker.bridge import LocalBridge
    from app.cloud.worker.runner import CloudAPI, CloudWorker

    async def run() -> None:
        bridge = LocalBridge(root.path)
        api = CloudAPI(api_url, token, worker_id)
        try:
            await CloudWorker(api, bridge).run(forever=args.forever, once=args.once)
        finally:
            await api.close()
            await bridge.close()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("Worker stopped. A job in progress is requeued when its lease expires.")
    finally:
        root.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
