#!/usr/bin/env python3
"""Screening-store retention: keep what people reviewed, delete the rest.

The same rule as the intel layer (``intel/retention.py``), applied to the
legacy screening store that runs in production.

Kept indefinitely
- a human or portfolio label (``manual_decisions`` / ``training_labels`` from
  a trusted source, and the label CSVs; see ``training_truth``);
- a tracked company (``tracked_domains``) or a manual override on the row;
- a domain whose Claude review is queued or running (reconsidered next run).

Everything else is deleted, leaving one small "already checked" tombstone in
``automated_exclusions`` so no crawler screens it again and Claude is never
paid for it twice:
- machine rejects ``REJECT_DAYS`` (45) after first screening, which is after
  the 14- and 30-day revisits of parked pages have run;
- every other row nobody reviewed ``UNREVIEWED_DAYS`` (90) after first
  screening.

Deleted with the row: its run membership and movement log, Claude's verdict
and review-queue row, machine-written training labels, the .AI and zone page
text, orphaned HTML and the queue payload. The queue row itself stays, marked
``discarded``; that is what stops CertStream re-queueing the domain.

**Report-only by default.** Nothing is deleted unless
``LEGACY_RETENTION_APPLY=true`` (or ``--apply``). Deletion runs in batches,
at most ``LEGACY_RETENTION_DAILY_LIMIT`` domains a day, so the write-ahead log
cannot fill the volume the way one bulk delete did.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from classification_store import (
    CLASSIFICATION_DB,
    connect_store,
    record_automated_exclusions,
)
from common import LOGS, atomic_write_json, stable_domain
from db_backend import begin_immediate
from rejection_cleanup import _delete_where, purge_automated_rejections
from training_truth import is_trusted_source, protected_training_domains

REJECT_DAYS = int(os.getenv("LEGACY_RETAIN_REJECT_DAYS", "45"))
UNREVIEWED_DAYS = int(os.getenv("LEGACY_RETAIN_UNREVIEWED_DAYS", "90"))
DAILY_LIMIT = int(os.getenv("LEGACY_RETENTION_DAILY_LIMIT", "10000"))
BATCH = 500
REPORT_PATH = LOGS / "legacy_retention_report.json"


def apply_enabled() -> bool:
    return os.getenv("LEGACY_RETENTION_APPLY", "false").strip().lower() in {"1", "true", "yes", "on"}


def _cutoff(days: int, now: datetime | None = None) -> str:
    moment = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    return moment.isoformat().replace("+00:00", "Z")


_ELIGIBLE = "((routing_bucket='reject' AND classified_at<?) OR (routing_bucket<>'reject' AND classified_at<?))"


def _chunks(values: list[str], size: int = BATCH):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def kept_domains(conn) -> set[str]:
    kept = set(protected_training_domains())
    for sql in (
        "SELECT domain FROM tracked_domains",
        "SELECT domain FROM classifications WHERE manual_override=1",
        "SELECT domain FROM claude_review_queue WHERE status IN ('queued','reviewing')",
    ):
        kept.update(stable_domain(row["domain"]) for row in conn.execute(sql).fetchall())
    return {domain for domain in kept if domain}


def report(*, now: datetime | None = None, path: Path | str = CLASSIFICATION_DB) -> dict[str, Any]:
    """What retention would delete now, counted in the database."""
    cutoffs = (_cutoff(REJECT_DAYS, now), _cutoff(UNREVIEWED_DAYS, now))
    with connect_store(path, read_only=True) as conn:
        kept = kept_domains(conn)
        total = int(conn.execute("SELECT count(*) AS n FROM classifications").fetchone()["n"])
        eligible: dict[str, dict[str, int]] = {}
        for row in conn.execute(
            "SELECT routing_bucket AS bucket, count(*) AS n, "
            "COALESCE(SUM(LENGTH(record_json)+LENGTH(excerpt)+LENGTH(description)),0) AS chars "
            f"FROM classifications WHERE {_ELIGIBLE} GROUP BY routing_bucket", cutoffs,
        ).fetchall():
            eligible[str(row["bucket"])] = {"rows": int(row["n"]), "chars": int(row["chars"])}
        # Kept domains are few; subtract the ones old enough to be eligible.
        for chunk in _chunks(sorted(kept)):
            marks = ",".join("?" * len(chunk))
            for row in conn.execute(
                "SELECT routing_bucket AS bucket, count(*) AS n, "
                "COALESCE(SUM(LENGTH(record_json)+LENGTH(excerpt)+LENGTH(description)),0) AS chars "
                f"FROM classifications WHERE {_ELIGIBLE} AND domain IN ({marks}) GROUP BY routing_bucket",
                (*cutoffs, *chunk),
            ).fetchall():
                bucket = eligible.setdefault(str(row["bucket"]), {"rows": 0, "chars": 0})
                bucket["rows"] -= int(row["n"])
                bucket["chars"] -= int(row["chars"])
        diligence = int(conn.execute(
            f"SELECT count(*) AS n FROM claude_diligence WHERE domain IN (SELECT domain FROM classifications "
            f"WHERE {_ELIGIBLE})", cutoffs).fetchone()["n"])
    due = {bucket: counts for bucket, counts in sorted(eligible.items()) if counts["rows"] > 0}
    due_rows = sum(counts["rows"] for counts in due.values())
    return {
        "generated_at": (now or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z"),
        "mode": "deleting" if apply_enabled() else "report_only",
        "rules": {"reject_days": REJECT_DAYS, "unreviewed_days": UNREVIEWED_DAYS, "daily_limit": DAILY_LIMIT},
        "classifications": total,
        "kept_domains": len(kept),
        "due_rows": due_rows,
        "due_by_bucket": due,
        "due_payload_mb": round(sum(counts["chars"] for counts in due.values()) / 1_000_000, 1),
        "claude_verdicts_among_due": diligence,
        "remaining_after": total - due_rows,
    }


def due_domains(*, now: datetime | None = None, limit: int = DAILY_LIMIT,
                path: Path | str = CLASSIFICATION_DB) -> list[dict[str, Any]]:
    """Oldest first, keyset-paged so memory stays flat on a large store."""
    cutoffs = (_cutoff(REJECT_DAYS, now), _cutoff(UNREVIEWED_DAYS, now))
    selected: list[dict[str, Any]] = []
    with connect_store(path, read_only=True) as conn:
        kept = kept_domains(conn)
        after = ("", "")
        while len(selected) < limit:
            rows = conn.execute(
                "SELECT domain, routing_bucket, routing_reason, fit_score, content_source, classified_at "
                f"FROM classifications WHERE {_ELIGIBLE} AND (classified_at>? OR (classified_at=? AND domain>?)) "
                "ORDER BY classified_at, domain LIMIT ?",
                (*cutoffs, after[0], after[0], after[1], BATCH),
            ).fetchall()
            if not rows:
                break
            for row in rows:
                if stable_domain(row["domain"]) not in kept:
                    selected.append(dict(row))
            after = (rows[-1]["classified_at"], rows[-1]["domain"])
    return selected[:limit]


def apply(*, now: datetime | None = None, limit: int = DAILY_LIMIT,
          path: Path | str = CLASSIFICATION_DB, stores: dict[str, Any] | None = None) -> dict[str, int]:
    """Tombstone and delete due domains, one batch per transaction.

    ``stores`` overrides the queue, corpus and data paths passed to
    ``purge_automated_rejections`` (tests point them at temporary files).
    """
    totals = {"domains": 0, "classification_rows": 0, "claude_verdicts": 0, "ai_page_rows": 0, "zone_page_rows": 0}
    due = due_domains(now=now, limit=limit, path=path)
    for start in range(0, len(due), BATCH):
        batch = due[start:start + BATCH]
        domains = [stable_domain(row["domain"]) for row in batch]
        record_automated_exclusions(
            [{"domain": row["domain"], "routing_bucket": row["routing_bucket"],
              "routing_reason": f"retention:{row['routing_reason'] or row['routing_bucket']}"[:300],
              "glasswing_rating": row["fit_score"], "content_source": row["content_source"]} for row in batch],
            path=path,
        )
        with connect_store(path) as conn:
            begin_immediate(conn)
            totals["claude_verdicts"] += _delete_where(conn, "claude_diligence", "domain", domains)
            _delete_where(conn, "classification_run_membership", "domain", domains)
            for chunk in _chunks(domains):
                marks = ",".join("?" * len(chunk))
                conn.execute(f"DELETE FROM claude_review_queue WHERE domain IN ({marks}) "
                             "AND status NOT IN ('queued','reviewing')", chunk)
                labels = conn.execute(f"SELECT domain, source FROM training_labels WHERE domain IN ({marks})",
                                      chunk).fetchall()
                machine = [row["domain"] for row in labels if not is_trusted_source(row["source"])]
                _delete_where(conn, "training_labels", "domain", machine)
            conn.commit()
        purged = purge_automated_rejections(domains, classification_db=path, clean_csv=False, **(stores or {}))
        for key in ("classification_rows", "ai_page_rows", "zone_page_rows"):
            totals[key] += int(purged.get(key, 0))
        totals["domains"] += len(domains)
    return totals


def run_daily(*, now: datetime | None = None) -> dict[str, Any]:
    """Report, then delete when switched on. Written where the health page reads it."""
    result = report(now=now)
    result["eastern_day"] = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York")).date().isoformat()
    if apply_enabled():
        result["deleted"] = apply(now=now)
        result["after"] = report(now=now)
    try:
        atomic_write_json(REPORT_PATH, result)
    except OSError:
        pass
    return result


def latest_report() -> dict[str, Any] | None:
    try:
        return json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="delete due rows (default: report only)")
    parser.add_argument("--limit", type=int, default=DAILY_LIMIT)
    args = parser.parse_args()
    print(json.dumps(report(), indent=2))
    if args.apply:
        print(json.dumps({"deleted": apply(limit=args.limit)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
