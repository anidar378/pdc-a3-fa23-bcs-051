"""Worker loop that pulls comparison tasks from the coordinator and reports results."""

import os
import socket
import time

import requests

from checker import compare, fingerprints
from corpus import make_reports

COORDINATOR_URL = os.environ.get("COORDINATOR_URL", "http://localhost:8000").rstrip("/")
POD_NAME = os.environ.get("POD_NAME", socket.gethostname())
NODE_NAME = os.environ.get("NODE_NAME", "local")
POLL_INTERVAL_SEC = 1.0

# Cache computed fingerprints by (seed, reports) to avoid regenerating reports per task.
_report_cache: dict[tuple[int, int], list[set]] = {}


def get_prints(seed: int, reports: int) -> list[set]:
    """Return cached fingerprints for (seed, reports), generating them once if needed."""
    key = (seed, reports)
    if key not in _report_cache:
        # Keep cache bounded to the latest few jobs so memory stays predictable in pods.
        if len(_report_cache) >= 4:
            _report_cache.clear()
        _report_cache[key] = [fingerprints(r) for r in make_reports(seed, reports)]
    return _report_cache[key]


def main() -> None:
    session = requests.Session()
    while True:
        try:
            resp = session.post(f"{COORDINATOR_URL}/next", timeout=10)
            if resp.status_code != 200:
                time.sleep(POLL_INTERVAL_SEC)
                continue

            task = resp.json()
            if not task or "task_id" not in task:
                time.sleep(POLL_INTERVAL_SEC)
                continue

            seed = int(task["seed"])
            reports = int(task["reports"])
            first = int(task["first"])
            last = int(task["last"])

            prints = get_prints(seed, reports)
            result = compare(prints, first, last)

            payload = {
                "task_id": task["task_id"],
                "job_id": task["job_id"],
                "compared": result["compared"],
                "flagged": result["flagged"],
                "top": result["top"],
                "pod_name": POD_NAME,
                "node_name": NODE_NAME,
            }
            session.post(f"{COORDINATOR_URL}/finish", json=payload, timeout=15)
        except Exception as exc:
            print(f"[{POD_NAME}] coordinator error: {exc}", flush=True)
            time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    main()
