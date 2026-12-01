"""Dedicated intel worker: ``python -m intel.worker``.

Ticks the scheduler and drains queues. Honours the platform-wide
"everything off" switch (``runtime_control.automation_enabled``) when that
module is importable, so pausing the platform pauses this worker too.

Options:
  --queues q1,q2   only claim from these queues (default: all)
  --once           one tick + one drain, then exit (cron-friendly)
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time

from . import db, jobs, pipeline

_STOP = False


def _stop(*_):
    global _STOP
    _STOP = True


def _automation_enabled() -> bool:
    try:
        from runtime_control import automation_enabled

        return bool(automation_enabled())
    except Exception:
        return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queues", default="")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--batch", type=int, default=int(os.getenv("INTEL_WORKER_BATCH", "25")))
    parser.add_argument("--interval", type=float, default=float(os.getenv("INTEL_WORKER_INTERVAL_SECONDS", "30")))
    args = parser.parse_args(argv)
    queues = [q for q in args.queues.split(",") if q] or None
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    while not _STOP:
        if _automation_enabled():
            try:
                with db.session() as conn:
                    pipeline.tick(conn)
                    results = jobs.run_pending(conn, queues=queues, max_jobs=args.batch)
                if results:
                    summary = {}
                    for r in results:
                        summary[r["status"]] = summary.get(r["status"], 0) + 1
                    print(f"intel worker: {summary}", flush=True)
            except Exception as exc:  # never die on one bad cycle
                print(f"intel worker cycle failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        if args.once:
            break
        for _ in range(int(args.interval * 10)):
            if _STOP:
                break
            time.sleep(0.1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
