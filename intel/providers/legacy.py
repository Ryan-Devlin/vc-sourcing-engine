"""Pull bridges from the existing pipelines into the intel store.

Each bridge opens the legacy store **read-only**, pages through it with a
keyset watermark, and emits observations. None of them writes to a legacy
table or adds work to a legacy hot path, so the existing CertStream, Form D,
zone and Founder Signals pipelines run exactly as before.

Storage policy (see ARCHITECTURE D4): the screening bridge copies companies
the legacy pipeline retained, and attaches CertStream / RDAP / CZDS dates
only to domains that became companies. It never copies the 250k-row queue.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from ..classify import classify_text, clean_company_name
from ..discovery import Observation, PersonRef, register_provider
from ..normalize import normalize_domain
from ..util import content_hash, loads

_ROOT = Path(__file__).resolve().parents[2]
for _src in (_ROOT, _ROOT / "zone-universe" / "src", _ROOT / "ai-domain-search-engine" / "src"):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

EXCLUDED_REASONS = {
    "parked_or_for_sale", "generic_hosting_or_registrar_placeholder", "inaccessible_site",
    "hosting_or_domain_registration_business",
}


def _split_watermark(watermark: str) -> tuple[str, str]:
    if "|" in watermark:
        moment, key = watermark.split("|", 1)
        return moment, key
    return "", ""


def _chunks(values: list[str], size: int = 200):
    for start in range(0, len(values), size):
        yield values[start:start + size]


# --------------------------------------------------------- legacy screening

class LegacyScreeningProvider:
    name = "legacy_screening"
    description = ("Companies retained by the existing website screening (CertStream, .AI and .COM/.APP "
                   "crawlers), with CertStream first-seen and RDAP registration dates attached.")
    required_env: tuple[str, ...] = ()

    def _connect(self):
        import classification_store

        return classification_store.connect_store(classification_store.CLASSIFICATION_DB, read_only=True)

    def available(self) -> tuple[bool, str]:
        try:
            conn = self._connect()
            try:
                conn.execute("SELECT domain FROM classifications LIMIT 1").fetchall()
            finally:
                conn.close()
            return True, ""
        except Exception as exc:
            return False, f"classification store unavailable: {type(exc).__name__}"

    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]:
        min_words = int(os.getenv("INTEL_BRIDGE_MIN_WORDS", "40"))
        min_fit = int(os.getenv("INTEL_BRIDGE_MIN_FIT", "25"))
        moment, last_domain = _split_watermark(watermark)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT domain,company_name,final_url,description,excerpt,availability_status,content_source,"
                "routing_bucket,routing_reason,fit_score,thesis_pillar,word_count,classified_at,updated_at "
                "FROM classifications WHERE (updated_at > ? OR (updated_at = ? AND domain > ?)) "
                "ORDER BY updated_at, domain LIMIT ?",
                (moment, moment, last_domain, int(limit)),
            ).fetchall()
        finally:
            conn.close()
        observations: list[Observation] = []
        kept: list[str] = []
        new_watermark = watermark
        for row in rows:
            row = dict(row)
            new_watermark = f"{row['updated_at']}|{row['domain']}"
            if not self._retained(row, min_words, min_fit):
                continue
            domain = normalize_domain(row["domain"])
            if not domain:
                continue
            kept.append(domain)
            text = " ".join([row["company_name"] or "", row["description"] or "", row["excerpt"] or ""])
            classification = classify_text(text)
            fields = classification.as_fields()
            fields["description"] = (row["description"] or "")[:1000]
            fields["facts"] = {
                **fields.get("facts", {}),
                # The legacy screener's thesis opinion, carried for continuity only. The
                # universal scores never read it; a workspace mandate may.
                "legacy_screening": {
                    "fit_score": int(row["fit_score"] or 0),
                    "bucket": row["routing_bucket"],
                    "reason": row["routing_reason"],
                    "thesis_pillar": row["thesis_pillar"],
                },
                "word_count": int(row["word_count"] or 0),
                "availability": row["availability_status"],
                "homepage_excerpt": (row["excerpt"] or "")[:1600],
            }
            events = [("platform_discovered", row["classified_at"])]
            if row["availability_status"] in {"live", "cached_content"}:
                events.append(("website_live", row["classified_at"]))
            if int(row["word_count"] or 0) >= 150:
                events.append(("website_substantive", row["classified_at"]))
            fingerprint = content_hash([row["routing_bucket"], row["fit_score"], (row["description"] or "")[:300],
                                        row["availability_status"]])[:16]
            observations.append(Observation(
                provider=self.name, external_id=f"{domain}:{fingerprint}", domain=domain,
                original_url=row["final_url"] or f"https://{domain}", event_type="screened",
                event_at=row["classified_at"], discovered_at=row["classified_at"], confidence=0.7,
                company_name=clean_company_name(row["company_name"], domain), company_fields=fields,
                domain_events=events,
                payload={"routing_bucket": row["routing_bucket"], "routing_reason": row["routing_reason"],
                         "fit_score": row["fit_score"], "content_source": row["content_source"]},
                metadata={"source_pipeline": row["content_source"]},
            ))
        observations += certstream_observations(kept)
        observations += rdap_observations(kept)
        return observations, new_watermark

    @staticmethod
    def _retained(row: dict[str, Any], min_words: int, min_fit: int) -> bool:
        # Only what the screener judged worth a look. Its hard rejects (about
        # half of everything it sees) would otherwise each become a company
        # here to crawl, score and store. A workspace whose thesis differs
        # from the screener's can widen this, e.g. "priority,review,reject".
        buckets = {b.strip() for b in os.getenv("INTEL_BRIDGE_BUCKETS", "priority,review").split(",") if b.strip()}
        if row["routing_bucket"] not in buckets:
            return False
        if row["routing_bucket"] == "ghost":
            return False
        reason = str(row["routing_reason"] or "")
        if reason in EXCLUDED_REASONS or reason.startswith("inaccessible_http_"):
            return False
        if row["availability_status"] not in {"live", "cached_content"}:
            return False
        return int(row["word_count"] or 0) >= min_words or int(row["fit_score"] or 0) >= min_fit


def certstream_observations(domains: list[str]) -> list[Observation]:
    """First CertStream sighting for domains that became companies.

    ``pipeline.domains.first_seen`` is when *our listener* first saw the
    domain on a certificate — the "first observed CT event", which is not
    the certificate's issue date and not the registration date.
    """
    if not domains:
        return []
    rows: list[dict] = []
    try:
        conn = _pipeline_read_connection()
    except Exception:
        return []
    if conn is None:
        return []
    try:
        for chunk in _chunks(domains):
            placeholders = ",".join("?" for _ in chunk)
            rows += [dict(r) for r in conn.execute(
                f"SELECT domain,first_seen,seen_count,intake_score,intake_evidence FROM domains "
                f"WHERE domain IN ({placeholders})", tuple(chunk),
            ).fetchall()]
    except Exception:
        return []
    finally:
        conn.close()
    result = []
    for row in rows:
        result.append(Observation(
            provider="certstream", external_id=str(row["domain"]), domain=str(row["domain"]),
            event_type="ct_observed", event_at=str(row["first_seen"]), discovered_at=str(row["first_seen"]),
            confidence=0.9, create_company=False,
            domain_events=[("ct_observed", str(row["first_seen"]))],
            payload={"seen_count": row.get("seen_count"), "intake_score": row.get("intake_score"),
                     "intake_evidence": row.get("intake_evidence")},
        ))
    return result


def _pipeline_read_connection():
    from db_backend import connect_postgres, using_postgres

    if using_postgres("PIPELINE_DATABASE_URL"):
        conn = connect_postgres(read_only=True, env_var="PIPELINE_DATABASE_URL")
        # Read-only session: the SET is reverted by the rollback on close.
        conn.execute("SET search_path TO pipeline, public")
        return conn
    import sqlite3

    from common import QUEUE_DB

    if not Path(QUEUE_DB).exists():
        return None
    conn = sqlite3.connect(f"file:{QUEUE_DB}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _zone_read_connection():
    # Resolve the path at call time (``connect``'s default is bound at import),
    # so a redirected ZONE_UNIVERSE database is honoured.
    from zone_universe import database as zone_database

    return zone_database.connect(zone_database.DATABASE, read_only=True)


def rdap_observations(domains: list[str]) -> list[Observation]:
    """Registration dates the zone worker already looked up via RDAP."""
    if not domains:
        return []
    try:
        conn = _zone_read_connection()
    except Exception:
        return []
    rows: list[dict] = []
    try:
        for chunk in _chunks(domains):
            placeholders = ",".join("?" for _ in chunk)
            rows += [dict(r) for r in conn.execute(
                f"SELECT domain,registration_at,registrar,rdap_url,checked_at FROM domain_registration "
                f"WHERE lookup_status='ok' AND registration_at<>'' AND domain IN ({placeholders})", tuple(chunk),
            ).fetchall()]
    except Exception:
        return []
    finally:
        conn.close()
    return [
        Observation(
            provider="rdap", external_id=f"{row['domain']}:{row['registration_at']}", domain=row["domain"],
            original_url=row.get("rdap_url", ""), event_type="domain_registered", event_at=row["registration_at"],
            discovered_at=row.get("checked_at", ""), confidence=0.95, create_company=False,
            domain_events=[("domain_registered", row["registration_at"])],
            payload={"registrar": row.get("registrar", "")},
        )
        for row in rows
    ]


# ------------------------------------------------------------------ Form D

class FormDProvider:
    name = "sec_form_d"
    description = "SEC Form D offering notices screened for recent operating companies."
    required_env: tuple[str, ...] = ()

    def available(self) -> tuple[bool, str]:
        try:
            import classification_store

            conn = classification_store.connect_store(classification_store.CLASSIFICATION_DB, read_only=True)
            try:
                conn.execute("SELECT accession FROM form_d_filings LIMIT 1").fetchall()
            finally:
                conn.close()
            return True, ""
        except Exception as exc:
            return False, f"form_d_filings unavailable: {type(exc).__name__}"

    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]:
        import classification_store
        from form_d import startup_filing_facts, startup_filing_rejection

        moment, last = _split_watermark(watermark)
        conn = classification_store.connect_store(classification_store.CLASSIFICATION_DB, read_only=True)
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM form_d_filings WHERE (updated_at > ? OR (updated_at = ? AND accession > ?)) "
                "ORDER BY updated_at, accession LIMIT ?", (moment, moment, last, int(limit)),
            ).fetchall()]
        finally:
            conn.close()
        observations = []
        new_watermark = watermark
        for row in rows:
            new_watermark = f"{row['updated_at']}|{row['accession']}"
            if startup_filing_rejection(startup_filing_facts(row)):
                continue
            domain = normalize_domain(row.get("domain", ""))
            amount = int(row.get("amount_sold") or 0) or None
            fields: dict[str, Any] = {"facts": {"form_d_industry": row.get("industry", ""),
                                                "form_d_entity_type": row.get("entity_type", "")}}
            if str(row.get("issuer_year") or "")[:4].isdigit():
                fields["founded_on"] = str(row["issuer_year"])[:4]
            if amount:
                fields["facts"]["form_d_amount_usd"] = amount
            events = [("platform_discovered", row.get("created_at", ""))] if domain else []
            observations.append(Observation(
                provider=self.name, external_id=f"{row['accession']}:{domain}" if domain else str(row["accession"]),
                domain=domain, infer_domain=False,
                original_url=row.get("filing_url", ""), event_type="funding_disclosed",
                event_at=row.get("filing_date", ""), discovered_at=row.get("created_at", ""), confidence=0.95,
                company_name=row.get("company_name", ""), company_identifiers={"cik": str(row.get("cik", ""))},
                company_fields=fields, domain_events=events,
                funding={"round_type": "form_d", "amount_usd": amount,
                         "announced_on": row.get("first_sale_date") or row.get("filing_date", ""),
                         "investors": [], "institutional": False, "source_url": row.get("filing_url", "")},
                payload={"offering_amount": row.get("offering_amount"), "amount_sold": row.get("amount_sold"),
                         "investors": row.get("investors"), "exemption": row.get("exemption")},
            ))
        return observations, new_watermark


# ---------------------------------------------------------- CZDS deltas

class CZDSDeltaProvider:
    """Zone-file first appearances from the zone worker's daily deltas.

    The zone worker already diffs consecutive CZDS snapshots and writes the
    added domains to ``delta_added_path``. On Railway the zone worker applies
    them itself (``intel.zone_bridge``) because the files live on its volume;
    this provider covers a single-machine setup. Only domains the intel store
    already tracks are recorded: a daily .com delta is 100k+ names, almost
    none of them companies.
    """

    name = "czds_delta"
    description = "Daily CZDS zone-snapshot additions (zone_first_seen dates) for known domains."
    required_env: tuple[str, ...] = ()

    def __init__(self) -> None:
        self._conn = None
        self.results: list[dict] = []

    def bind(self, intel_conn) -> None:
        self._conn = intel_conn

    def available(self) -> tuple[bool, str]:
        try:
            conn = _zone_read_connection()
            try:
                conn.execute("SELECT tld FROM zone_daily_deltas LIMIT 1").fetchall()
            finally:
                conn.close()
            return True, ""
        except Exception as exc:
            return False, f"zone universe unavailable: {type(exc).__name__}"

    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]:
        conn = _zone_read_connection()
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT tld,snapshot_day,delta_added_path FROM zone_daily_deltas "
                "WHERE (snapshot_day || '|' || tld) > ? ORDER BY snapshot_day, tld LIMIT 5", (watermark,),
            ).fetchall()]
        finally:
            conn.close()
        # Same streaming pass the zone worker runs (gzip-aware, set lookup,
        # only matches written). Here it applies directly, so the provider
        # returns no observations of its own.
        from ..zone_bridge import record_zone_additions

        new_watermark = watermark
        self.results = []
        for row in rows:
            new_watermark = f"{row['snapshot_day']}|{row['tld']}"
            if self._conn is not None:
                self.results.append(record_zone_additions(
                    self._conn, tld=row["tld"], snapshot_day=row["snapshot_day"],
                    added_path=row.get("delta_added_path") or ""))
        observations: list[Observation] = []
        return observations, new_watermark


# --------------------------------------------------------- Founder Signals

class FounderSignalsProvider:
    name = "legacy_founder_signals"
    description = "The existing Founder Signals talent universe (people without companies stay rankable)."
    required_env: tuple[str, ...] = ()

    def available(self) -> tuple[bool, str]:
        try:
            import classification_store

            conn = classification_store.connect_store(classification_store.CLASSIFICATION_DB, read_only=True)
            try:
                conn.execute("SELECT candidate_id FROM founder_candidates LIMIT 1").fetchall()
            finally:
                conn.close()
            return True, ""
        except Exception as exc:
            return False, f"founder_candidates unavailable: {type(exc).__name__}"

    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]:
        import classification_store

        moment, last = _split_watermark(watermark)
        conn = classification_store.connect_store(classification_store.CLASSIFICATION_DB, read_only=True)
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM founder_candidates WHERE synthetic=? AND "
                "(updated_at > ? OR (updated_at = ? AND candidate_id > ?)) "
                "ORDER BY updated_at, candidate_id LIMIT ?", (False, moment, moment, last, int(limit)),
            ).fetchall()]
            verified = {}
            ids = [r["candidate_id"] for r in rows]
            for chunk in _chunks(ids):
                placeholders = ",".join("?" for _ in chunk)
                for ev in conn.execute(
                    f"SELECT candidate_id,provider,external_id,raw_json FROM founder_pedigree_evidence "
                    f"WHERE verification_status='verified' AND candidate_id IN ({placeholders})", tuple(chunk),
                ).fetchall():
                    verified.setdefault(ev["candidate_id"], []).append(dict(ev))
        finally:
            conn.close()
        observations = []
        new_watermark = watermark
        for row in rows:
            new_watermark = f"{row['updated_at']}|{row['candidate_id']}"
            identifiers = {"legacy_founder_candidate": row["candidate_id"]}
            if row.get("github_username"):
                identifiers["github"] = row["github_username"]
            if row.get("linkedin_url"):
                identifiers["linkedin"] = row["linkedin_url"]
            for ev in verified.get(row["candidate_id"], []):
                if ev["provider"] == "openalex" and ev["external_id"]:
                    identifiers["openalex"] = ev["external_id"]
                    orcid = (loads(ev["raw_json"], {}).get("ids") or {}).get("orcid", "")
                    if orcid:
                        identifiers["orcid"] = orcid
            employment = []
            if row.get("current_employer"):
                employment.append({"organization": row["current_employer"], "title": row.get("current_title", ""),
                                   "is_current": True, "verification": "self_reported"})
            for previous in loads(row.get("previous_employers_json"), []):
                name = previous if isinstance(previous, str) else (previous or {}).get("organization", "")
                if name:
                    employment.append({"organization": name, "is_current": False, "verification": "self_reported"})
            education = []
            if row.get("school"):
                education.append({"institution": row["school"], "degree": row.get("degree", ""),
                                  "end_year": str(row.get("graduation_year") or "") if row.get("graduation_year") else ""})
            headline = " · ".join(x for x in [row.get("current_title", ""), row.get("current_employer", "")] if x)
            fingerprint = content_hash([row.get("full_name"), headline, row.get("school"), row.get("github_username"),
                                        sorted(identifiers.items())])[:16]
            observations.append(Observation(
                provider=self.name, external_id=f"{row['candidate_id']}:{fingerprint}",
                event_type="person_observed", discovered_at=row.get("created_at", ""), confidence=0.6,
                create_company=False, provenance="independent",
                people=[PersonRef(
                    full_name=row["full_name"], identifiers=identifiers,
                    fields={"headline": headline, "location": row.get("geographic_location", "")},
                    employment=employment, education=education,
                )],
                payload={"analyst_status": row.get("analyst_status"), "talent_score": row.get("talent_score"),
                         "transition_score": row.get("founder_transition_score")},
            ))
        return observations, new_watermark


register_provider(LegacyScreeningProvider.name, LegacyScreeningProvider)
register_provider(FormDProvider.name, FormDProvider)
register_provider(CZDSDeltaProvider.name, CZDSDeltaProvider)
register_provider(FounderSignalsProvider.name, FounderSignalsProvider)
