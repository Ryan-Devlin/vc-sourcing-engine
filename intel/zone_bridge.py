"""CZDS zone-file additions → ``zone_first_seen`` dates for known domains.

The zone worker already downloads each day's zone file and writes the names
added since the previous snapshot to ``added.txt.gz`` (100–165k names a day
for .com). Storing that firehose would be almost entirely junk, so this
module does one streaming pass over the file and records a date only for
domains the intel store already tracks. Nothing else from the file is kept.

It runs where the file is: the zone worker calls ``record_from_zone_worker``
right after a day's import succeeds (the delta files live on that worker's
volume, which other services cannot read). ``CZDSDeltaProvider`` uses the same
function when everything shares one machine.
"""

from __future__ import annotations

import gzip
import os
from pathlib import Path
from typing import Any

from . import entities


def known_domains_for_tld(conn, tld: str) -> set[str]:
    return {r["domain"] for r in conn.execute(
        "SELECT domain FROM domains WHERE domain LIKE ?", (f"%.{tld}",)).fetchall()}


def record_zone_additions(conn, *, tld: str, snapshot_day: str, added_path: str | Path,
                          known: set[str] | None = None) -> dict[str, Any]:
    path = Path(str(added_path or ""))
    if not path.is_file():
        return {"tld": tld, "day": snapshot_day, "status": "missing_file"}
    known = known if known is not None else known_domains_for_tld(conn, tld)
    if not known:
        return {"tld": tld, "day": snapshot_day, "status": "ok", "known": 0, "scanned": 0, "matched": 0}
    opener = gzip.open if path.suffix == ".gz" else open
    scanned = matched = 0
    with opener(path, "rt", encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            scanned += 1
            name = line.strip().lower().rstrip(".")
            if name in known:
                entities.record_domain_event(conn, name, "zone_first_seen", snapshot_day, source_provider="czds",
                                             evidence={"tld": tld})
                matched += 1
    conn.commit()
    return {"tld": tld, "day": snapshot_day, "status": "ok", "known": len(known), "scanned": scanned, "matched": matched}


def record_from_zone_worker(tld: str, snapshot_day: str, added_path: str) -> dict[str, Any]:
    """Entry point for the zone worker. Never raises.

    Runs only when the intel store is shared Postgres (or explicitly enabled),
    so a worker without the shared database never writes a stray local file.
    """
    try:
        from .db import session, using_postgres

        if os.getenv("INTEL_ZONE_BRIDGE", "auto").lower() in {"0", "false", "off"}:
            return {"status": "disabled"}
        if not using_postgres() and os.getenv("INTEL_ZONE_BRIDGE", "auto").lower() != "1":
            return {"status": "skipped", "reason": "intel store is not shared with this worker"}
        with session() as conn:
            return record_zone_additions(conn, tld=tld, snapshot_day=snapshot_day, added_path=added_path)
    except Exception as exc:  # the zone import must never fail because of this
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
