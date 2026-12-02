"""Read models: rankings with a nested filter language, timelines, graph.

Filters are JSON trees compiled to parameterised SQL against a fixed field
whitelist, so user input never becomes SQL text::

    {"op": "and", "conditions": [
        {"field": "quality_score", "cmp": "gte", "value": 60},
        {"op": "or", "conditions": [
            {"field": "signal", "cmp": "eq", "value": "founded_company"},
            {"field": "employer", "cmp": "contains", "value": "DeepMind"}]},
        {"op": "not", "conditions": [{"field": "verdict", "cmp": "eq", "value": "not_investable"}]}]}

Workspace-scoped fields (verdict, evaluated, thesis_fit, eligibility,
collection) always join through the caller's ``workspace_id``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from . import entities, retention, signals
from .util import loads

MAX_PAGE = 200

# field -> (kind, sql-builder). Builders return (sql, params).
def _like(value: Any) -> str:
    text = str(value or "").replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%")
    return f"%{text.lower()}%"


def _cmp_sql(column: str, cmp: str, value: Any) -> tuple[str, list[Any]]:
    ops = {"eq": "=", "neq": "<>", "gte": ">=", "lte": "<=", "gt": ">", "lt": "<"}
    if cmp in ops:
        return f"{column} {ops[cmp]} ?", [value]
    if cmp == "contains":
        return f"LOWER({column}) LIKE ? ESCAPE '\\'", [_like(value)]
    if cmp == "in":
        values = list(value or [])
        if not values:
            return "1=0", []
        return f"{column} IN ({','.join('?' for _ in values)})", values
    if cmp == "exists":
        return f"({column} IS NOT NULL AND {column}<>'')", []
    if cmp == "missing":
        return f"({column} IS NULL OR {column}='')", []
    raise ValueError(f"Unsupported comparison {cmp}")


COMPANY_COLUMNS = {
    "name": "c.name", "domain": "c.primary_domain", "quality_score": "c.quality_score",
    "temperature_score": "c.temperature_score", "data_confidence": "c.data_confidence", "team_score": "c.team_score",
    "hq_country": "c.hq_country", "funding_stage": "c.funding_stage", "product_maturity": "c.product_maturity",
    "business_model": "c.business_model", "first_observed_at": "c.first_observed_at", "created_at": "c.created_at",
    "last_enriched_at": "c.last_enriched_at", "quality_state": "c.quality_state", "sector": "c.sectors_json",
    "data_completeness": "c.data_completeness",
}
PERSON_COLUMNS = {
    "name": "p.full_name", "quality_score": "p.quality_score", "temperature_score": "p.temperature_score",
    "data_confidence": "p.data_confidence", "location": "p.location", "headline": "p.headline",
    "created_at": "p.created_at", "first_observed_at": "p.first_observed_at", "quality_state": "p.quality_state",
    "data_completeness": "p.data_completeness", "linkedin_url": "p.linkedin_url",
}


def _leaf(entity_type: str, node: dict[str, Any], ctx: dict[str, Any]) -> tuple[str, list[Any]]:
    field, cmp, value = node.get("field"), node.get("cmp", "eq"), node.get("value")
    alias, pk = ("c", "company_id") if entity_type == "company" else ("p", "person_id")
    columns = COMPANY_COLUMNS if entity_type == "company" else PERSON_COLUMNS
    ws = ctx.get("workspace_id", "")
    if field in columns:
        return _cmp_sql(columns[field], cmp, value)
    if field == "text":
        cols = ("c.name", "c.primary_domain", "c.description") if entity_type == "company" else ("p.full_name", "p.headline", "p.biography")
        like = _like(value)
        return "(" + " OR ".join(f"LOWER({c}) LIKE ? ESCAPE '\\'" for c in cols) + ")", [like] * len(cols)
    if field == "signal":
        return (f"EXISTS (SELECT 1 FROM signals s WHERE s.entity_type=? AND s.entity_id={alias}.{pk} AND s.active=1 "
                f"AND s.signal_type=?)", [entity_type, value])
    if field == "signal_since":
        return (f"EXISTS (SELECT 1 FROM signals s WHERE s.entity_type=? AND s.entity_id={alias}.{pk} AND s.active=1 "
                f"AND s.event_at>=?)", [entity_type, value])
    if field == "discovery_source":
        observed = (f"EXISTS (SELECT 1 FROM discovery_observations o WHERE o.entity_type=? AND "
                    f"o.entity_id={alias}.{pk} AND o.provider=?)")
        if entity_type == "person":
            return (f"({observed} OR EXISTS (SELECT 1 FROM person_identifiers i "
                    "WHERE i.person_id=p.person_id AND i.source=?))", [entity_type, value, value])
        return observed, [entity_type, value]
    if field == "verdict":
        return (f"EXISTS (SELECT 1 FROM investor_evaluations e WHERE e.workspace_id=? AND e.entity_type=? AND "
                f"e.entity_id={alias}.{pk} AND e.verdict=?)", [ws, entity_type, value])
    if field == "evaluated":
        sql = (f"EXISTS (SELECT 1 FROM investor_evaluations e WHERE e.workspace_id=? AND e.entity_type=? AND "
               f"e.entity_id={alias}.{pk})")
        return (sql if value in (True, "true", 1, "1") else f"NOT {sql}"), [ws, entity_type]
    if field == "collection":
        return (f"EXISTS (SELECT 1 FROM collection_items ci JOIN collections cl ON cl.collection_id=ci.collection_id "
                f"WHERE cl.workspace_id=? AND ci.collection_id=? AND ci.entity_type=? AND ci.entity_id={alias}.{pk})",
                [ws, value, entity_type])
    if entity_type == "company" and field in {"thesis_fit", "eligibility", "composite"}:
        version_id = ctx.get("mandate_version_id")
        if not version_id:
            return "1=0", []
        column = {"thesis_fit": "me.thesis_fit", "eligibility": "me.eligibility", "composite": "me.composite"}[field]
        inner, params = _cmp_sql(column, cmp, value)
        return (f"EXISTS (SELECT 1 FROM mandate_evaluations me WHERE me.workspace_id=? AND me.mandate_id=? AND me.mandate_version_id=? AND "
                f"me.entity_type='company' AND me.entity_id=c.company_id AND me.is_latest=1 AND {inner})",
                [ws, ctx["mandate_id"], version_id, *params])
    if entity_type == "company" and field == "funding_status":
        sql = "EXISTS (SELECT 1 FROM funding_events f WHERE f.company_id=c.company_id)"
        return (sql if value == "funded" else f"NOT {sql}"), []
    if entity_type == "person":
        if field == "institution":
            return ("EXISTS (SELECT 1 FROM education_history ed WHERE ed.person_id=p.person_id AND "
                    "LOWER(ed.institution) LIKE ? ESCAPE '\\')", [_like(value)])
        if field == "employer":
            return ("EXISTS (SELECT 1 FROM employment_history em WHERE em.person_id=p.person_id AND "
                    "LOWER(em.organization) LIKE ? ESCAPE '\\')", [_like(value)])
        if field == "enrichment_status":
            return "EXISTS (SELECT 1 FROM person_enrichment pe WHERE pe.person_id=p.person_id AND pe.state=?)", [value]
        if field == "has_company":
            sql = "EXISTS (SELECT 1 FROM company_people cp WHERE cp.person_id=p.person_id)"
            return (sql if value in (True, "true", 1, "1") else f"NOT {sql}"), []
        if field == "company":
            return ("EXISTS (SELECT 1 FROM company_people cp JOIN companies cc ON cc.company_id=cp.company_id WHERE "
                    "cp.person_id=p.person_id AND (LOWER(cc.name) LIKE ? ESCAPE '\\' OR LOWER(cc.primary_domain) LIKE ? ESCAPE '\\'))",
                    [_like(value), _like(value)])
        if field == "role":
            return "EXISTS (SELECT 1 FROM company_people cp WHERE cp.person_id=p.person_id AND cp.relationship_type=?)", [value]
    raise ValueError(f"Unknown filter field {field!r} for {entity_type}")


def compile_filter(entity_type: str, node: dict[str, Any] | None, ctx: dict[str, Any], depth: int = 0) -> tuple[str, list[Any]]:
    if not node:
        return "1=1", []
    if depth > 6:
        raise ValueError("Filter nested too deeply")
    op = node.get("op")
    if op in {"and", "or"}:
        parts = [compile_filter(entity_type, child, ctx, depth + 1) for child in node.get("conditions", [])]
        if not parts:
            return "1=1", []
        joiner = " AND " if op == "and" else " OR "
        return "(" + joiner.join(p[0] for p in parts) + ")", [x for p in parts for x in p[1]]
    if op == "not":
        inner = compile_filter(entity_type, {"op": "and", "conditions": node.get("conditions", [])}, ctx, depth + 1)
        return f"NOT {inner[0]}", inner[1]
    return _leaf(entity_type, node, ctx)


COMPANY_SORTS = {
    "quality": "c.quality_score", "temperature": "c.temperature_score", "confidence": "c.data_confidence",
    "team": "c.team_score", "discovered": "c.first_observed_at", "added": "c.created_at", "enriched": "c.last_enriched_at",
    "name": "c.name", "stage": "c.funding_stage",
}
PERSON_SORTS = {
    "quality": "p.quality_score", "temperature": "p.temperature_score", "confidence": "p.data_confidence",
    "added": "p.created_at", "discovered": "p.first_observed_at", "name": "p.full_name",
}


def _order(column: str, direction: str) -> str:
    direction = "ASC" if direction == "asc" else "DESC"
    # NULLs (not scored) always last, in either direction.
    return f"CASE WHEN {column} IS NULL THEN 1 ELSE 0 END, {column} {direction}"


def _rank_version(conn, workspace_id: str, mandate_id: str) -> str:
    if not mandate_id:
        return ""
    row = conn.execute(
        "SELECT v.mandate_version_id FROM mandates m JOIN mandate_versions v "
        "ON v.mandate_id=m.mandate_id AND v.version=m.current_version "
        "WHERE m.workspace_id=? AND m.mandate_id=? AND m.active=1 AND m.archived=0",
        (workspace_id, mandate_id),
    ).fetchone()
    return row["mandate_version_id"] if row else ""


def _first_by_entity(conn, *, ids, entity, columns, tables, where, order, params=()):
    """Fetch one related row per page entity. SQL fragments are fixed by callers."""
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM (SELECT {entity} AS lookup_id, {columns}, "
        f"ROW_NUMBER() OVER (PARTITION BY {entity} ORDER BY {order}) AS lookup_rank "
        f"FROM {tables} WHERE {entity} IN ({placeholders}) AND {where}) ranked WHERE lookup_rank=1",
        (*ids, *params),
    )
    result = {}
    for row in rows:
        item = dict(row)
        lookup_id = item.pop("lookup_id")
        item.pop("lookup_rank")
        result[lookup_id] = item
    return result


def _page_verdicts(conn, ids, workspace_id, entity_type):
    return _first_by_entity(
        conn, ids=ids, entity="entity_id", columns="verdict", tables="investor_evaluations",
        where="workspace_id=? AND entity_type=?", order="updated_at DESC, evaluation_id",
        params=(workspace_id, entity_type),
    )


def rank_companies(conn, *, workspace_id: str, filters: dict | None = None, sort: str = "quality",
                   direction: str = "desc", mandate_id: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    version_id = _rank_version(conn, workspace_id, mandate_id)
    ctx = {"workspace_id": workspace_id, "mandate_id": mandate_id, "mandate_version_id": version_id}
    where, params = compile_filter("company", filters, ctx)
    limit = max(1, min(MAX_PAGE, int(limit)))
    join = ""
    join_params: list[Any] = []
    select_extra = ", NULL AS thesis_fit, NULL AS eligibility, NULL AS composite"
    if version_id:
        join = ("LEFT JOIN mandate_evaluations me ON me.entity_type='company' AND me.entity_id=c.company_id AND "
                "me.mandate_id=? AND me.mandate_version_id=? AND me.workspace_id=? AND me.is_latest=1")
        join_params = [mandate_id, version_id, workspace_id]
        select_extra = ", me.thesis_fit, me.eligibility, me.composite"
    if sort in {"thesis_fit", "composite"} and version_id:
        order = ("CASE me.eligibility WHEN 'eligible' THEN 0 WHEN 'needs_more_information' THEN 1 "
                 f"WHEN 'ineligible' THEN 2 ELSE 3 END, {_order(f'me.{sort}', direction)}")
    else:
        order = _order(COMPANY_SORTS.get(sort, "c.quality_score"), direction)
    total = conn.execute(f"SELECT count(*) AS n FROM companies c WHERE c.status='active' AND {where}",
                         params).fetchone()["n"]
    rows = conn.execute(
        f"SELECT c.company_id, c.name, c.primary_domain, SUBSTR(c.description, 1, 280) AS description, c.hq_city, "
        f"c.quality_score, c.quality_state, c.temperature_score, "
        f"c.temperature_state, c.team_score, c.data_confidence, c.sector, c.sectors_json, c.hq_country, c.funding_stage, "
        f"c.product_maturity, c.first_observed_at, c.last_enriched_at, c.created_at{select_extra} FROM companies c {join} "
        f"WHERE c.status='active' AND {where} ORDER BY {order}, c.company_id LIMIT ? OFFSET ?",
        (*join_params, *params, limit, int(offset))).fetchall()
    if not rows:
        return {"total": int(total), "limit": limit, "offset": int(offset), "rows": []}
    ids = [row["company_id"] for row in rows]
    placeholders = ",".join("?" for _ in ids)
    sources = defaultdict(list)
    for source in conn.execute(
        "SELECT DISTINCT entity_id, provider FROM discovery_observations WHERE entity_type='company' "
        f"AND entity_id IN ({placeholders}) ORDER BY entity_id, provider", ids,
    ):
        sources[source["entity_id"]].append(source["provider"])
    verdicts = _page_verdicts(conn, ids, workspace_id, "company")
    items = []
    for row in rows:
        item = dict(row)
        item["sectors"] = loads(item.pop("sectors_json"), [])
        company_id = item["company_id"]
        item["discovery_sources"] = sources[company_id]
        item["evaluation_status"] = verdicts.get(company_id, {}).get("verdict", "")
        items.append(item)
    return {"total": int(total), "limit": limit, "offset": int(offset), "rows": items}


def rank_people(conn, *, workspace_id: str, filters: dict | None = None, sort: str = "quality", direction: str = "desc",
                mandate_id: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    version_id = _rank_version(conn, workspace_id, mandate_id)
    ctx = {"workspace_id": workspace_id, "mandate_version_id": version_id}
    where, params = compile_filter("person", filters, ctx)
    limit = max(1, min(MAX_PAGE, int(limit)))
    order = _order(PERSON_SORTS.get(sort, "p.quality_score"), direction)
    if sort == "thesis_fit" and version_id:
        order = ("CASE WHEN tf.fit IS NULL THEN 1 ELSE 0 END, tf.fit " + ("ASC" if direction == "asc" else "DESC"))
    elif sort == "recent_activity":
        order = "CASE WHEN la.latest IS NULL THEN 1 ELSE 0 END, la.latest DESC"
    total = conn.execute(f"SELECT count(*) AS n FROM people p WHERE p.status='active' AND {where}", params).fetchone()["n"]
    latest_sql = ("SELECT entity_id, MAX(CASE WHEN event_at<>'' THEN event_at ELSE detected_at END) AS latest FROM signals "
                  "WHERE entity_type='person' AND active=1 AND category='founder_temperature'")
    # Aggregating every founder's signals is only needed to sort by them; for
    # display, the page's own rows are looked up afterwards.
    by_activity = sort == "recent_activity"
    rows = conn.execute(
        f"SELECT p.person_id, p.full_name, p.headline, p.location, p.linkedin_url, p.quality_score, p.quality_state, "
        f"p.temperature_score, p.temperature_state, p.data_confidence, p.data_completeness, p.created_at, "
        f"tf.fit AS thesis_fit{', la.latest AS latest_signal_at' if by_activity else ''} FROM people p "
        f"LEFT JOIN (SELECT cp.person_id, MAX(me.thesis_fit) AS fit FROM company_people cp JOIN mandate_evaluations me "
        f"ON me.entity_type='company' AND me.entity_id=cp.company_id AND me.mandate_id=? AND me.mandate_version_id=? AND me.workspace_id=? AND "
        f"me.is_latest=1 AND me.eligibility<>'ineligible' GROUP BY cp.person_id) tf ON tf.person_id=p.person_id "
        + (f"LEFT JOIN ({latest_sql} GROUP BY entity_id) la ON la.entity_id=p.person_id " if by_activity else "")
        + f"WHERE p.status='active' AND {where} ORDER BY {order}, p.person_id LIMIT ? OFFSET ?",
        (mandate_id, version_id, workspace_id, *params, limit, int(offset))).fetchall()
    if not rows:
        return {"total": int(total), "limit": limit, "offset": int(offset), "rows": []}
    ids = [row["person_id"] for row in rows]
    latest: dict[str, str] = {}
    if not by_activity:
        marks = ",".join("?" for _ in ids)
        latest = {r["entity_id"]: r["latest"] for r in conn.execute(
            f"{latest_sql} AND entity_id IN ({marks}) GROUP BY entity_id", ids)}
    companies = _first_by_entity(
        conn, ids=ids, entity="cp.person_id",
        columns="c.company_id, c.name, c.primary_domain, cp.relationship_type, cp.title",
        tables="company_people cp JOIN companies c ON c.company_id=cp.company_id",
        where="c.status='active'", order="cp.confidence DESC, cp.rel_id",
    )
    positions = _first_by_entity(
        conn, ids=ids, entity="person_id", columns="organization, title", tables="employment_history",
        where="is_current=1", order="start_date DESC, employment_id",
    )
    top_signals = _first_by_entity(
        conn, ids=ids, entity="entity_id", columns="signal_type, explanation, event_at, detected_at", tables="signals",
        where="entity_type='person' AND active=1 AND scoring=1",
        order="CASE WHEN category='founder_temperature' THEN 0 ELSE 1 END, "
              "CASE WHEN event_at<>'' THEN event_at ELSE detected_at END DESC, signal_id",
    )
    enrichment = _first_by_entity(
        conn, ids=ids, entity="person_id", columns="state", tables="person_enrichment",
        where="1=1", order="updated_at DESC, provider",
    )
    verdicts = _page_verdicts(conn, ids, workspace_id, "person")
    sources = _first_by_entity(
        conn, ids=ids, entity="entity_id", columns="provider", tables="discovery_observations",
        where="entity_type='person'", order="discovered_at, observation_id",
    )
    missing_sources = [person_id for person_id in ids if person_id not in sources]
    if missing_sources:
        sources.update(_first_by_entity(
            conn, ids=missing_sources, entity="person_id", columns="source AS provider", tables="person_identifiers",
            where="1=1", order="created_at, scheme, value",
        ))
    items = []
    for row in rows:
        item = dict(row)
        person_id = item["person_id"]
        if not by_activity:
            item["latest_signal_at"] = latest.get(person_id)
        item["company"] = companies.get(person_id)
        item["current_position"] = positions.get(person_id)
        item["top_signal"] = top_signals.get(person_id)
        item["enrichment_state"] = enrichment.get(person_id, {}).get("state", "not_requested")
        item["evaluation_status"] = verdicts.get(person_id, {}).get("verdict", "")
        item["discovery_source"] = sources.get(person_id, {}).get("provider", "")
        items.append(item)
    return {"total": int(total), "limit": limit, "offset": int(offset), "rows": items}


def watched_founder_alerts(conn, workspace_id: str, *, since: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "WITH watched AS ("
        "SELECT ci.entity_id AS person_id, MIN(ci.added_at) AS followed_at FROM collection_items ci "
        "JOIN collections c ON c.collection_id=ci.collection_id "
        "WHERE c.workspace_id=? AND ci.entity_type='person' GROUP BY ci.entity_id), "
        "career AS (SELECT e.*, ROW_NUMBER() OVER (PARTITION BY e.person_id, e.to_snapshot_id "
        "ORDER BY CASE e.event_type WHEN 'entered_stealth' THEN 0 WHEN 'founded_company' THEN 1 ELSE 2 END, "
        "e.event_id) AS priority FROM watched w JOIN career_events e ON e.person_id=w.person_id "
        "WHERE e.from_snapshot_id<>'' AND e.to_snapshot_id<>'' AND e.detected_at>=w.followed_at "
        "AND e.detected_at>=? AND e.event_type IN ('founded_company','became_founder','entered_stealth')), "
        "alerts AS ("
        "SELECT event_id AS alert_id, person_id, event_type, detected_at, event_at, '' AS company_id, detail_json "
        "FROM career WHERE priority=1 "
        "UNION ALL SELECT cp.rel_id, cp.person_id, 'company_founder_link', cp.created_at, cp.start_date, "
        "cp.company_id, '{}' FROM watched w JOIN company_people cp ON cp.person_id=w.person_id "
        "WHERE cp.created_at>=w.followed_at AND cp.created_at>=? AND cp.source_url<>'' AND cp.is_current=1 "
        "AND cp.verification IN ('verified','extracted') AND cp.relationship_type IN ('founder','co_founder') "
        "UNION ALL SELECT o.observation_id, o.entity_id, 'declared_stealth', o.created_at, o.event_at, '', '{}' "
        "FROM watched w JOIN discovery_observations o ON o.entity_id=w.person_id AND o.entity_type='person' "
        "WHERE o.created_at>=w.followed_at AND o.created_at>=? AND o.event_type='declared_stealth' AND o.status='processed') "
        "SELECT a.*, p.full_name, c.name AS company_name, c.primary_domain AS company_domain "
        "FROM alerts a JOIN people p ON p.person_id=a.person_id AND p.status='active' "
        "LEFT JOIN companies c ON c.company_id=a.company_id AND c.status='active' "
        "WHERE a.company_id='' OR c.company_id IS NOT NULL "
        "ORDER BY a.detected_at DESC, a.alert_id LIMIT ?",
        (workspace_id, since, since, since, int(limit)),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["detail"] = loads(item.pop("detail_json"), {})
        items.append(item)
    return items


# ------------------------------------------------------------ entity detail

def company_detail(conn, company_id: str) -> dict[str, Any]:
    company = entities.get_company(conn, company_id)
    if not company:
        raise LookupError("Company not found")
    licensed = (company.get("facts") or {}).get("crunchbase_funding") or {}
    company["funding_stage"] = company["funding_stage"] or licensed.get("funding_stage", "")
    if company["total_raised_usd"] is None:
        company["total_raised_usd"] = licensed.get("total_raised_usd")
    company["domains"] = [dict(r) for r in conn.execute("SELECT * FROM domains WHERE company_id=?", (company_id,))]
    company["identifiers"] = [dict(r) for r in conn.execute(
        "SELECT scheme, value, source FROM company_identifiers WHERE company_id=?", (company_id,))]
    company["team"] = entities.team_for_company(conn, company_id)
    company["funding"] = []
    for row in conn.execute(
        "SELECT f.*,o.payload_json FROM funding_events f LEFT JOIN discovery_observations o ON o.observation_id=f.observation_id "
        "WHERE f.company_id=? ORDER BY f.announced_on DESC", (company_id,),
    ):
        funding = dict(row)
        payload = loads(funding.pop("payload_json"), {})
        if funding["source"] == "sec_form_d":
            funding["offering_amount_usd"] = payload.get("offering_amount") or None
        company["funding"].append(funding)
    if company["total_raised_usd"] is None:
        company["total_raised_usd"] = entities.total_raised_from_rounds(company["funding"])
    company["retention"] = retention.schedule(conn, company)
    company["observations"] = [{**dict(r), "payload": loads(r["payload_json"], {})} for r in conn.execute(
        "SELECT observation_id, provider, external_id, event_type, event_at, discovered_at, original_url, confidence, "
        "payload_json FROM discovery_observations WHERE entity_type='company' AND entity_id=? ORDER BY discovered_at",
        (company_id,))]
    for obs in company["observations"]:
        obs.pop("payload_json", None)
    company["crawls"] = [dict(r) for r in conn.execute(
        "SELECT * FROM website_crawls WHERE company_id=? ORDER BY created_at DESC LIMIT 20", (company_id,))]
    company["pages"] = [dict(r) for r in conn.execute(
        "SELECT url, page_kind, title, description, fetched_at FROM website_snapshots WHERE company_id=? "
        "ORDER BY fetched_at DESC LIMIT 30", (company_id,))]
    company["signals"] = signals.list_signals(conn, "company", company_id)
    return company


def person_detail(conn, person_id: str) -> dict[str, Any]:
    person = entities.get_person(conn, person_id)
    if not person:
        raise LookupError("Person not found")
    person["employment"] = [dict(r) for r in conn.execute(
        "SELECT * FROM employment_history WHERE person_id=? ORDER BY is_current DESC, start_date DESC", (person_id,))]
    person["education"] = [dict(r) for r in conn.execute(
        "SELECT * FROM education_history WHERE person_id=? ORDER BY end_year DESC", (person_id,))]
    person["publications"] = [dict(r) for r in conn.execute("SELECT * FROM publications WHERE person_id=?", (person_id,))]
    person["achievements"] = [dict(r) for r in conn.execute("SELECT * FROM achievements WHERE person_id=?", (person_id,))]
    person["companies"] = entities.companies_for_person(conn, person_id)
    person["enrichment"] = [dict(r) for r in conn.execute(
        "SELECT * FROM person_enrichment WHERE person_id=?", (person_id,))]
    person["extractions"] = [dict(r) for r in conn.execute(
        "SELECT full_name, title, role, role_confidence, linkedin_url, linkedin_association, source_url, method, "
        "evidence, extracted_at FROM person_extractions WHERE person_id=? ORDER BY extracted_at DESC LIMIT 20", (person_id,))]
    person["career_events"] = [{**dict(r), "detail": loads(r["detail_json"], {})} for r in conn.execute(
        "SELECT event_id, event_type, event_at, detected_at, detail_json FROM career_events WHERE person_id=? "
        "ORDER BY detected_at DESC", (person_id,))]
    for event in person["career_events"]:
        event.pop("detail_json", None)
    person["observations"] = [dict(r) for r in conn.execute(
        "SELECT observation_id,provider,event_type,event_at,discovered_at,original_url FROM discovery_observations "
        "WHERE entity_type='person' AND entity_id=? ORDER BY discovered_at DESC LIMIT 30", (person_id,),
    )]
    person["signals"] = signals.list_signals(conn, "person", person_id)
    return person


def _funding_label(row) -> str:
    """'Funding: Series A · $3,500,000' rather than 'Funding: series_a 3500000'."""
    if row["source"] == "sec_form_d":
        kind = "SEC Form D offering notice"
    else:
        words = " ".join(w.upper() if len(w) == 1 else w for w in str(row["round_type"] or "round").replace("_", " ").split())
        kind = words[:1].upper() + words[1:]
    amount = row["amount_usd"]
    return f"Funding: {kind}" if amount is None else f"Funding: {kind} · ${int(amount):,}"


def timeline(conn, entity_type: str, entity_id: str, *, workspace_id: str = "") -> list[dict[str, Any]]:
    """Unified chronology. ``event_at`` = when it happened (may be unknown);
    ``observed_at`` = when this platform learned of it."""
    items: list[dict[str, Any]] = []

    def add(kind: str, label: str, event_at: str, observed_at: str, source: str, **extra: Any) -> None:
        items.append({"kind": kind, "label": label, "event_at": event_at or "", "observed_at": observed_at or "",
                      "source": source, **extra})

    if entity_type == "person":
        for row in conn.execute("SELECT * FROM career_events WHERE person_id=?", (entity_id,)):
            detail = loads(row["detail_json"], {})
            add("career", f"{row['event_type'].replace('_', ' ')}: {detail.get('organization') or detail.get('to') or detail.get('title', '')}",
                row["event_at"], row["detected_at"], "enrichment")
        for row in conn.execute("SELECT * FROM person_snapshots WHERE person_id=?", (entity_id,)):
            add("enrichment", f"Profile snapshot ({row['provider']})", "", row["observed_at"], row["provider"])
        company_ids = [r["company_id"] for r in conn.execute("SELECT company_id FROM company_people WHERE person_id=?", (entity_id,))]
    else:
        company_ids = [entity_id]
        for row in conn.execute("SELECT * FROM website_crawls WHERE company_id=?", (entity_id,)):
            add("website", f"Website crawl ({row['reason']}): {row['pages_fetched']} pages, {row['people_found']} people",
                "", row["created_at"], "website_crawler")
    for company_id in company_ids:
        domain_rows = conn.execute("SELECT domain FROM domains WHERE company_id=?", (company_id,)).fetchall()
        for d in domain_rows:
            for row in conn.execute("SELECT * FROM domain_events WHERE domain=?", (d["domain"],)):
                add("domain", f"{row['event_type'].replace('_', ' ')} · {row['domain']}", row["event_at"], row["observed_at"],
                    row["source_provider"])
        for row in conn.execute("SELECT * FROM funding_events WHERE company_id=?", (company_id,)):
            add("funding", _funding_label(row), row["announced_on"], row["created_at"], row["source"])
    for s in conn.execute("SELECT * FROM signals WHERE entity_type=? AND entity_id=?", (entity_type, entity_id)):
        add("signal", s["explanation"] or s["signal_type"], s["event_at"], s["detected_at"], s["source"],
            signal_type=s["signal_type"], active=bool(s["active"]))
    if workspace_id:
        for row in conn.execute(
            "SELECT e.status, e.at, e.note FROM outreach_events e JOIN outreach_records o ON o.outreach_id=e.outreach_id "
            "WHERE o.workspace_id=? AND o.entity_type=? AND o.entity_id=?", (workspace_id, entity_type, entity_id)):
            add("investor", f"Outreach {row['status'].replace('_', ' ')}", row["at"], row["at"], "workspace")
        for row in conn.execute(
            "SELECT verdict, created_at FROM investor_evaluations WHERE workspace_id=? AND entity_type=? AND entity_id=?",
            (workspace_id, entity_type, entity_id)):
            add("investor", f"Evaluation: {row['verdict'].replace('_', ' ')}", row["created_at"], row["created_at"], "workspace")
    items.sort(key=lambda i: (i["event_at"] or i["observed_at"]), reverse=True)
    return items


def graph(conn, entity_type: str, entity_id: str, *, depth: int = 1) -> dict[str, Any]:
    """Relationship graph from the relational store (no graph DB needed)."""
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    def node(key: str, kind: str, label: str, **extra: Any) -> str:
        nodes.setdefault(key, {"id": key, "kind": kind, "label": label, **extra})
        return key

    def expand_person(pid: str, level: int) -> None:
        person = conn.execute("SELECT full_name FROM people WHERE person_id=?", (pid,)).fetchone()
        if not person:
            return
        me = node(f"person:{pid}", "person", person["full_name"], entity_id=pid)
        for row in conn.execute("SELECT DISTINCT organization FROM employment_history WHERE person_id=?", (pid,)):
            edges.append({"from": me, "to": node(f"org:{row['organization'].lower()}", "employer", row["organization"]),
                          "type": "worked_at"})
        for row in conn.execute("SELECT DISTINCT institution FROM education_history WHERE person_id=?", (pid,)):
            edges.append({"from": me, "to": node(f"edu:{row['institution'].lower()}", "university", row["institution"]),
                          "type": "studied_at"})
        for row in conn.execute(
            "SELECT cp.company_id, cp.relationship_type, c.name FROM company_people cp JOIN companies c ON "
            "c.company_id=cp.company_id WHERE cp.person_id=?", (pid,)):
            edges.append({"from": me, "to": node(f"company:{row['company_id']}", "company", row["name"], entity_id=row["company_id"]),
                          "type": row["relationship_type"]})
            if level < depth:
                expand_company(row["company_id"], level + 1)

    def expand_company(cid: str, level: int) -> None:
        company = conn.execute("SELECT name FROM companies WHERE company_id=?", (cid,)).fetchone()
        if not company:
            return
        me = node(f"company:{cid}", "company", company["name"], entity_id=cid)
        for row in conn.execute(
            "SELECT cp.person_id, cp.relationship_type, p.full_name FROM company_people cp JOIN people p ON "
            "p.person_id=cp.person_id WHERE cp.company_id=?", (cid,)):
            kind = "advisor" if row["relationship_type"] == "advisor" else "investor" if row["relationship_type"] == "investor" else "person"
            target = node(f"person:{row['person_id']}", kind, row["full_name"], entity_id=row["person_id"])
            edges.append({"from": target, "to": me, "type": row["relationship_type"]})
            if level < depth and f"person:{row['person_id']}" != f"person:{entity_id}":
                expand_person(row["person_id"], level + 1)
        for row in conn.execute("SELECT investors_json FROM funding_events WHERE company_id=?", (cid,)):
            for investor in loads(row["investors_json"], []):
                edges.append({"from": node(f"investor:{str(investor).lower()}", "investor", str(investor)), "to": me,
                              "type": "invested_in"})

    if entity_type == "person":
        expand_person(entity_id, 0)
    else:
        expand_company(entity_id, 0)
    unique_edges = list({(e["from"], e["to"], e["type"]): e for e in edges}.values())
    return {"nodes": list(nodes.values()), "edges": unique_edges}
