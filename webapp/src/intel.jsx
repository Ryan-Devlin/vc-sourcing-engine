// Investor-facing pages over /api/intel. The shell (shell.jsx) owns the
// header, navigation, routing, sign-in and branding; this module owns the
// pages and the API helpers they share. Presentation primitives come from
// ui.jsx and styles from theme.css (plus a few layout rules in
// pages-intel.css).
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUpRight, Building2, Check, ChevronLeft, ChevronRight, Copy, Download, ExternalLink, Eye, FolderPlus, LayoutGrid,
  Play, Plus, Radar, RefreshCw, Rows3, Save, Send, SlidersHorizontal, Upload, UserRound, X,
} from "lucide-react";
import { DEFAULT_BRANDING, monogram } from "./brand";
import {
  Avatar, Badge, Eligibility, Empty, Field, KV, Loading, Modal, Notice, PageHead, Pager, Panel, RoleTag, Score, ScoreBar,
  Segmented, Stat, Tabs, Toast, download, fmtDate, fmtDateTime, fmtNum, humanize, money, pct, relativeDate, useAction,
} from "./ui";
import "./pages-intel.css";

/* ------------------------------------------------------------ api helpers */

let workspaceHeader = "";
try {
  workspaceHeader = localStorage.getItem("intelWorkspace") || "";
} catch {
  workspaceHeader = "";
}

/** Admins act in another workspace by slug; members ignore this server-side. */
export function setWorkspace(slug) {
  workspaceHeader = slug || "";
  try {
    if (slug) localStorage.setItem("intelWorkspace", slug);
    else localStorage.removeItem("intelWorkspace");
  } catch {
    /* storage unavailable: lasts for this tab only */
  }
}
export const currentWorkspace = () => workspaceHeader;

export async function call(path, { method = "GET", body, form } = {}) {
  const headers = { Accept: "application/json" };
  if (workspaceHeader) headers["X-Intel-Workspace"] = workspaceHeader;
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const res = await fetch(path, { method, headers, body: payload, credentials: "same-origin" });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    const detail = data?.detail;
    const message = typeof detail === "string"
      ? detail
      : Array.isArray(detail)
        ? detail.map((d) => `${(d.loc || []).slice(1).join(".")} ${d.msg || ""}`.trim()).join("; ")
        : text || `Request failed (${res.status})`;
    const error = new Error(message);
    error.status = res.status;
    throw error;
  }
  return data;
}

function useIntel(path, deps = []) {
  const [state, set] = useState({ data: null, error: "", loading: Boolean(path) });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) {
      set({ data: null, error: "", loading: false });
      return undefined;
    }
    let live = true;
    set((s) => ({ ...s, loading: true, error: "" }));
    call(path)
      .then((data) => live && set({ data, error: "", loading: false }))
      .catch((e) => live && set((s) => ({ data: s.data, error: e.message, loading: false })));
    return () => {
      live = false;
    };
  }, [path, tick, ...deps]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

function usePost(path, body, deps = []) {
  const key = JSON.stringify(body);
  const [state, set] = useState({ data: null, error: "", loading: true });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    set((s) => ({ ...s, loading: true, error: "" }));
    call(path, { method: "POST", body })
      .then((data) => live && set({ data, error: "", loading: false }))
      .catch((e) => live && set((s) => ({ data: s.data, error: e.message, loading: false })));
    return () => {
      live = false;
    };
  }, [path, key, tick, ...deps]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

// Flat routes owned by shell.jsx. "review/<type>/<id>" lives under Prospects.
const go = (sub) => {
  const path = !sub || sub === "overview" ? "" : sub.startsWith("review/") ? `prospects/${sub.slice(7)}` : sub === "research" ? "sources" : sub;
  location.hash = path;
};

/* ---------------------------------------------------------------- helpers */

const has = (v) => v !== null && v !== undefined && v !== "";
const fmtStamp = fmtDateTime;
const usd = (v) => `$${Number(v || 0).toFixed(2)}`;
const stop = (e) => e.stopPropagation();
const EXT = { target: "_blank", rel: "noreferrer" };
const entityPath = (type, id) => `${type === "company" ? "companies" : "founders"}/${id}`;
const reviewPath = (type, id) => `prospects/${type}/${id}`;
const canDo = (member, permission) => !member || (member.permissions || []).includes(permission);

/** "2019", "2019-03" or a full date, shown at the precision it was recorded. */
function fmtMonth(value) {
  const text = String(value || "");
  if (!text) return "";
  if (/^\d{4}$/.test(text)) return text;
  const m = /^(\d{4})-(\d{2})$/.exec(text);
  if (m) return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, 1)).toLocaleDateString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
  return fmtDate(text);
}

function parseList(value) {
  if (Array.isArray(value)) return value;
  try {
    const parsed = JSON.parse(value || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function readStore(kind, key, fallback) {
  try {
    const value = window[`${kind}Storage`].getItem(key);
    return value === null ? fallback : JSON.parse(value);
  } catch {
    return fallback;
  }
}
function writeStore(kind, key, value) {
  try {
    window[`${kind}Storage`].setItem(key, JSON.stringify(value));
  } catch {
    /* storage unavailable: the preference lasts for this page only */
  }
}

const VERIFICATION_TONE = { verified: "ok", conflicting: "bad", inferred: "warn" };
const CONTRIB_TONE = {
  confirmed_positive: "ok", confirmed_negative: "muted", unknown: "warn", not_enriched: "warn", conflicting: "bad",
  correlated: "muted", excluded: "muted",
};
const JOB_TONE = { succeeded: "ok", dead: "bad", failed: "warn", running: "", queued: "muted", cancelled: "muted" };
const OUTREACH_TONE = {
  drafted: "muted", copied: "muted", profile_opened: "muted", sent: "", replied: "ok", meeting_booked: "ok",
  follow_up_required: "warn", closed: "muted",
};
const enrichTone = (state) => {
  const s = String(state || "");
  if (s === "failed") return "bad";
  return s.includes("enriched") && !s.startsWith("not") ? "ok" : "muted";
};

// Signal labels come from the registry; one request per page load.
let registryRequest = null;
function useSignalLabels() {
  const [labels, setLabels] = useState({});
  useEffect(() => {
    let live = true;
    registryRequest = registryRequest || call("/api/intel/signal-registry")
      .then((r) => Object.fromEntries((r?.rows || []).map((x) => [x.signal_type, x.label])))
      .catch(() => {
        registryRequest = null;
        return {};
      });
    registryRequest.then((map) => live && setLabels(map));
    return () => {
      live = false;
    };
  }, []);
  return (type) => labels[type] || humanize(type);
}

/** Render a request's data, or its loading / error state, inside a panel. */
function Loaded({ state, lines = 3, children }) {
  if (state.error && !state.data) return <div className="panel-body"><Notice tone="error">{state.error}</Notice></div>;
  if (!state.data) return state.loading ? <Loading lines={lines} /> : null;
  return children(state.data);
}

const Quiet = ({ children }) => <p className="panel-body quiet">{children}</p>;

/** A button that opens a file picker (keyboard reachable, unlike a label). */
function FileButton({ accept, onFile, children, disabled, className = "button" }) {
  const ref = useRef(null);
  return (
    <>
      <button type="button" className={className} disabled={disabled} onClick={() => ref.current?.click()}>{children}</button>
      <input ref={ref} type="file" accept={accept} hidden onChange={(e) => {
        const file = e.target.files?.[0];
        e.target.value = "";
        if (file) onFile(file);
      }} />
    </>
  );
}

/** One row of a compact list: a link, a button, or (with neither) plain text. */
function MiniRow({ href, external = false, onClick, avatar, title, sub, right, active = false }) {
  const className = `mini-row${avatar ? "" : " no-avatar"}${active ? " active" : ""}${href || onClick ? "" : " static"}`;
  const inner = (
    <>
      {avatar}
      <span className="mini-text"><strong>{title}</strong>{sub && <span className="sub">{sub}</span>}</span>
      {right ?? <span />}
    </>
  );
  let row = <div className={className}>{inner}</div>;
  if (href) row = <a className={className} href={href} {...(external ? EXT : {})}>{inner}</a>;
  else if (onClick) row = <button type="button" className={className} onClick={onClick} aria-pressed={active || undefined}>{inner}</button>;
  return <li>{row}</li>;
}

function Crumbs({ to, label, current }) {
  return (
    <div className="crumbs">
      <a href={`#${to}`}>{label}</a><span aria-hidden="true">/</span><span>{current}</span>
    </div>
  );
}

/* --------------------------------------------------------------- overview */

export function WeeklyDealFlow() {
  const [week, setWeek] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 50;
  const selection = week === "all" ? "&all_weeks=true" : week ? `&week=${encodeURIComponent(week)}` : "";
  const flow = useIntel(`/api/intel/weekly-deal-flow?limit=${limit}&offset=${offset}${selection}`);
  const data = flow.data;
  const title = week === "all" ? "All published startups" : data?.release ? `Monday, ${fmtDate(data.release.release_date)}` : "New startups";
  return (
    <>
      <PageHead title="Weekly deal flow" description="New startups and their strongest founder, published each Monday and ranked highest score first."
        actions={data?.weeks?.length > 0 && (
          <Field label="Release">
            <select className="select" value={week} onChange={(e) => { setWeek(e.target.value); setOffset(0); }}>
              <option value="">Latest Monday</option>
              <option value="all">All published startups</option>
              {data.weeks.slice(1).map((item) => <option key={item.release_date} value={item.release_date}>{fmtDate(item.release_date)}</option>)}
            </select>
          </Field>
        )} />
      <Panel title={title} subtitle={data?.release && `${fmtNum(data.total)} ${data.total === 1 ? "startup" : "startups"}`}>
        {flow.loading ? <Loading lines={6} /> : flow.error ? (
          <div className="panel-body"><Notice tone="error">{flow.error}</Notice></div>
        ) : (
          <Loaded state={flow}>
            {(result) => (
              <>
                <SimpleTable head={["Founder", "Score ↓", "Startup", "Found"]}
                  empty={result.release ? "No new startups in this release." : "The first list appears when the worker publishes a Monday release."}
                  rows={result.rows.map((row) => (
                    <tr key={row.company_id}>
                      <td>
                        {row.full_name
                          ? <a className="primary-text" href={`#founders/${row.person_id}`}>{row.full_name}</a>
                          : <span className="secondary-text">Founder not identified</span>}
                        <div className="secondary-text">
                          {row.title || humanize(row.relationship_type)}
                          {row.founders > 1 && ` · +${row.founders - 1} co-founder${row.founders > 2 ? "s" : ""}`}
                        </div>
                      </td>
                      <td><Score value={row.score} title={`Founder quality ${fmtNum(row.founder_score)} · Company quality ${fmtNum(row.company_score)}`} /></td>
                      <td>
                        <a className="primary-text" href={`#companies/${row.company_id}`}>{row.company_name || row.primary_domain || "Startup profile"}</a>
                        {row.company_name && row.primary_domain && <div className="secondary-text">{row.primary_domain}</div>}
                      </td>
                      <td title={`First founder identified ${fmtDateTime(row.paired_at)}`}>
                        {fmtDate(row.paired_at)}
                        {week === "all" && <div className="secondary-text">{fmtDate(row.release_date)} list</div>}
                      </td>
                    </tr>
                  ))} />
                {result.total > limit && (
                  <Pager offset={offset} limit={limit} total={result.total} onChange={setOffset} loading={flow.loading} />
                )}
              </>
            )}
          </Loaded>
        )}
      </Panel>
    </>
  );
}

export function Overview() {
  const o = useIntel("/api/intel/overview");
  const feed = useIntel("/api/intel/signals?limit=12");
  const topCompanies = usePost("/api/intel/companies/search", { sort: "quality", direction: "desc", limit: 5 });
  const hotFounders = usePost("/api/intel/people/search", { sort: "temperature", direction: "desc", limit: 5 });
  const queue = useIntel("/api/intel/review/queue?entity_type=company&limit=5");
  const signalLabel = useSignalLabels();
  const d = o.data;
  return (
    <>
      <PageHead
        eyebrow="Overview"
        title="What’s new"
        description="Newly found companies and founders, the evidence behind them, and what is waiting for your review."
        actions={<><a className="button" href="#signals">All signals</a><a className="button primary" href="#prospects">Review prospects</a></>}
      />
      <Notice tone="error">{o.error}</Notice>
      {!d ? (o.loading && <Loading lines={2} />) : (
        <div className="stat-grid">
          <Stat label="Companies" value={fmtNum(d.discovery.companies)} note={`${fmtNum(d.discovery.companies_7d)} new this week`} />
          <Stat label="Founders identified" value={fmtNum(d.enrichment.founders_identified)} />
          <Stat label="People" value={fmtNum(d.discovery.people)} note={`${fmtNum(d.enrichment.linkedin_profiles)} with a LinkedIn profile`} />
          <Stat label="Observations · 7 days" value={fmtNum(d.discovery.observations_7d)} />
          <Stat label="High-quality companies" value={fmtNum(d.investment.high_quality_companies)} note="Quality 60 or more" />
          <Stat label="Awaiting review" value={fmtNum(d.investment.awaiting_review)} note="Mandate-eligible, not yet reviewed" tone={d.investment.awaiting_review ? "warn" : undefined} />
        </div>
      )}
      <div className="grid-2">
        <Panel title="Latest signals" subtitle="Evidence detected across companies and founders, newest first." actions={<a className="link-button" href="#signals">See all</a>}>
          <Loaded state={feed} lines={6}>
            {(data) => <SignalActivity rows={data.rows || []} label={signalLabel} empty="No signals yet. Run a discovery source under Sources & jobs." />}
          </Loaded>
        </Panel>
        <div className="stack">
          <Panel title="Top companies" subtitle="By company quality" actions={<a className="link-button" href="#companies">All</a>}>
            <Loaded state={topCompanies}>
              {(data) => (data.rows || []).length ? (
                <ul className="mini-list">
                  {data.rows.map((c) => (
                    <MiniRow key={c.company_id} href={`#companies/${c.company_id}`} avatar={<Avatar name={c.name || c.primary_domain} kind="company" />}
                      title={c.name || c.primary_domain} sub={[c.primary_domain, humanize(c.funding_stage)].filter(Boolean).join(" · ")}
                      right={<Score value={c.quality_score} state={c.quality_state} />} />
                  ))}
                </ul>
              ) : <Quiet>No companies yet.</Quiet>}
            </Loaded>
          </Panel>
          <Panel title="Hottest founders" subtitle="By founder temperature: recent entrepreneurial activity" actions={<a className="link-button" href="#founders">All</a>}>
            <Loaded state={hotFounders}>
              {(data) => (data.rows || []).length ? (
                <ul className="mini-list">
                  {data.rows.map((p) => (
                    <MiniRow key={p.person_id} href={`#founders/${p.person_id}`} avatar={<Avatar name={p.full_name} />}
                      title={p.full_name} sub={p.top_signal ? p.top_signal.explanation || signalLabel(p.top_signal.signal_type) : p.headline || p.company?.name}
                      right={<Score value={p.temperature_score} state={p.temperature_state} />} />
                  ))}
                </ul>
              ) : <Quiet>No founders yet.</Quiet>}
            </Loaded>
          </Panel>
          <Panel title="Awaiting your review" subtitle="Companies you have not rated yet" actions={<a className="link-button" href="#prospects">Queue</a>}>
            {queue.error && !queue.data ? <Quiet>{queue.error}</Quiet> : (
              <Loaded state={queue}>
                {(data) => (data.rows || []).length ? (
                  <ul className="mini-list">
                    {data.rows.map((r) => (
                      <MiniRow key={r.entity_id} href={`#${reviewPath(r.entity_type, r.entity_id)}`} avatar={<Avatar name={r.label} kind="company" />}
                        title={r.label || "Unnamed company"} sub={r.queue === "exploration" ? "Exploration pick" : "Ranked"}
                        right={<span className="link-button">Review</span>} />
                    ))}
                  </ul>
                ) : <Quiet>You are all caught up.</Quiet>}
              </Loaded>
            )}
          </Panel>
        </div>
      </div>
      {d && (
        <>
          <h2 className="section-title">Pipeline</h2>
          <div className="grid-halves">
            <Panel title="Discovery by source" footer={<span>{fmtNum(d.discovery.duplicate_observations)} duplicate observations absorbed</span>}>
              {d.discovery.by_source.length ? (
                <div className="table-wrap"><table>
                  <thead><tr><th>Source</th><th className="num">Observations</th><th className="num">Companies</th></tr></thead>
                  <tbody>{d.discovery.by_source.map((r) => (
                    <tr key={r.provider}><td className="primary-text">{humanize(r.provider)}</td><td className="num">{fmtNum(r.observations)}</td><td className="num">{fmtNum(r.companies)}</td></tr>
                  ))}</tbody>
                </table></div>
              ) : <Empty>No observations yet. Run a source under <a className="link-button" href="#sources">Sources & jobs</a>.</Empty>}
            </Panel>
            <Panel title="Mandates" actions={<a className="link-button" href="#mandates">Manage</a>}>
              {d.investment.mandates.length ? (
                <div className="table-wrap"><table>
                  <thead><tr><th>Mandate</th><th className="num">Eligible</th><th className="num">Needs info</th><th className="num">Ineligible</th></tr></thead>
                  <tbody>{d.investment.mandates.map((m) => (
                    <tr key={m.mandate_id} className="clickable" onClick={() => go(`mandates/${m.mandate_id}`)}>
                      <td><a className="primary-text" href={`#mandates/${m.mandate_id}`} onClick={stop}>{m.name}</a>{!m.active && <> <Badge tone="muted">inactive</Badge></>}</td>
                      <td className="num">{fmtNum(m.eligible)}</td><td className="num">{fmtNum(m.needs_info)}</td><td className="num">{fmtNum(m.ineligible)}</td>
                    </tr>
                  ))}</tbody>
                </table></div>
              ) : <Empty>No mandates yet. <a className="link-button" href="#mandates">Create one</a> to rank companies by thesis fit.</Empty>}
            </Panel>
            <Panel title="Enrichment">
              <div className="panel-body">
                <KV rows={[
                  ["Companies crawled", fmtNum(d.enrichment.companies_crawled)],
                  ["Failed crawls", fmtNum(d.enrichment.crawls_failed)],
                  ["Avg company completeness", pct(d.enrichment.avg_company_completeness)],
                  ["Avg person completeness", pct(d.enrichment.avg_person_completeness)],
                  ...Object.entries(d.enrichment.states || {}).map(([k, v]) => [humanize(k), fmtNum(v)]),
                ]} />
              </div>
            </Panel>
            <Panel title="Investment">
              <div className="panel-body">
                <KV rows={[
                  ["High-quality founders (60+)", fmtNum(d.investment.high_quality_founders)],
                  ["High-temperature founders (50+)", fmtNum(d.investment.high_temperature_founders)],
                  ["High-quality companies (60+)", fmtNum(d.investment.high_quality_companies)],
                  ...Object.entries(d.investment.verdicts || {}).map(([k, v]) => [`Verdict: ${humanize(k)}`, fmtNum(v)]),
                  ...Object.entries(d.investment.outreach || {}).map(([k, v]) => [`Outreach: ${humanize(k)}`, fmtNum(v)]),
                ]} />
              </div>
            </Panel>
          </div>
        </>
      )}
    </>
  );
}

function SignalActivity({ rows, label, empty }) {
  const [limit, setLimit] = useState(40);
  if (!rows.length) return <Empty title="Nothing yet">{empty}</Empty>;
  return (
    <>
      <div className="activity-list">
        {rows.slice(0, limit).map((s) => {
          const kind = s.category === "observation" ? "observation" : s.entity_type === "company" ? "company" : "";
          const Icon = kind === "observation" ? Radar : s.entity_type === "company" ? Building2 : UserRound;
          return (
            <article className="activity-item" key={s.signal_id}>
              <div className={`activity-icon ${kind}`} aria-hidden="true"><Icon size={18} /></div>
              <div>
                <div className="activity-eyebrow">
                  <span>{s.entity_type === "company" ? "Company" : "Founder"}</span>
                  <span aria-hidden="true">·</span>
                  <span>{humanize(s.category)}</span>
                  <span aria-hidden="true">·</span>
                  <time dateTime={s.detected_at} title={`Detected ${fmtDate(s.detected_at)}`}>{relativeDate(s.detected_at) || fmtDate(s.detected_at)}</time>
                </div>
                <div className="activity-subject"><a href={`#${entityPath(s.entity_type, s.entity_id)}`}>{s.entity_name || "Unnamed"}</a></div>
                <h3 className="activity-title">{label(s.signal_type)}</h3>
                {s.explanation && <p className="activity-copy">{s.explanation}</p>}
                <div className="activity-meta">
                  <span>Happened <strong>{s.event_at ? fmtDate(s.event_at) : "date unknown"}</strong></span>
                  <span>Detected {fmtDate(s.detected_at)}</span>
                  {has(s.confidence) && <span>{pct(s.confidence)} confidence</span>}
                  {s.verification && <span>{humanize(s.verification)}</span>}
                  {s.source && <span>{humanize(s.source)}</span>}
                </div>
              </div>
            </article>
          );
        })}
      </div>
      {rows.length > limit && (
        <div className="panel-foot">
          <span>{fmtNum(rows.length - limit)} more</span>
          <button type="button" className="button small" onClick={() => setLimit(limit + 40)}>Show more</button>
        </div>
      )}
    </>
  );
}

/* ---------------------------------------------------------- filter builder */

const FILTER_FIELDS = {
  company: [
    ["text", "Text"], ["name", "Name"], ["domain", "Domain"], ["sector", "Sector"], ["hq_country", "HQ country"],
    ["funding_stage", "Funding stage"], ["funding_status", "Funding status (funded/unfunded)"], ["product_maturity", "Product maturity"],
    ["business_model", "Business model"], ["quality_score", "Quality"], ["temperature_score", "Temperature"],
    ["team_score", "Team strength"], ["data_confidence", "Data confidence"], ["data_completeness", "Completeness (0-1)"],
    ["quality_state", "Quality state"], ["signal", "Has signal"], ["signal_since", "Any signal since (date)"],
    ["discovery_source", "Discovery source"], ["first_observed_at", "First observed"], ["created_at", "Date added"],
    ["last_enriched_at", "Last enriched"], ["thesis_fit", "Thesis fit (mandate)"], ["eligibility", "Eligibility (mandate)"],
    ["composite", "Composite (mandate)"], ["verdict", "Investor verdict"], ["evaluated", "Evaluated (true/false)"],
    ["collection", "In collection (id)"],
  ],
  person: [
    ["text", "Text"], ["name", "Name"], ["headline", "Headline"], ["location", "Location"], ["institution", "Institution"],
    ["employer", "Previous/current employer"], ["company", "Company"], ["role", "Role at company"],
    ["has_company", "Has company (true/false)"], ["quality_score", "Founder quality"], ["temperature_score", "Founder temperature"],
    ["data_confidence", "Data confidence"], ["data_completeness", "Completeness (0-1)"], ["quality_state", "Quality state"],
    ["signal", "Has signal"], ["signal_since", "Any signal since (date)"], ["enrichment_status", "Enrichment status"],
    ["discovery_source", "Discovery source"], ["created_at", "Date added"], ["first_observed_at", "First observed"],
    ["verdict", "Investor verdict"], ["evaluated", "Evaluated (true/false)"], ["collection", "In collection (id)"],
  ],
};
const NUMERIC_FIELDS = new Set(["quality_score", "temperature_score", "team_score", "data_confidence", "data_completeness", "thesis_fit", "composite"]);
const BOOL_FIELDS = new Set(["evaluated", "has_company"]);
const CMPS = [["eq", "="], ["neq", "≠"], ["gte", "≥"], ["lte", "≤"], ["gt", ">"], ["lt", "<"], ["contains", "contains"], ["in", "in (comma list)"], ["exists", "exists"], ["missing", "missing"]];

function emptyGroup(op = "and") {
  return { op, conditions: [] };
}
function cleanFilter(node) {
  // Drop incomplete leaves and empty groups; coerce value types.
  if (!node) return null;
  if (node.op) {
    const conditions = (node.conditions || []).map(cleanFilter).filter(Boolean);
    if (!conditions.length) return null;
    return { op: node.op, conditions };
  }
  if (!node.field) return null;
  if (["exists", "missing"].includes(node.cmp)) return { field: node.field, cmp: node.cmp };
  if (node.value === "" || node.value === undefined) return null;
  let value = node.value;
  if (node.cmp === "in") value = String(value).split(",").map((v) => v.trim()).filter(Boolean);
  else if (NUMERIC_FIELDS.has(node.field)) value = Number(value);
  else if (BOOL_FIELDS.has(node.field)) value = String(value).toLowerCase() === "true";
  return { field: node.field, cmp: node.cmp || "eq", value };
}
function countConditions(node) {
  if (!node) return 0;
  return node.op ? (node.conditions || []).reduce((n, c) => n + countConditions(c), 0) : 1;
}

function FilterGroup({ node, onChange, type, onRemove, depth = 0 }) {
  const update = (i, child) => onChange({ ...node, conditions: node.conditions.map((c, j) => (j === i ? child : c)) });
  const remove = (i) => onChange({ ...node, conditions: node.conditions.filter((_, j) => j !== i) });
  return (
    <div className="filter-group">
      <div className="filter-row">
        <select className="select" aria-label="Match" value={node.op} onChange={(e) => onChange({ ...node, op: e.target.value })}>
          <option value="and">Match ALL of</option><option value="or">Match ANY of</option><option value="not">Match NONE of</option>
        </select>
        <button type="button" className="button small" onClick={() => onChange({ ...node, conditions: [...node.conditions, { field: FILTER_FIELDS[type][0][0], cmp: "contains", value: "" }] })}><Plus size={13} /> Condition</button>
        {depth < 3 && <button type="button" className="button small" onClick={() => onChange({ ...node, conditions: [...node.conditions, emptyGroup("or")] })}><Plus size={13} /> Group</button>}
        {onRemove && <button type="button" className="button small danger" onClick={onRemove}>Remove group</button>}
      </div>
      {node.conditions.map((child, i) => child.op ? (
        <FilterGroup key={i} node={child} type={type} depth={depth + 1} onChange={(c) => update(i, c)} onRemove={() => remove(i)} />
      ) : (
        <div className="filter-row" key={i}>
          <select className="select" aria-label="Field" value={child.field} onChange={(e) => update(i, { ...child, field: e.target.value })}>
            {FILTER_FIELDS[type].map(([id, text]) => <option key={id} value={id}>{text}</option>)}
          </select>
          <select className="select" aria-label="Comparison" value={child.cmp} onChange={(e) => update(i, { ...child, cmp: e.target.value })}>
            {CMPS.map(([id, text]) => <option key={id} value={id}>{text}</option>)}
          </select>
          {!["exists", "missing"].includes(child.cmp) && (
            <input className="input" aria-label="Value" value={child.value ?? ""} onChange={(e) => update(i, { ...child, value: e.target.value })} placeholder="value" />
          )}
          <button type="button" className="button ghost icon" aria-label="Remove condition" onClick={() => remove(i)}><X size={15} /></button>
        </div>
      ))}
    </div>
  );
}

/* -------------------------------------------------- companies and founders */

const COMPANY_SORTS = [["quality", "Company quality"], ["temperature", "Company temperature"], ["team", "Founding-team strength"], ["confidence", "Data confidence"], ["discovered", "Discovery freshness"], ["added", "Date added"], ["enriched", "Last enriched"], ["stage", "Funding stage"], ["name", "Name"]];
const PERSON_SORTS = [["quality", "Founder quality"], ["temperature", "Founder temperature"], ["recent_activity", "Recent entrepreneurial activity"], ["confidence", "Data confidence"], ["discovered", "Date discovered"], ["added", "Date added"], ["name", "Name"]];
const VIEW_OPTIONS = [["cards", "Cards", LayoutGrid], ["table", "Table", Rows3]];
const DISCOVERY_VIEWS = {
  company: [
    ["domains", "Known domains", { field: "domain", cmp: "exists" }],
    ["launches", "Show HN launches", { field: "discovery_source", value: "show_hn" }],
    ["university", "University venture pages", { field: "discovery_source", value: "university_venture_pages" }],
    ["formd", "Startup Form D notices", { field: "discovery_source", value: "sec_form_d" }],
  ],
  person: [
    ["stealth", "Stealth signals", { field: "signal", value: "entered_stealth" }],
    ["research", "Research leads", { field: "discovery_source", value: "crossref_research" }],
    ["labs", "University lab researchers", { field: "discovery_source", value: "academic_lab_people" }],
    ["university", "University venture founders", { field: "discovery_source", value: "university_venture_pages" }],
    ["independent", "No company linked", { field: "has_company", value: false }],
  ],
};

function EntityBrowser({ type }) {
  const isCompany = type === "company";
  const [view, setViewState] = useState(() => (readStore("local", `intelView:${type}`, "cards") === "table" ? "table" : "cards"));
  const [draft, setDraft] = useState(emptyGroup());
  const [applied, setApplied] = useState(null);
  const [sortChoice, setSort] = useState("");
  const [direction, setDirection] = useState("desc");
  const [mandateChoice, setMandateId] = useState(null);
  const [discoveryView, setDiscoveryView] = useState("");
  const [offset, setOffset] = useState(0);
  const [showFilters, setShowFilters] = useState(false);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [saving, setSaving] = useState(false);
  const pageSize = view === "cards" ? 24 : 50;
  const mandates = useIntel("/api/intel/mandates");
  const activeMandates = (mandates.data?.rows || []).filter((m) => m.active && !m.archived);
  const inferredMandate = activeMandates.length === 1 ? activeMandates[0].mandate_id : "";
  const mandateId = mandateChoice ?? (isCompany ? inferredMandate : "");
  const sort = (mandateId || !["thesis_fit", "composite"].includes(sortChoice) ? sortChoice : "")
    || (isCompany && mandateId ? "thesis_fit" : "quality");
  const presets = DISCOVERY_VIEWS[type];
  const preset = presets.find(([key]) => key === discoveryView)?.[2];
  const searches = useIntel("/api/intel/saved-searches");
  useEffect(() => {
    const t = setTimeout(() => setQuery(text.trim()), 250);
    return () => clearTimeout(t);
  }, [text]);
  useEffect(() => setOffset(0), [query]);
  const filters = useMemo(() => {
    const parts = [applied, preset, query ? { field: "text", cmp: "contains", value: query } : null].filter(Boolean);
    return parts.length ? { op: "and", conditions: parts } : null;
  }, [applied, preset, query]);
  const result = usePost(isCompany ? "/api/intel/companies/search" : "/api/intel/people/search",
    { filters, sort, direction, mandate_id: mandateId, limit: pageSize, offset });
  const action = useAction();
  const sorts = [...(isCompany ? COMPANY_SORTS : PERSON_SORTS), ...(mandateId ? (isCompany ? [["thesis_fit", "Thesis fit"], ["composite", "Composite opportunity"]] : [["thesis_fit", "Thesis fit of companies"]]) : [])];
  const setView = (value) => {
    setViewState(value);
    writeStore("local", `intelView:${type}`, value);
    setOffset(0);
  };
  const changeSort = (id) => {
    if (id === sort) setDirection(direction === "desc" ? "asc" : "desc");
    else {
      setSort(id);
      setDirection(id === "name" ? "asc" : "desc");
    }
    setOffset(0);
  };
  const changeMandate = (id) => {
    setMandateId(id);
    if (isCompany || (!id && sort === "thesis_fit")) setSort("");
    if (isCompany) setDirection("desc");
    setOffset(0);
  };
  const apply = () => {
    setApplied(cleanFilter(draft));
    setOffset(0);
  };
  const clear = () => {
    setDraft(emptyGroup());
    setApplied(null);
    setDiscoveryView("");
    setOffset(0);
  };
  const saveSearch = (name, shared) => call("/api/intel/saved-searches", {
    method: "POST", body: { name, entity_type: type, shared, query: { filters, sort, direction, mandate_id: mandateId } },
  }).then((r) => {
    setSaving(false);
    searches.reload();
    action.setMessage(`Saved “${name}”.`);
    return r;
  });
  const load = (searchId) => {
    const s = (searches.data?.rows || []).find((r) => r.search_id === searchId);
    if (!s) return;
    const q = s.query || {};
    setApplied(q.filters || null);
    setDraft(q.filters?.op ? q.filters : emptyGroup());
    setDiscoveryView("");
    setText("");
    setQuery("");
    setSort(q.sort || "quality");
    setDirection(q.direction || "desc");
    setMandateId(q.mandate_id || "");
    setOffset(0);
  };
  const page = (next) => {
    setOffset(next);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };
  const rows = result.data?.rows || [];
  const total = result.data?.total || 0;
  const relevant = (searches.data?.rows || []).filter((s) => s.entity_type === type);
  const active = countConditions(applied);
  const mandate = Boolean(mandateId);
  const tableProps = { rows, mandate, sort, direction, onSort: changeSort };
  return (
    <>
      <PageHead
        eyebrow="Discover"
        title={isCompany ? "Companies" : "Founders"}
        description={isCompany
            ? "Search company domains and rank them against an active investment mandate."
            : "Browse founders, disclosed stealth activity, and research leads."}
        actions={<Segmented options={VIEW_OPTIONS} value={view} onChange={setView} />}
      />
      <div className="card-toolbar">
        <div className="group">
          <input className="input search-input" type="search" aria-label={isCompany ? "Search companies" : "Search founders"}
            placeholder={isCompany ? "Search names, domains, descriptions" : "Search names, headlines, bios"} value={text} onChange={(e) => setText(e.target.value)} />
          <select className="select" aria-label="Sort by" value={sort} onChange={(e) => { setSort(e.target.value); setOffset(0); }}>
            {sorts.map(([id, t]) => <option key={id} value={id}>{t}</option>)}
          </select>
          <button type="button" className="button" onClick={() => { setDirection(direction === "desc" ? "asc" : "desc"); setOffset(0); }} aria-label="Sort direction">
            {direction === "desc" ? "High to low" : "Low to high"}
          </button>
          <select className="select" aria-label="Rank against a mandate" value={mandateId} onChange={(e) => changeMandate(e.target.value)}>
            <option value="">No mandate</option>
            {activeMandates.map((m) => <option key={m.mandate_id} value={m.mandate_id}>{m.name}</option>)}
          </select>
          <select className="select" aria-label="Discovery view" value={discoveryView}
            onChange={(e) => { setDiscoveryView(e.target.value); setOffset(0); }}>
            <option value="">{isCompany ? "All companies" : "All people"}</option>
            {presets.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </div>
        <div className="group">
          <button type="button" className={`button${showFilters || active ? " outline" : ""}`} aria-expanded={showFilters} onClick={() => setShowFilters(!showFilters)}>
            <SlidersHorizontal size={15} /> Filters{active > 0 && <span className="nav-count">{active}</span>}
          </button>
          {relevant.length > 0 && (
            <select className="select" aria-label="Load a saved search" value="" onChange={(e) => load(e.target.value)}>
              <option value="">Saved searches…</option>
              {relevant.map((s) => <option key={s.search_id} value={s.search_id}>{s.name}{s.shared ? " (shared)" : ""}</option>)}
            </select>
          )}
          <button type="button" className="button" onClick={() => setSaving(true)}><Save size={15} /> Save search</button>
        </div>
      </div>
      {showFilters && (
        <Panel
          className="filters-panel"
          title="Advanced filters"
          subtitle="Nest ALL / ANY / NONE groups. Filters run on the server across every page."
          actions={<><button type="button" className="button small" onClick={clear}>Clear</button><button type="button" className="button small primary" onClick={apply}>Apply filters</button></>}
          footer={<code className="mono truncate" title={applied ? JSON.stringify(applied) : ""}>{applied ? JSON.stringify(applied) : "No filter applied"}</code>}
        >
          <div className="panel-body"><FilterGroup node={draft} type={type} onChange={setDraft} /></div>
        </Panel>
      )}
      {action.feedback}
      <Notice tone="error">{result.error}</Notice>
      {result.loading && !result.data ? <Loading lines={6} /> : view === "cards" ? (
        <>
          {rows.length ? (
            <div className={isCompany ? "card-grid" : "person-grid"}>
              {rows.map((r) => (isCompany
                ? <CompanyCard key={r.company_id} c={r} mandate={mandate} />
                : <PersonTile key={r.person_id} p={r} mandate={mandate} />))}
            </div>
          ) : <div className="panel"><Empty title="No matches">Try a broader search or fewer filters.</Empty></div>}
          <div className="panel pager-only cards-pager"><Pager offset={offset} limit={pageSize} total={total} onChange={page} loading={result.loading} /></div>
        </>
      ) : (
        <Panel>
          {isCompany ? <CompanyTable {...tableProps} /> : <PersonTable {...tableProps} />}
          <Pager offset={offset} limit={pageSize} total={total} onChange={page} loading={result.loading} />
        </Panel>
      )}
      {saving && <SaveSearchModal onClose={() => setSaving(false)} onSave={saveSearch} />}
    </>
  );
}

function SaveSearchModal({ onClose, onSave }) {
  const [name, setName] = useState("");
  const [shared, setShared] = useState(false);
  const action = useAction();
  const submit = (e) => {
    e.preventDefault();
    if (name.trim()) action.run(() => onSave(name.trim(), shared));
  };
  return (
    <Modal title="Save this search" onClose={onClose}>
      <form onSubmit={submit} style={{ display: "grid", gap: 14 }}>
        <Field label="Name"><input className="input" autoFocus required value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Technical founders, seed, Europe" /></Field>
        <label className="check"><input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} /> Share with everyone in this workspace</label>
        {action.feedback}
        <div className="form-actions">
          <button type="button" className="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="button primary" disabled={action.busy || !name.trim()}>Save search</button>
        </div>
      </form>
    </Modal>
  );
}

function FitScore({ value, mandate }) {
  if (!mandate) {
    return <span className="score insufficient"><span className="score-value">—</span><span className="score-state">pick a mandate</span></span>;
  }
  return <Score value={value} state={has(value) ? "scored" : "not_scored"} />;
}

function CompanyCard({ c, mandate }) {
  const href = `#companies/${c.company_id}`;
  const name = c.name || c.primary_domain || "Unnamed company";
  const sectors = (c.sectors || []).length ? c.sectors : c.sector ? [c.sector] : [];
  const sources = c.discovery_sources || [];
  return (
    <article className="company-card" onClick={() => go(`companies/${c.company_id}`)}>
      <div className="card-body">
        <div className="company-card-top">
          <a className="company-name" href={href} onClick={stop}>{name}</a>
          <a className="card-icon-button" href={href} onClick={stop} aria-label={`Open ${name}`}><ArrowUpRight size={17} /></a>
        </div>
        <div className="company-meta">
          {c.primary_domain && <span>{c.primary_domain}</span>}
          {c.hq_country && <span>{c.hq_country}</span>}
          {c.funding_stage && <span>{humanize(c.funding_stage)}</span>}
          {c.product_maturity && <span>{humanize(c.product_maturity)}</span>}
        </div>
        {/* Search rows do not carry a description yet; show it when they do. */}
        {c.description && <p className="company-desc">{c.description}</p>}
        {sectors.length > 0 && <div className="tag-row">{sectors.slice(0, 3).map((s) => <span className="tag" key={s}>{humanize(s)}</span>)}</div>}
      </div>
      <div className="card-divider" />
      <div className="card-scores">
        <div><div className="card-score-label">Quality</div><Score value={c.quality_score} state={c.quality_state} /></div>
        <div><div className="card-score-label">Temperature</div><Score value={c.temperature_score} state={c.temperature_state} /></div>
        <div><div className="card-score-label">Thesis fit</div><FitScore value={c.thesis_fit} mandate={mandate} /></div>
      </div>
      {mandate && c.eligibility && <div style={{ marginTop: 10 }}><Eligibility value={c.eligibility} /></div>}
      <div className="card-foot">
        <span>{sources.length ? <>Found via <strong>{sources.map(humanize).join(", ")}</strong></> : "Added manually"}</span>
        <span>First seen {fmtDate(c.first_observed_at || c.created_at)}</span>
        {c.evaluation_status && <span>Verdict <strong>{humanize(c.evaluation_status)}</strong></span>}
      </div>
    </article>
  );
}

function PersonTile({ p, mandate }) {
  const href = `#founders/${p.person_id}`;
  const company = p.company;
  const position = p.current_position;
  return (
    <article className="person-tile" onClick={() => go(`founders/${p.person_id}`)}>
      <div className="person-tile-top">
        <Avatar name={p.full_name} />
        <div className="person-id">
          <a className="person-name" href={href} onClick={stop}>{p.full_name}</a>
          {company?.relationship_type && <RoleTag role={company.relationship_type} />}
        </div>
      </div>
      {p.headline && <p className="person-headline">{p.headline}</p>}
      <div className="person-meta">
        {[company ? company.name || company.primary_domain : position?.organization, p.location].filter(Boolean).join(" · ") || "No known company"}
      </div>
      <div className="card-scores">
        <div><div className="card-score-label">Quality</div><Score value={p.quality_score} state={p.quality_state} /></div>
        <div><div className="card-score-label">Temperature</div><Score value={p.temperature_score} state={p.temperature_state} /></div>
        {mandate && <div><div className="card-score-label">Thesis fit</div><FitScore value={p.thesis_fit} mandate={mandate} /></div>}
      </div>
      {p.top_signal && (
        <div className="person-latest">
          <span>{humanize(p.top_signal.signal_type)}</span>
          {p.top_signal.explanation || `${p.top_signal.event_at ? fmtDate(p.top_signal.event_at) : "date unknown"}`}
        </div>
      )}
    </article>
  );
}

function SortHeader({ id, children, sort, direction, onSort, className }) {
  if (!id) return <th className={className}>{children}</th>;
  const active = sort === id;
  return (
    <th className={className} aria-sort={active ? (direction === "asc" ? "ascending" : "descending") : undefined}>
      <button type="button" className={`sort${active ? " active" : ""}`} onClick={() => onSort(id)}>
        {children}{active ? (direction === "asc" ? " ↑" : " ↓") : ""}
      </button>
    </th>
  );
}

function CompanyTable({ rows, mandate, sort, direction, onSort }) {
  const h = { sort, direction, onSort };
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>
          <SortHeader id="name" {...h}>Company</SortHeader>
          <SortHeader id="quality" {...h}>Quality</SortHeader>
          <SortHeader id="temperature" {...h}>Temperature</SortHeader>
          {mandate && <SortHeader id="thesis_fit" {...h}>Thesis fit</SortHeader>}
          {mandate && <SortHeader id="composite" {...h}>Composite</SortHeader>}
          <SortHeader id="team" {...h}>Team</SortHeader>
          <th>Sector</th><th>HQ</th>
          <SortHeader id="stage" {...h}>Stage</SortHeader>
          <th>Sources</th>
          <SortHeader id="discovered" {...h}>First observed</SortHeader>
          <SortHeader id="enriched" {...h}>Last enriched</SortHeader>
          <th>Evaluation</th>
        </tr></thead>
        <tbody>
          {!rows.length && <tr><td colSpan={mandate ? 13 : 11}><Empty title="No matches">Try a broader search or fewer filters.</Empty></td></tr>}
          {rows.map((r) => (
            <tr key={r.company_id} className="clickable" onClick={() => go(`companies/${r.company_id}`)}>
              <td>
                <a className="primary-text" href={`#companies/${r.company_id}`} onClick={stop}>{r.name || r.primary_domain}</a>
                <div className="secondary-text">{r.primary_domain}</div>
              </td>
              <td><Score value={r.quality_score} state={r.quality_state} /></td>
              <td><Score value={r.temperature_score} state={r.temperature_state} /></td>
              {mandate && <td>{has(r.thesis_fit) ? fmtNum(r.thesis_fit) : <span className="secondary-text">—</span>}<div><Eligibility value={r.eligibility} /></div></td>}
              {mandate && <td>{has(r.composite) ? <strong>{fmtNum(r.composite)}</strong> : <span className="secondary-text">excluded</span>}</td>}
              <td>{has(r.team_score) ? fmtNum(r.team_score) : <span className="secondary-text">unknown</span>}</td>
              <td>{(r.sectors || []).slice(0, 2).map(humanize).join(", ") || "—"}</td>
              <td>{r.hq_country || "—"}</td>
              <td>{humanize(r.funding_stage) || "—"}</td>
              <td>{(r.discovery_sources || []).map(humanize).join(", ") || "—"}</td>
              <td>{fmtDate(r.first_observed_at)}</td>
              <td>{fmtDate(r.last_enriched_at)}</td>
              <td>{r.evaluation_status ? <Badge>{humanize(r.evaluation_status)}</Badge> : <span className="secondary-text">not reviewed</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PersonTable({ rows, mandate, sort, direction, onSort }) {
  const h = { sort, direction, onSort };
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>
          <SortHeader id="name" {...h}>Name</SortHeader>
          <SortHeader id="quality" {...h}>Quality</SortHeader>
          <SortHeader id="temperature" {...h}>Temperature</SortHeader>
          {mandate && <SortHeader id="thesis_fit" {...h}>Thesis fit</SortHeader>}
          <th>Company</th><th>Current position</th><th>Location</th><th>Most relevant signal</th><th>Signal date</th><th>Source</th>
          <SortHeader id="added" {...h}>Added</SortHeader>
          <th>Enrichment</th><th>Evaluation</th>
        </tr></thead>
        <tbody>
          {!rows.length && <tr><td colSpan={mandate ? 13 : 12}><Empty title="No matches">Try a broader search or fewer filters.</Empty></td></tr>}
          {rows.map((r) => (
            <tr key={r.person_id} className="clickable" onClick={() => go(`founders/${r.person_id}`)}>
              <td>
                <a className="primary-text" href={`#founders/${r.person_id}`} onClick={stop}>{r.full_name}</a>
                {r.headline && <div className="secondary-text truncate">{r.headline}</div>}
              </td>
              <td><Score value={r.quality_score} state={r.quality_state} /></td>
              <td><Score value={r.temperature_score} state={r.temperature_state} /></td>
              {mandate && <td>{has(r.thesis_fit) ? fmtNum(r.thesis_fit) : "—"}</td>}
              <td>{r.company ? <>{r.company.name || r.company.primary_domain}<div><RoleTag role={r.company.relationship_type} /></div></> : <span className="secondary-text">no known company</span>}</td>
              <td>{r.current_position ? <>{r.current_position.title}<div className="secondary-text">{r.current_position.organization}</div></> : "—"}</td>
              <td>{r.location || "—"}</td>
              <td>{r.top_signal ? humanize(r.top_signal.signal_type) : "—"}{r.top_signal?.explanation && <div className="secondary-text truncate">{r.top_signal.explanation}</div>}</td>
              <td>{r.top_signal ? fmtDate(r.top_signal.event_at || r.top_signal.detected_at) : "—"}</td>
              <td>{humanize(r.discovery_source) || "—"}</td>
              <td>{fmtDate(r.created_at)}</td>
              <td><Badge tone={enrichTone(r.enrichment_state)}>{humanize(r.enrichment_state)}</Badge></td>
              <td>{r.evaluation_status ? <Badge>{humanize(r.evaluation_status)}</Badge> : <span className="secondary-text">not reviewed</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* --------------------------------------------------------- profile pieces */

const SCORE_TITLES = {
  founder_quality: "Founder quality", founder_temperature: "Founder temperature", company_quality: "Company quality",
  company_temperature: "Company temperature", data_confidence: "Data confidence",
};

function ProfileScores({ items }) {
  return (
    <div className="profile-scores">
      {items.map(([label, node, title]) => (
        <div key={label} title={title}>
          <div className="profile-score-label">{label}</div>
          {node}
        </div>
      ))}
    </div>
  );
}

function confidenceTitle(scores) {
  const parts = scores?.data_confidence?.components;
  if (!parts) return undefined;
  return Object.entries(parts).map(([k, v]) => `${humanize(k)} ${pct(v)}`).join(" · ");
}

function SignalItem({ s }) {
  const evidence = s.evidence || [];
  return (
    <div className="signal-item">
      <div className="signal-top">
        <span className="signal-title">{s.label || humanize(s.signal_type)}</span>
        {s.category && <Badge tone="muted">{humanize(s.category)}</Badge>}
        {s.verification && <Badge tone={VERIFICATION_TONE[s.verification] || "muted"}>{humanize(s.verification)}</Badge>}
      </div>
      {s.explanation && <div className="signal-copy">{s.explanation}</div>}
      {evidence.filter((e) => e.excerpt).slice(0, 2).map((e, i) => <div className="secondary-text" key={i}>“{e.excerpt.slice(0, 240)}”</div>)}
      <div className="meta-row">
        <span>Happened <strong>{s.event_at ? fmtDate(s.event_at) : "date unknown"}</strong></span>
        {s.detected_at && <span>Detected {fmtDate(s.detected_at)}</span>}
        {has(s.confidence) && <span>{pct(s.confidence)} confidence</span>}
        {evidence.slice(0, 3).map((e, i) => (e.source_url
          ? <a key={i} href={e.source_url} {...EXT}>{humanize(e.source_type)} ↗</a>
          : <span key={i}>{humanize(e.source_type)}</span>))}
      </div>
    </div>
  );
}

function SignalsPanel({ signals, title = "Signals", subtitle = "Detected evidence, with when it happened kept apart from when it was found." }) {
  const [all, setAll] = useState(false);
  const list = signals || [];
  const shown = all ? list : list.slice(0, 6);
  return (
    <Panel
      title={title}
      subtitle={subtitle}
      actions={list.length ? <Badge tone="muted">{list.length}</Badge> : null}
      footer={list.length > 6 ? <><span>{all ? `All ${list.length}` : `6 of ${list.length}`}</span><button type="button" className="button small" onClick={() => setAll(!all)}>{all ? "Show fewer" : "Show all"}</button></> : null}
    >
      {list.length
        ? <div className="signal-list">{shown.map((s, i) => <SignalItem key={s.signal_id || i} s={s} />)}</div>
        : <Empty title="No active signals">Signals appear as evidence is detected. Use Recompute after new data arrives.</Empty>}
    </Panel>
  );
}

function ScoreExplain({ scores, entityType, entityId }) {
  const kinds = Object.keys(scores || {}).filter((k) => k !== "data_confidence");
  const [active, setActive] = useState(kinds[0] || "");
  const [view, setView] = useState("breakdown");
  const [repro, setRepro] = useState(null);
  const history = useIntel(view === "history" ? `/api/intel/entities/${entityType}/${entityId}/score-history` : null);
  useEffect(() => {
    if (!kinds.includes(active)) setActive(kinds[0] || "");
  }, [kinds.join(",")]);
  useEffect(() => setRepro(null), [active]);
  const title = "Why these scores";
  if (!kinds.length) {
    return <Panel title={title}><Empty title="Not scored yet">Use Recompute to detect signals and score this {entityType === "company" ? "company" : "person"}.</Empty></Panel>;
  }
  const run = scores[active] || scores[kinds[0]];
  const verify = async () => setRepro(await call(`/api/intel/score-runs/${run.run_id}/reproduce`).catch((e) => ({ error: e.message })));
  return (
    <Panel
      title={title}
      subtitle="Each criterion, what it earned and why. Unknown or not-yet-enriched criteria earn nothing and are not held against the entity; coverage shows how much could be judged."
      actions={<Segmented options={[["breakdown", "Breakdown"], ["history", "History"]]} value={view} onChange={setView} />}
      footer={view === "breakdown" ? (
        <>
          <span className="mono">{run.config_id} · engine {run.engine_version} · {fmtStamp(run.calculated_at)}</span>
          <button type="button" className="button small" onClick={verify}><Check size={14} /> Verify reproducible</button>
        </>
      ) : null}
    >
      {view === "history" ? (
        <Loaded state={history}>
          {(data) => (data.rows || []).length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Calculated</th><th>Kind</th><th className="num">Score</th><th>Coverage</th><th>State</th><th>Config</th><th>Trigger</th></tr></thead>
              <tbody>{data.rows.slice(0, 40).map((r) => (
                <tr key={r.run_id}>
                  <td>{fmtStamp(r.calculated_at)}</td><td>{SCORE_TITLES[r.score_kind] || humanize(r.score_kind)}</td>
                  <td className="num">{fmtNum(r.score, 1)}</td><td>{pct(r.coverage)}</td><td>{humanize(r.state)}</td>
                  <td className="mono">{r.config_id}</td><td className="secondary-text">{r.trigger}</td>
                </tr>
              ))}</tbody>
            </table></div>
          ) : <Empty>No history yet.</Empty>}
        </Loaded>
      ) : (
        <>
          <div className="panel-tabs"><Tabs tabs={kinds.map((k) => [k, SCORE_TITLES[k] || humanize(k)])} value={active} onChange={setActive} /></div>
          <div className="panel-body score-summary">
            <div><div className="profile-score-label">Score</div><Score big value={run.score} state={run.state} /></div>
            <div>
              <div className="profile-score-label">Coverage {pct(run.coverage)}</div>
              <ScoreBar value={(run.coverage || 0) * 100} />
            </div>
            <div><div className="profile-score-label">Confidence</div><strong>{pct(run.confidence)}</strong></div>
            <div><div className="profile-score-label">Evidence-only score</div><strong>{has(run.evidence_score) ? fmtNum(run.evidence_score) : "—"}</strong></div>
            <div><div className="profile-score-label">Points</div><strong>{fmtNum(run.raw_points, 1)} / {fmtNum(run.possible_points)}</strong></div>
          </div>
          {repro && (
            <div className="panel-body">
              {repro.error
                ? <Notice tone="error">{repro.error}</Notice>
                : <Notice tone={repro.matches ? "ok" : "error"}>Stored {fmtNum(repro.stored_score, 2)} · recomputed {fmtNum(repro.reproduced_score, 2)} · {repro.matches ? "matches" : "differs"}</Notice>}
            </div>
          )}
          <div className="contrib">
            <div className="contrib-row contrib-head"><span>Criterion</span><span>Status</span><span className="earned">Earned</span></div>
            {(run.contributions || []).map((c) => (
              <div className={`contrib-row${Number(c.earned) > 0 ? "" : " zero"}`} key={c.position ?? c.criterion}>
                <div>
                  <div className="primary-text">{c.label || humanize(c.criterion)}</div>
                  {c.reason && <div className="why">{c.reason}</div>}
                  <div className="why">
                    Weight {fmtNum(c.weight)} · strength {fmtNum(c.strength, 2)} · confidence {fmtNum(c.confidence, 2)} · freshness {fmtNum(c.freshness, 2)}{c.source ? ` · ${humanize(c.source)}` : ""}
                  </div>
                </div>
                <div><Badge tone={CONTRIB_TONE[c.status] || "muted"}>{humanize(c.status)}</Badge></div>
                <div className="earned">{fmtNum(c.earned, 1)}<small>of {fmtNum(c.weight)}</small></div>
              </div>
            ))}
          </div>
        </>
      )}
    </Panel>
  );
}

function ReqGroup({ title, items, tone }) {
  if (!items?.length) return null;
  return (
    <div className="req-group">
      <div className="detail-label">{title}</div>
      <ul className="req-list">
        {items.map((i, n) => (
          <li key={i.id || n}>
            <Badge tone={tone}>{i.label || i.id}</Badge>
            <span className="secondary-text">{i.field}: {JSON.stringify(i.actual ?? null)} {i.op} {JSON.stringify(i.expected ?? null)}{i.note ? ` (${i.note})` : ""}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function MandateFit({ evaluations, companyNames = {} }) {
  const title = "Mandate fit";
  const subtitle = "Eligibility comes from hard constraints, thesis fit from soft preferences. Unknown data is reported, never silently passed or failed.";
  if (!evaluations?.length) {
    return <Panel title={title} subtitle={subtitle}><Empty title="Not evaluated yet">Evaluate a mandate from <a className="link-button" href="#mandates">Mandates</a> to see eligibility and thesis fit here.</Empty></Panel>;
  }
  return (
    <Panel title={title} subtitle={subtitle}>
      <div className="signal-list">
        {evaluations.map((m) => {
          const r = m.result || {};
          return (
            <div className="signal-item" key={`${m.mandate_id}${m.via_company || ""}`}>
              <div className="signal-top">
                <a className="signal-title" href={`#mandates/${m.mandate_id}`}>{m.name}</a>
                <Eligibility value={m.eligibility} />
                {m.via_company && <span className="secondary-text">via <a className="link-button" href={`#companies/${m.via_company}`}>{companyNames[m.via_company] || "company"}</a></span>}
              </div>
              <div className="meta-row">
                <span>Thesis fit <strong>{has(m.thesis_fit) ? `${fmtNum(m.thesis_fit)} / 100` : "—"}</strong>{has(r.fit_coverage) && ` at ${pct(r.fit_coverage)} coverage`}</span>
                <span>Composite <strong>{has(m.composite) ? fmtNum(m.composite, 1) : "excluded"}</strong></span>
                <span className="mono">{m.mandate_version_id}</span>
              </div>
              {r.explanation && <p className="signal-copy">{r.explanation}</p>}
              <ReqGroup title="Passed" items={r.passed_requirements} tone="ok" />
              <ReqGroup title="Failed" items={r.failed_requirements} tone="bad" />
              <ReqGroup title="Unknown" items={r.unknown_requirements} tone="warn" />
              <ReqGroup title="Preference matches" items={r.preference_matches} tone="ok" />
              <ReqGroup title="Preference mismatches" items={r.preference_mismatches} tone="bad" />
              <ReqGroup title="Preference unknown" items={r.preference_unknown} tone="warn" />
              {r.components && (
                <div className="meta-row">
                  {Object.entries(r.components).map(([k, v]) => <span key={k}>{humanize(k)} <strong>{v === null ? "—" : Number(v).toFixed(0)}</strong></span>)}
                </div>
              )}
              {(r.adjustments || []).map((a) => <div key={a} className="secondary-text">{a}</div>)}
            </div>
          );
        })}
      </div>
    </Panel>
  );
}

const TIMELINE_TONE = { signal: "", funding: "ok", investor: "violet", career: "", domain: "muted", website: "muted", enrichment: "muted" };

function TimelinePanel({ entityType, entityId }) {
  const t = useIntel(`/api/intel/entities/${entityType}/${entityId}/timeline`);
  const [all, setAll] = useState(false);
  const rows = t.data?.rows || [];
  return (
    <Panel
      title="Timeline"
      subtitle="When something happened, kept apart from when this platform learned of it."
      footer={rows.length > 12 ? <><span>{all ? `All ${rows.length}` : `12 of ${rows.length}`} events</span><button type="button" className="button small" onClick={() => setAll(!all)}>{all ? "Show fewer" : "Show all"}</button></> : null}
    >
      <Loaded state={t}>
        {() => rows.length ? (
          <ol className="timeline">
            {(all ? rows : rows.slice(0, 12)).map((r, i) => (
              <li key={i} className={!r.event_at || r.active === false ? "muted" : ""}>
                <div className="timeline-title">{r.label}</div>
                <div className="timeline-org">
                  <Badge tone={TIMELINE_TONE[r.kind] ?? "muted"}>{humanize(r.kind)}</Badge>
                  {r.source && <> <span className="secondary-text">{humanize(r.source)}</span></>}
                  {r.active === false && <> <Badge tone="muted">inactive</Badge></>}
                </div>
                <div className="timeline-when">
                  Happened <strong>{r.event_at ? fmtDate(r.event_at) : "date unknown"}</strong> · Observed {fmtDate(r.observed_at)}
                </div>
              </li>
            ))}
          </ol>
        ) : <Empty>No events yet.</Empty>}
      </Loaded>
    </Panel>
  );
}

// Node colours come from the theme: the workspace accent for companies and
// neutral or semantic tones for everything else.
const NODE_TONES = [
  ["company", "Company", "var(--brand)"], ["person", "Person", "var(--ink-2)"], ["advisor", "Advisor", "var(--warn)"],
  ["investor", "Investor", "var(--ok)"], ["employer", "Employer", "var(--faint)"], ["university", "University", "var(--violet)"],
];
const NODE_FILL = Object.fromEntries(NODE_TONES.map(([k, , c]) => [k, c]));

function nodeHref(n) {
  if (!n.entity_id) return "";
  if (n.kind === "company") return `#companies/${n.entity_id}`;
  if (["person", "advisor", "investor"].includes(n.kind)) return `#founders/${n.entity_id}`;
  return "";
}

function RelationshipGraph({ data, centerId }) {
  const nodes = data?.nodes || [];
  const edges = data?.edges || [];
  if (nodes.length <= 1) return <Empty>No relationships recorded yet.</Empty>;
  const width = 880;
  const height = 520;
  const cx = width / 2;
  const cy = height / 2;
  const others = nodes.filter((n) => n.id !== centerId);
  const pos = { [centerId]: [cx, cy] };
  const ring = (list, radius, offset = 0) => list.forEach((n, i) => {
    const angle = (2 * Math.PI * i) / Math.max(1, list.length) + offset;
    pos[n.id] = [cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)];
  });
  const direct = new Set(edges.filter((e) => e.from === centerId || e.to === centerId).map((e) => (e.from === centerId ? e.to : e.from)));
  ring(others.filter((n) => direct.has(n.id)), 170);
  ring(others.filter((n) => !direct.has(n.id)), 240, 0.3);
  return (
    <>
      <div className="graph">
        <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Relationship graph">
          {edges.map((e, i) => pos[e.from] && pos[e.to] && (
            <g key={i}>
              <line x1={pos[e.from][0]} y1={pos[e.from][1]} x2={pos[e.to][0]} y2={pos[e.to][1]} style={{ stroke: "var(--line)", strokeWidth: 1.2 }} />
              <text x={(pos[e.from][0] + pos[e.to][0]) / 2} y={(pos[e.from][1] + pos[e.to][1]) / 2} style={{ fill: "var(--faint)", fontSize: 9 }}>{humanize(e.type)}</text>
            </g>
          ))}
          {nodes.map((n) => {
            const p = pos[n.id];
            if (!p) return null;
            const center = n.id === centerId;
            const href = nodeHref(n);
            const body = (
              <>
                <circle cx={p[0]} cy={p[1]} r={center ? 12 : 7} style={{ fill: NODE_FILL[n.kind] || "var(--faint)", stroke: "var(--panel)", strokeWidth: 2 }} />
                <text x={p[0] + (center ? 16 : 11)} y={p[1] + 4} style={{ fill: "var(--ink-2)", fontSize: center ? 13 : 11, fontWeight: center ? 700 : 500 }}>{String(n.label).slice(0, 28)}</text>
              </>
            );
            return href && !center
              ? <a key={n.id} href={href} aria-label={`Open ${n.label}`}>{body}</a>
              : <g key={n.id}>{body}</g>;
          })}
        </svg>
      </div>
      <div className="graph-legend">
        {NODE_TONES.map(([k, text, color]) => <span key={k}><i style={{ background: color }} />{text}</span>)}
      </div>
    </>
  );
}

function GraphPanel({ entityType, entityId }) {
  const [depth, setDepth] = useState(1);
  const g = useIntel(`/api/intel/entities/${entityType}/${entityId}/graph?depth=${depth}`);
  return (
    <Panel title="Relationships" subtitle="People, companies, employers, schools and investors connected on record."
      actions={<Segmented options={[[1, "Direct"], [2, "Two hops"]]} value={depth} onChange={setDepth} />}>
      <Loaded state={g} lines={4}>{(data) => <RelationshipGraph data={data} centerId={`${entityType}:${entityId}`} />}</Loaded>
    </Panel>
  );
}

function EvaluationItem({ e }) {
  const ratings = Object.entries(e.ratings || {});
  return (
    <div className="signal-item">
      <div className="signal-top">
        <span className="signal-title">{e.display_name || e.member_id}</span>
        <Badge>{humanize(e.verdict)}</Badge>
        {e.blind && <Badge tone="violet" title="First judgement made without seeing scores">blind</Badge>}
      </div>
      {ratings.length > 0 && (
        <div className="secondary-text">{ratings.map(([k, v]) => `${humanize(k)} ${v === "insufficient_information" ? "n/a" : v}`).join(" · ")}</div>
      )}
      {e.rejection_reasons?.length > 0 && <div className="secondary-text">Reasons: {e.rejection_reasons.map(humanize).join(", ")}</div>}
      {e.notes && <div className="signal-copy prewrap">{e.notes}</div>}
      <div className="meta-row">
        <span>Revision {e.revision}</span>
        <span>{fmtDate(e.updated_at)}</span>
        {e.confidence && <span>Confidence {e.confidence}/5</span>}
      </div>
    </div>
  );
}

function NotesPanel({ entityType, entityId, data, onChanged, member }) {
  const [body, setBody] = useState("");
  const action = useAction();
  const evaluations = data.team_evaluations || [];
  const comments = data.comments || [];
  const add = () => action.run(() => call("/api/intel/comments", { method: "POST", body: { entity_type: entityType, entity_id: entityId, body } }), "Comment added").then((r) => {
    if (r) {
      setBody("");
      onChanged();
    }
  });
  return (
    <Panel title="Evaluations & notes" subtitle="Private to this workspace."
      actions={<a className="button small" href={`#${reviewPath(entityType, entityId)}`}>{data.my_evaluation ? "Edit mine" : "Evaluate"}</a>}>
      {evaluations.length
        ? <div className="signal-list">{evaluations.map((e) => <EvaluationItem key={e.evaluation_id} e={e} />)}</div>
        : <Quiet>No evaluations yet.</Quiet>}
      {comments.length > 0 && (
        <div className="signal-list bordered">
          {comments.map((c) => (
            <div className="signal-item" key={c.comment_id}>
              <div className="signal-top"><span className="signal-title">{c.display_name}</span><span className="secondary-text">{fmtDate(c.created_at)}</span></div>
              <div className="signal-copy prewrap">{c.body}</div>
            </div>
          ))}
        </div>
      )}
      {canDo(member, "comment") && (
        <div className="panel-body stacked bordered">
          <Field label="Add a comment">
            <textarea className="textarea" value={body} onChange={(e) => setBody(e.target.value)} placeholder="Visible to everyone in this workspace" />
          </Field>
          <div className="form-actions"><button type="button" className="button small primary" disabled={!body.trim() || action.busy} onClick={add}>Add comment</button></div>
          {action.feedback}
        </div>
      )}
    </Panel>
  );
}

function useOutreachDraft(entityType, entityId) {
  const [editing, setEditing] = useState(null);
  const action = useAction();
  const start = () => action.run(() => call("/api/intel/outreach", { method: "POST", body: { entity_type: entityType, entity_id: entityId } }))
    .then((r) => r && setEditing(r));
  return { editing, open: setEditing, close: () => setEditing(null), start, busy: action.busy, feedback: action.feedback };
}

function OutreachPanel({ rows, outreach, canStart }) {
  return (
    <Panel title="Outreach" subtitle="Drafts are never sent from here."
      actions={canStart ? <button type="button" className="button small" onClick={outreach.start} disabled={outreach.busy}><Send size={13} /> Draft</button> : null}>
      {rows?.length ? (
        <ul className="mini-list">
          {rows.map((o) => (
            <MiniRow key={o.outreach_id} onClick={() => outreach.open(o)} title={o.full_name || o.company_name || "Outreach"}
              sub={[o.display_name, fmtDate(o.updated_at)].filter(Boolean).join(" · ")}
              right={<Badge tone={OUTREACH_TONE[o.status] ?? "muted"}>{humanize(o.status)}</Badge>} />
          ))}
        </ul>
      ) : <Quiet>No outreach recorded in this workspace.</Quiet>}
    </Panel>
  );
}

function ActionsPanel({ entityType, entityId, data, onChanged, member }) {
  const action = useAction();
  const collections = useIntel("/api/intel/collections");
  const [collection, setCollection] = useState("");
  const recompute = () => action.run(() => call(`/api/intel/entities/${entityType}/${entityId}/recompute`, { method: "POST" }), "Signals re-detected and scores recalculated.")
    .then((r) => r && onChanged());
  const crawl = () => action.run(() => call(`/api/intel/companies/${entityId}/crawl`, { method: "POST" }), (r) => `Deep crawl queued (job ${r.job_id}).`);
  const enrich = () => action.run(() => call(`/api/intel/people/${entityId}/enrich`, { method: "POST" }), (r) => `Enrichment: ${humanize(r.state)}${r.reason ? ` — ${humanize(r.reason)}` : ""}`);
  const addTo = () => action.run(() => call(`/api/intel/collections/${collection}/items`, { method: "POST", body: { entity_type: entityType, entity_id: entityId } }), "Added to collection.");
  return (
    <Panel title="Actions">
      <div className="panel-body stacked">
        <div className="actions start">
          <button type="button" className="button small" disabled={action.busy || !canDo(member, "evaluate")} onClick={recompute}><RefreshCw size={14} /> Recompute</button>
          {entityType === "company"
            ? <button type="button" className="button small" disabled={action.busy || !canDo(member, "run_jobs")} onClick={crawl}>Deep crawl website</button>
            : <button type="button" className="button small" disabled={action.busy || !canDo(member, "run_jobs")} onClick={enrich}>Enrich profile</button>}
          <a className="button small" href={`#${reviewPath(entityType, entityId)}`}>{data.my_evaluation ? "Edit evaluation" : "Open review"}</a>
          {entityType === "company" && member?.system_admin && data.primary_domain && (
            <a className="button small" href="#landscape"
              onClick={() => { try { sessionStorage.setItem("landscape_prefill", `https://${data.primary_domain}`); } catch { /* prefill is optional */ } }}>
              Competitor workbook
            </a>
          )}
        </div>
        <div className="filter-row">
          <select className="select grow" aria-label="Collection" value={collection} onChange={(e) => setCollection(e.target.value)}>
            <option value="">Add to collection…</option>
            {(collections.data?.rows || []).map((c) => <option key={c.collection_id} value={c.collection_id}>{c.name}</option>)}
          </select>
          <button type="button" className="button small" disabled={!collection || action.busy || !canDo(member, "curate")} onClick={addTo}><FolderPlus size={14} /> Add</button>
        </div>
        {action.feedback}
      </div>
    </Panel>
  );
}

function TeamPanel({ team, linkable = true }) {
  const list = team || [];
  return (
    <Panel title="Founders & team" subtitle={list.length ? `${list.length} on record` : undefined}>
      {list.length ? (
        <ul className="team-list">
          {list.map((m) => (
            <li key={m.person_id} onClick={linkable ? () => go(`founders/${m.person_id}`) : undefined} className={linkable ? "" : "static"}>
              <Avatar name={m.full_name} />
              <div className="who">
                {linkable ? <a href={`#founders/${m.person_id}`} onClick={stop}><strong>{m.full_name}</strong></a> : <strong>{m.full_name}</strong>}
                <span className="sub">{m.title || m.headline || humanize(m.relationship_type)}</span>
                {has(m.confidence) && <span className="sub">{pct(m.confidence)} confidence · {humanize(m.verification)}</span>}
              </div>
              <div className="end">
                <RoleTag role={m.relationship_type} />
                {has(m.quality_score) || m.quality_state ? <Score value={m.quality_score} state={m.quality_state} /> : null}
                {m.linkedin_url && <a className="link-button" href={m.linkedin_url} {...EXT} onClick={stop}>LinkedIn ↗</a>}
              </div>
            </li>
          ))}
        </ul>
      ) : <Quiet>No people identified yet. A deep crawl looks for team and founder pages.</Quiet>}
    </Panel>
  );
}

function FundingPanel({ funding }) {
  const list = funding || [];
  return (
    <Panel title="Funding">
      {list.length ? (
        <ol className="timeline">
          {list.map((f, i) => {
            const investors = parseList(f.investors_json);
            const secNotice = f.source === "sec_form_d";
            return (
              <li key={f.funding_id || i}>
                <div className="timeline-title">{secNotice ? "Form D offering notice" : humanize(f.round_type) || "Round"}
                  {f.amount_usd ? ` · ${money(f.amount_usd)}${secNotice ? " reported sold" : ""}` : ""}</div>
                {secNotice && f.offering_amount_usd ? <div className="timeline-org">Offering size {money(f.offering_amount_usd)}</div> : null}
                {investors.length > 0 && <div className="timeline-org">{investors.join(", ")}</div>}
                <div className="timeline-when">
                  {f.announced_on ? fmtDate(f.announced_on) : "date unknown"}
                  {f.source && <> · {f.source_url ? <a className="link-button" href={f.source_url} {...EXT}>{humanize(f.source)}</a> : humanize(f.source)}</>}
                </div>
              </li>
            );
          })}
        </ol>
      ) : <Quiet>No funding on record. Unknown, not confirmed unfunded.</Quiet>}
    </Panel>
  );
}

function DomainPanel({ domain }) {
  return (
    <Panel title="Domain history" subtitle={domain?.domain}>
      {domain ? (
        <div className="panel-body">
          <KV rows={[
            ["Registered (RDAP)", fmtDate(domain.registered_at)],
            ["First certificate", fmtDate(domain.first_cert_issued_at)],
            ["First CT event seen", fmtDate(domain.first_ct_observed_at)],
            ["First in zone file", fmtDate(domain.first_zone_seen_at)],
            ["First live website", fmtDate(domain.first_live_at)],
            ["First substantive site", fmtDate(domain.first_substantive_at)],
            ["Found by platform", fmtDate(domain.first_platform_seen_at)],
            ["Last meaningful update", fmtDate(domain.last_meaningful_update_at)],
            domain.website_status ? ["Website status", humanize(domain.website_status)] : null,
            domain.redirects_to ? ["Redirects to", domain.redirects_to] : null,
          ]} />
        </div>
      ) : <Quiet>No domain on record.</Quiet>}
    </Panel>
  );
}

function TabbedPanel({ title, subtitle, tabs }) {
  const available = tabs.filter(Boolean);
  const [tab, setTab] = useState((available.find(([, , count]) => count > 0) || available[0])?.[0] || "");
  const current = available.find(([id]) => id === tab) || available[0];
  return (
    <Panel title={title} subtitle={subtitle}>
      <div className="panel-tabs"><Tabs tabs={available.map(([id, text, count]) => [id, text, count])} value={current?.[0]} onChange={setTab} /></div>
      {current?.[3]()}
    </Panel>
  );
}

function SimpleTable({ head, rows, empty = "Nothing on record." }) {
  if (!rows.length) return <Quiet>{empty}</Quiet>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
  );
}

function CompanySources({ c }) {
  const observations = c.observations || [];
  const crawls = c.crawls || [];
  const pages = c.pages || [];
  const identifiers = c.identifiers || [];
  return (
    <TabbedPanel title="Sources & provenance" subtitle="Where every fact on this page came from." tabs={[
      ["observations", "Discovery", observations.length, () => (
        <SimpleTable head={["Source", "Event", "Event date", "Discovered", "Confidence", "Link"]} rows={observations.map((o) => (
          <tr key={o.observation_id}>
            <td className="primary-text">{humanize(o.provider)}</td><td>{humanize(o.event_type)}</td><td>{fmtDate(o.event_at)}</td>
            <td>{fmtDate(o.discovered_at)}</td><td>{pct(o.confidence)}</td>
            <td>{o.original_url ? <a className="link-button" href={o.original_url} {...EXT}>Open ↗</a> : "—"}</td>
          </tr>
        ))} />
      )],
      ["crawls", "Website crawls", crawls.length, () => (
        <SimpleTable head={["Started", "Reason", "Status", "Pages", "People", "LinkedIn", "Error"]} rows={crawls.map((w) => (
          <tr key={w.crawl_id}>
            <td>{fmtDate(w.created_at)}</td><td>{humanize(w.reason)}</td><td><Badge tone={w.status === "failed" ? "bad" : w.status === "succeeded" ? "ok" : "muted"}>{humanize(w.status)}</Badge></td>
            <td>{w.pages_fetched}</td><td>{w.people_found}</td><td>{w.linkedin_found}</td><td className="secondary-text">{w.error}</td>
          </tr>
        ))} />
      )],
      ["pages", "Pages captured", pages.length, () => (
        <SimpleTable head={["Page", "Kind", "Title", "Fetched"]} rows={pages.map((p) => (
          <tr key={p.url + p.fetched_at}>
            <td><a className="link-button truncate" href={p.url} {...EXT}>{p.url}</a></td><td>{humanize(p.page_kind)}</td><td>{p.title}</td><td>{fmtDate(p.fetched_at)}</td>
          </tr>
        ))} />
      )],
      ["identifiers", "Identifiers", identifiers.length, () => (
        identifiers.length ? <div className="panel-body"><KV rows={identifiers.map((i) => [i.scheme, <>{i.value} <span className="secondary-text">{i.source}</span></>])} /></div> : <Quiet>No identifiers.</Quiet>
      )],
    ]} />
  );
}

function PersonSources({ p }) {
  const identifiers = p.identifiers || [];
  const extractions = p.extractions || [];
  const enrichment = p.enrichment || [];
  const observations = p.observations || [];
  return (
    <TabbedPanel title="Sources & provenance" subtitle="Where every fact on this page came from." tabs={[
      ["identifiers", "Identifiers", identifiers.length, () => (
        identifiers.length ? (
          <div className="panel-body">
            <KV rows={identifiers.map((i) => [i.scheme, <>{i.value} <span className="secondary-text">{i.verified ? "verified" : "unverified"} · {i.source}</span></>])} />
          </div>
        ) : <Quiet>No identifiers.</Quiet>
      )],
      ["extractions", "Website extractions", extractions.length, () => (
        <SimpleTable head={["Name / title", "Role", "LinkedIn association", "Method", "Evidence", "Source"]} rows={extractions.map((x, i) => (
          <tr key={i}>
            <td>{x.full_name}<div className="secondary-text">{x.title}</div></td>
            <td>{humanize(x.role)}<div className="secondary-text">{pct(x.role_confidence)}</div></td>
            <td>{humanize(x.linkedin_association) || "—"}<div className="secondary-text truncate">{x.linkedin_url}</div></td>
            <td>{humanize(x.method)}</td><td className="secondary-text">{x.evidence}</td>
            <td>{x.source_url ? <a className="link-button" href={x.source_url} {...EXT}>Page ↗</a> : "—"}</td>
          </tr>
        ))} />
      )],
      ["discovery", "Discovery", observations.length, () => (
        <SimpleTable head={["Provider", "Evidence", "Event date", "Observed"]} rows={observations.map((o) => (
          <tr key={o.observation_id}>
            <td>{humanize(o.provider)}</td>
            <td>{o.original_url ? <a className="link-button" href={o.original_url} {...EXT}>{humanize(o.event_type)} ↗</a>
              : humanize(o.event_type)}</td>
            <td>{fmtDate(o.event_at)}</td><td>{fmtDate(o.discovered_at)}</td>
          </tr>
        ))} />
      )],
      ["enrichment", "Enrichment", enrichment.length, () => (
        <SimpleTable head={["Provider", "State", "Last enriched", "Next refresh", "Runs", "Cost"]} empty="Enrichment not requested." rows={enrichment.map((e) => (
          <tr key={e.provider}>
            <td className="primary-text">{e.provider}</td>
            <td><Badge tone={enrichTone(e.state)}>{humanize(e.state)}</Badge>{e.failure_reason && <div className="secondary-text">{e.failure_reason}</div>}</td>
            <td>{fmtDate(e.last_enriched_at)}</td><td>{fmtDate(e.next_refresh_at)}</td><td>{e.enrichment_count}×</td><td>{usd(e.actual_cost_usd)}</td>
          </tr>
        ))} />
      )],
    ]} />
  );
}

/* --------------------------------------------------------- company profile */

export function CompanyDetail(props) {
  return <CompanyProfile key={props.id} {...props} />;
}

function CompanyProfile({ id, member }) {
  const d = useIntel(`/api/intel/companies/${id}`);
  const outreach = useOutreachDraft("company", id);
  if (d.loading && !d.data) return <Loading lines={6} />;
  if (d.error && !d.data) return <><Crumbs to="companies" label="Companies" current="Not found" /><Notice tone="error">{d.error}</Notice></>;
  const c = d.data;
  const name = c.name || c.primary_domain || "Unnamed company";
  const domain = (c.domains || []).find((x) => x.domain === c.primary_domain) || (c.domains || [])[0];
  const hq = [c.hq_city, c.hq_region, c.hq_country].filter(Boolean).join(", ");
  const sectors = (c.sectors || []).length ? c.sectors : c.sector ? [c.sector] : [];
  return (
    <div className="profile-page">
      <Crumbs to="companies" label="Companies" current={name} />
      {c.status === "disqualified" && (
        <Notice tone="warn">
          Off every list: {c.disqualified_reason === "website_unreachable" ? "its website has not loaded in two attempts" : humanize(c.disqualified_reason)}.
          {" "}Leave a note or an evaluation to keep it.
        </Notice>
      )}
      <section className="profile-hero">
        <Avatar name={name} kind="company" size="large" />
        <div className="profile-identity">
          <h1>{name}</h1>
          <div className="profile-headline">{c.description || <span className="secondary-text">No description captured yet. A deep crawl reads the website.</span>}</div>
          <div className="profile-meta">
            {c.primary_domain && <a href={`https://${c.primary_domain}`} {...EXT}>{c.primary_domain}</a>}
            {hq && <span>{hq}</span>}
            {c.founded_on && <span>Founded {c.founded_on}</span>}
            {c.funding_stage && <span>{humanize(c.funding_stage)}</span>}
            <span>First seen {fmtDate(c.first_observed_at || c.created_at)}</span>
            {c.status && c.status !== "active" && <Badge tone="bad">{humanize(c.status)}</Badge>}
          </div>
          {sectors.length > 0 && <div className="tag-row hero-tags">{sectors.map((s) => <span className="tag" key={s}>{humanize(s)}</span>)}</div>}
          <div className="profile-links">
            <a className="button primary" href={`#${reviewPath("company", id)}`}>{c.my_evaluation ? "Edit my evaluation" : "Evaluate"}</a>
            {canDo(member, "outreach") && <button type="button" className="button" onClick={outreach.start} disabled={outreach.busy}><Send size={14} /> Draft outreach</button>}
            {c.primary_domain && <a className="button" href={`https://${c.primary_domain}`} {...EXT}>Website <ExternalLink size={14} /></a>}
          </div>
          {outreach.feedback}
        </div>
        <ProfileScores items={[
          ["Quality", <Score big value={c.quality_score} state={c.quality_state} />],
          ["Temperature", <Score big value={c.temperature_score} state={c.temperature_state} />],
          ["Founding team", <Score big value={c.team_score} state={has(c.team_score) ? undefined : "not_scored"} />],
          ["Data confidence", <Score big value={c.data_confidence} state={has(c.data_confidence) ? undefined : "not_scored"} />, confidenceTitle(c.scores)],
        ]} />
      </section>
      <div className="profile-grid">
        <div className="profile-main">
          <SignalsPanel signals={c.signals} />
          <ScoreExplain scores={c.scores} entityType="company" entityId={id} />
          <MandateFit evaluations={c.mandate_evaluations} />
          <TimelinePanel entityType="company" entityId={id} />
          <GraphPanel entityType="company" entityId={id} />
          <CompanySources c={c} />
        </div>
        <aside className="profile-side">
          <TeamPanel team={c.team} />
          <Panel title="Profile">
            <div className="panel-body">
              <KV rows={[
                ["Sectors", sectors.map(humanize).join(", ")],
                ["Business model", humanize(c.business_model)],
                ["Customers", (c.customer_types || []).map(humanize).join(", ")],
                ["Technology", (c.technology || []).map(humanize).join(", ")],
                ["Product maturity", humanize(c.product_maturity)],
                ["Headquarters", hq],
                ["Founded", c.founded_on],
                ["Funding stage", humanize(c.funding_stage)],
                ["Total raised", money(c.total_raised_usd)],
                ["Completeness", pct(c.data_completeness)],
                ["Provenance", humanize(c.provenance)],
                ["Last enriched", fmtDate(c.last_enriched_at)],
                ["Kept", c.retention?.kept ? "Yes, reviewed by your team"
                  : c.retention?.enabled ? `Deleted ${fmtDate(c.retention.deletes_at)} unless reviewed` : "—"],
              ]} />
            </div>
          </Panel>
          <DomainPanel domain={domain} />
          <FundingPanel funding={c.funding} />
          <NotesPanel entityType="company" entityId={id} data={c} onChanged={d.reload} member={member} />
          <OutreachPanel rows={c.outreach} outreach={outreach} canStart={canDo(member, "outreach")} />
          <ActionsPanel entityType="company" entityId={id} data={c} onChanged={d.reload} member={member} />
        </aside>
      </div>
      {outreach.editing && <OutreachEditor record={outreach.editing} onClose={() => { outreach.close(); d.reload(); }} />}
    </div>
  );
}

/* ---------------------------------------------------------- person profile */

export function PersonDetail(props) {
  return <PersonProfile key={props.id} {...props} />;
}

function PersonProfile({ id, member }) {
  const d = useIntel(`/api/intel/people/${id}`);
  const outreach = useOutreachDraft("person", id);
  if (d.loading && !d.data) return <Loading lines={6} />;
  if (d.error && !d.data) return <><Crumbs to="founders" label="Founders" current="Not found" /><Notice tone="error">{d.error}</Notice></>;
  const p = d.data;
  const companies = [...(p.companies || [])].sort((a, b) => Number(b.confidence || 0) - Number(a.confidence || 0));
  const primary = companies[0];
  const companyNames = Object.fromEntries(companies.map((c) => [c.company_id, c.company_name || c.primary_domain]));
  const employment = p.employment || [];
  const education = p.education || [];
  const publications = p.publications || [];
  const achievements = p.achievements || [];
  const careerEvents = p.career_events || [];
  return (
    <div className="profile-page">
      <Crumbs to="founders" label="Founders" current={p.full_name} />
      <section className="profile-hero">
        <Avatar name={p.full_name} size="large" />
        <div className="profile-identity">
          <h1>{p.full_name}</h1>
          {p.headline && <div className="profile-headline">{p.headline}</div>}
          <div className="profile-meta">
            {primary && (
              <span><RoleTag role={primary.relationship_type} /> <a href={`#companies/${primary.company_id}`}>{primary.company_name || primary.primary_domain}</a></span>
            )}
            {p.location && <span>{p.location}</span>}
            <span>Added {fmtDate(p.created_at)}</span>
            {p.status && p.status !== "active" && <Badge tone="bad">{humanize(p.status)}</Badge>}
          </div>
          <div className="profile-links">
            <a className="button primary" href={`#${reviewPath("person", id)}`}>{p.my_evaluation ? "Edit my evaluation" : "Evaluate"}</a>
            {canDo(member, "outreach") && <button type="button" className="button" onClick={outreach.start} disabled={outreach.busy}><Send size={14} /> Draft outreach</button>}
            {p.linkedin_url && <a className="button" href={p.linkedin_url} {...EXT}>LinkedIn <ExternalLink size={14} /></a>}
          </div>
          {outreach.feedback}
        </div>
        <ProfileScores items={[
          ["Quality", <Score big value={p.quality_score} state={p.quality_state} />],
          ["Temperature", <Score big value={p.temperature_score} state={p.temperature_state} />],
          ["Data confidence", <Score big value={p.data_confidence} state={has(p.data_confidence) ? undefined : "not_scored"} />, confidenceTitle(p.scores)],
          ["Completeness", <span className="score-big">{pct(p.data_completeness)}</span>],
        ]} />
      </section>
      <div className="profile-grid">
        <div className="profile-main">
          {p.biography && <Panel title="About"><p className="panel-body prewrap about">{p.biography}</p></Panel>}
          <SignalsPanel signals={p.signals} />
          <ScoreExplain scores={p.scores} entityType="person" entityId={id} />
          <MandateFit evaluations={p.mandate_evaluations} companyNames={companyNames} />
          <TimelinePanel entityType="person" entityId={id} />
          <GraphPanel entityType="person" entityId={id} />
          <PersonSources p={p} />
        </div>
        <aside className="profile-side">
          <Panel title="Companies" subtitle={companies.length ? undefined : "Still rankable as a founder without one."}>
            {companies.length ? (
              <ul className="mini-list">
                {companies.map((c) => (
                  <MiniRow key={c.company_id} href={`#companies/${c.company_id}`} avatar={<Avatar name={c.company_name || c.primary_domain} kind="company" />}
                    title={c.company_name || c.primary_domain} sub={[c.title, c.primary_domain, `${pct(c.confidence)} confidence`].filter(Boolean).join(" · ")}
                    right={<RoleTag role={c.relationship_type} />} />
                ))}
              </ul>
            ) : <Quiet>No known company.</Quiet>}
          </Panel>
          <Panel title="Experience">
            {employment.length ? (
              <ol className="timeline">
                {employment.map((e) => (
                  <li key={e.employment_id} className={e.is_current ? "" : "muted"}>
                    <div className="timeline-title">{e.title || "Role"}</div>
                    <div className="timeline-org">{e.organization}</div>
                    <div className="timeline-when">
                      {[fmtMonth(e.start_date) || "start unknown", e.is_current ? "Present" : fmtMonth(e.end_date) || "end unknown"].join(" – ")} · {humanize(e.verification)}
                    </div>
                  </li>
                ))}
              </ol>
            ) : <Quiet>Not enriched yet.</Quiet>}
          </Panel>
          <Panel title="Education">
            {education.length ? (
              <ol className="timeline">
                {education.map((e) => (
                  <li key={e.education_id}>
                    <div className="timeline-title">{e.institution}</div>
                    {(e.degree || e.field_of_study) && <div className="timeline-org">{[e.degree, e.field_of_study].filter(Boolean).join(", ")}</div>}
                    <div className="timeline-when">{[e.start_year, e.end_year].filter(Boolean).join(" – ") || "dates unknown"} · {humanize(e.verification)}</div>
                  </li>
                ))}
              </ol>
            ) : <Quiet>Not enriched yet.</Quiet>}
          </Panel>
          <Panel title="Research & achievements">
            {publications.length || achievements.length ? (
              <ul className="mini-list">
                {publications.map((x) => (
                  <MiniRow key={x.publication_id} href={x.url || undefined} external title={x.title} sub={[x.venue, x.year].filter(Boolean).join(" · ")} right={<Badge tone="muted">Paper</Badge>} />
                ))}
                {achievements.map((x) => (
                  <MiniRow key={x.achievement_id} href={x.url || undefined} external title={x.title} sub={[humanize(x.kind), x.issuer, x.year].filter(Boolean).join(" · ")} right={<Badge tone="muted">{humanize(x.verification)}</Badge>} />
                ))}
              </ul>
            ) : <Quiet>None on record. Unknown, not confirmed absent.</Quiet>}
          </Panel>
          {careerEvents.length > 0 && (
            <Panel title="Career events">
              <ol className="timeline">
                {careerEvents.map((e) => (
                  <li key={e.event_id} className={e.event_at ? "" : "muted"}>
                    <div className="timeline-title">{humanize(e.event_type)}</div>
                    {(e.detail?.organization || e.detail?.to || e.detail?.title) && <div className="timeline-org">{e.detail.organization || e.detail.to || e.detail.title}</div>}
                    <div className="timeline-when">Happened <strong>{e.event_at ? fmtDate(e.event_at) : "date unknown"}</strong> · Detected {fmtDate(e.detected_at)}</div>
                  </li>
                ))}
              </ol>
            </Panel>
          )}
          <Panel title="Profile">
            <div className="panel-body">
              <KV rows={[
                ["Location", p.location],
                ["Aliases", (p.aliases || []).join(", ")],
                ["Completeness", pct(p.data_completeness)],
                ["Provenance", humanize(p.provenance)],
                ["First observed", fmtDate(p.first_observed_at)],
              ]} />
            </div>
          </Panel>
          <NotesPanel entityType="person" entityId={id} data={p} onChanged={d.reload} member={member} />
          <OutreachPanel rows={p.outreach} outreach={outreach} canStart={canDo(member, "outreach")} />
          <ActionsPanel entityType="person" entityId={id} data={p} onChanged={d.reload} member={member} />
        </aside>
      </div>
      {outreach.editing && <OutreachEditor record={outreach.editing} onClose={() => { outreach.close(); d.reload(); }} />}
    </div>
  );
}

/* ------------------------------------------------------------------ review */

const INSUFFICIENT = "insufficient_information";
const PROSPECT_PREFS = "intelProspects";

export function Prospects() {
  const saved = readStore("session", PROSPECT_PREFS, {}) || {};
  const [entityType, setEntityType] = useState(saved.entityType === "person" ? "person" : "company");
  const [mandateId, setMandateId] = useState(saved.mandateId || "");
  useEffect(() => writeStore("session", PROSPECT_PREFS, { entityType, mandateId }), [entityType, mandateId]);
  const mandates = useIntel("/api/intel/mandates");
  const q = useIntel(`/api/intel/review/queue?entity_type=${entityType}&mandate_id=${entityType === "company" ? mandateId : ""}`);
  const rows = q.data?.rows || [];
  const isCompany = entityType === "company";
  return (
    <>
      <PageHead
        eyebrow="Review"
        title="Prospects"
        description="Everything you have not reviewed yet, best first. About one in five is drawn at random from lower ranks, so your verdicts are not just what the ranking already liked."
        actions={rows.length ? <a className="button primary" href={`#${reviewPath(rows[0].entity_type, rows[0].entity_id)}`}>Start reviewing <ArrowUpRight size={15} /></a> : null}
      />
      <div className="card-toolbar">
        <div className="group">
          <Segmented options={[["company", "Companies", Building2], ["person", "Founders", UserRound]]} value={entityType} onChange={setEntityType} />
          {isCompany && (
            <select className="select" aria-label="Ranking" value={mandateId} onChange={(e) => setMandateId(e.target.value)}>
              <option value="">Ranked by company quality</option>
              {(mandates.data?.rows || []).map((m) => <option key={m.mandate_id} value={m.mandate_id}>Ranked by {m.name}</option>)}
            </select>
          )}
        </div>
        {q.data && <span className="secondary-text">{fmtNum(rows.length)} waiting</span>}
      </div>
      <Panel>
        <Loaded state={q} lines={6}>
          {() => rows.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th className="num">#</th><th>{isCompany ? "Company" : "Founder"}</th><th>Why it is here</th><th /></tr></thead>
              <tbody>{rows.map((r, i) => (
                <tr key={r.entity_id} className="clickable" onClick={() => go(reviewPath(r.entity_type, r.entity_id))}>
                  <td className="num secondary-text">{i + 1}</td>
                  <td>
                    <div className="name-cell">
                      <Avatar name={r.label} kind={isCompany ? "company" : "person"} size="small" />
                      <a className="primary-text" href={`#${reviewPath(r.entity_type, r.entity_id)}`} onClick={stop}>{r.label || r.entity_id}</a>
                    </div>
                  </td>
                  <td>{r.queue === "exploration"
                    ? <Badge tone="violet" title="Drawn at random from lower ranks to limit selection bias">Exploration</Badge>
                    : <Badge tone="muted">Ranked</Badge>}</td>
                  <td className="num"><span className="link-button">Review <ChevronRight size={14} /></span></td>
                </tr>
              ))}</tbody>
            </table></div>
          ) : <Empty title="All caught up">Nothing is waiting for your review.</Empty>}
        </Loaded>
      </Panel>
    </>
  );
}

export function ReviewView(props) {
  return <Review key={`${props.entityType}/${props.entityId}`} {...props} />;
}

function ChoiceGroup({ label, hint, children }) {
  return (
    <div className="field" role="group" aria-label={label}>
      <span>{label}{hint && <span className="hint"> · {hint}</span>}</span>
      {children}
    </div>
  );
}

function ReviewProfile({ entityType, profile, revealed }) {
  if (entityType === "company") {
    return (
      <>
        <Panel title="Profile" subtitle={profile.primary_domain}>
          <div className="panel-body stacked">
            {profile.description ? <p className="signal-copy" style={{ margin: 0 }}>{profile.description}</p> : <span className="secondary-text">No description captured.</span>}
            <KV rows={[
              ["Sectors", (profile.sectors || []).map(humanize).join(", ") || humanize(profile.sector)],
              ["Customers", (profile.customer_types || []).map(humanize).join(", ")],
              ["Business model", humanize(profile.business_model)],
              ["Product maturity", humanize(profile.product_maturity)],
              ["HQ country", profile.hq_country],
              ["Founded", profile.founded_on],
              ["Funding stage", humanize(profile.funding_stage)],
              ["Funding", (profile.funding || []).map((f) => `${humanize(f.round_type)} ${money(f.amount_usd)} ${fmtDate(f.announced_on)}`).join("; ")],
              ["Completeness", pct(profile.data_completeness)],
              ["First observed", fmtDate(profile.first_observed_at)],
            ]} />
          </div>
        </Panel>
        <TeamPanel team={profile.team} linkable={revealed} />
      </>
    );
  }
  const companies = profile.companies || [];
  return (
    <>
      <Panel title="Profile" subtitle={profile.headline}>
        <div className="panel-body stacked">
          {profile.biography && <p className="signal-copy prewrap" style={{ margin: 0 }}>{profile.biography}</p>}
          <KV rows={[
            ["Location", profile.location],
            ["LinkedIn", profile.linkedin_url ? <a className="link-button" href={profile.linkedin_url} {...EXT}>Open profile ↗</a> : ""],
            ["Companies", companies.length ? companies.map((c, i) => (
              <React.Fragment key={c.company_id}>
                {i > 0 && ", "}
                {revealed ? <a className="link-button" href={`#companies/${c.company_id}`}>{c.company_name}</a> : c.company_name}
                {` (${humanize(c.relationship_type)})`}
              </React.Fragment>
            )) : ""],
            ["Aliases", (profile.aliases || []).join(", ")],
            ["Completeness", pct(profile.data_completeness)],
          ]} />
        </div>
      </Panel>
      <Panel title="Experience & education">
        {(profile.employment || []).length || (profile.education || []).length ? (
          <ol className="timeline">
            {(profile.employment || []).map((e, i) => (
              <li key={`e${i}`} className={e.is_current ? "" : "muted"}>
                <div className="timeline-title">{e.title || "Role"}</div>
                <div className="timeline-org">{e.organization}</div>
                <div className="timeline-when">{[fmtMonth(e.start_date) || "start unknown", e.is_current ? "Present" : fmtMonth(e.end_date) || "end unknown"].join(" – ")} · {humanize(e.verification)}</div>
              </li>
            ))}
            {(profile.education || []).map((e, i) => (
              <li key={`d${i}`} className="muted">
                <div className="timeline-title">{e.institution}</div>
                <div className="timeline-org">{[e.degree, e.field_of_study].filter(Boolean).join(", ") || "Education"}</div>
                <div className="timeline-when">{e.end_year || "year unknown"} · {humanize(e.verification)}</div>
              </li>
            ))}
          </ol>
        ) : <Quiet>Not enriched yet.</Quiet>}
      </Panel>
    </>
  );
}

function Review({ entityType, entityId }) {
  const r = useIntel(`/api/intel/review/${entityType}/${entityId}`);
  const mandates = useIntel(entityType === "company" ? "/api/intel/mandates" : null);
  const prefs = readStore("session", PROSPECT_PREFS, {}) || {};
  const queueMandate = entityType === "company" && prefs.entityType === "company" ? prefs.mandateId || "" : "";
  const queue = useIntel(`/api/intel/review/queue?entity_type=${entityType}&mandate_id=${queueMandate}`);
  const [payload, setPayload] = useState(null);
  const [form, setForm] = useState(null);
  const action = useAction();
  const data = payload || r.data;
  useEffect(() => {
    if (!data || form) return;
    const mine = data.my_evaluation;
    setForm({
      ratings: mine?.ratings || {}, verdict: mine?.verdict || "", confidence: mine?.confidence || "",
      rejection_reasons: mine?.rejection_reasons || [], notes: mine?.notes || "", mandate_id: mine?.mandate_id || "",
    });
  }, [data]);
  if (r.loading && !r.data) return <Loading lines={6} />;
  if (r.error && !data) return <><Crumbs to="prospects" label="Prospects" current="Not found" /><Notice tone="error">{r.error}</Notice></>;
  if (!data || !form) return <Loading lines={6} />;
  const profile = data.profile || {};
  const name = profile.name || profile.full_name || profile.primary_domain || entityId;
  const criteria = data.rubric?.definition?.criteria || [];
  const revealed = Boolean(data.revealed);
  const rows = queue.data?.rows || [];
  const index = rows.findIndex((x) => x.entity_id === entityId);
  const prev = index > 0 ? rows[index - 1] : null;
  const next = index >= 0 ? rows[index + 1] : rows.find((x) => x.entity_id !== entityId);
  const setRating = (id, value) => setForm({ ...form, ratings: { ...form.ratings, [id]: value } });
  const toggleReason = (reason) => setForm({
    ...form,
    rejection_reasons: form.rejection_reasons.includes(reason) ? form.rejection_reasons.filter((x) => x !== reason) : [...form.rejection_reasons, reason],
  });
  const submit = () => action.run(() => call(`/api/intel/review/${entityType}/${entityId}`, {
    method: "POST",
    body: { ...form, confidence: form.confidence ? Number(form.confidence) : null },
  }), "Evaluation saved.").then((res) => res && setPayload(res));
  const rated = criteria.filter((c) => has(form.ratings[c.id])).length;
  return (
    <>
      <Crumbs to="prospects" label="Prospects" current={name} />
      <PageHead
        eyebrow={entityType === "company" ? "Company review" : "Founder review"}
        title={name}
        description={entityType === "company" ? profile.primary_domain : profile.headline}
        actions={revealed ? <a className="button" href={`#${entityPath(entityType, entityId)}`}>Open full profile <ArrowUpRight size={15} /></a> : null}
      />
      <div className="inline-bar">
        <span>
          {queue.loading && !queue.data ? "Loading your queue…"
            : index >= 0 ? `${index + 1} of ${rows.length} in your queue`
              : data.submitted ? "Reviewed. No longer in your queue." : `${rows.length} waiting in your queue`}
        </span>
        <div className="actions">
          {prev && <a className="button small" href={`#${reviewPath(prev.entity_type, prev.entity_id)}`}><ChevronLeft size={14} /> Previous</a>}
          {next
            ? <a className="button small" href={`#${reviewPath(next.entity_type, next.entity_id)}`}>Next: {next.label || "unnamed"} <ChevronRight size={14} /></a>
            : <a className="button small" href="#prospects">Back to queue</a>}
        </div>
      </div>
      {!revealed && (
        <Notice tone="info">
          <strong>Blind review.</strong> Scores, mandate fit and other investors’ verdicts stay hidden until you submit your own evaluation, so your judgement is independent.
        </Notice>
      )}
      <div className="review-grid">
        <div className="stack">
          <ReviewProfile entityType={entityType} profile={profile} revealed={revealed} />
          <SignalsPanel title="Evidence" subtitle="Observed signals: facts and dates only, no weights." signals={profile.evidence} />
          {revealed && data.scores && <ScoreExplain scores={data.scores} entityType={entityType} entityId={entityId} />}
          {revealed && (data.mandate_evaluations || []).length > 0 && <MandateFit evaluations={data.mandate_evaluations} />}
          {revealed && (
            <Panel title="Team evaluations" subtitle="Everyone in this workspace who has reviewed it.">
              {(data.team_evaluations || []).length
                ? <div className="signal-list">{data.team_evaluations.map((e) => <EvaluationItem key={e.evaluation_id} e={e} />)}</div>
                : <Quiet>No evaluations yet.</Quiet>}
              {(data.comments || []).length > 0 && (
                <div className="signal-list bordered">
                  {data.comments.map((c) => (
                    <div className="signal-item" key={c.comment_id}>
                      <div className="signal-top"><span className="signal-title">{c.display_name}</span><span className="secondary-text">{fmtDate(c.created_at)}</span></div>
                      <div className="signal-copy prewrap">{c.body}</div>
                    </div>
                  ))}
                </div>
              )}
            </Panel>
          )}
        </div>
        <Panel
          title={data.submitted ? "Your evaluation" : "Your independent evaluation"}
          subtitle={data.submitted ? "Saving again creates a new revision; your first judgement is kept." : "Rate what the evidence shows. Choose “Insufficient information” rather than guessing."}
          footer={<><span>{rated} of {criteria.length} criteria rated</span><button type="button" className="button primary" onClick={submit} disabled={action.busy || !form.verdict}>{data.submitted ? "Save revision" : "Submit evaluation"}</button></>}
        >
          <div className="panel-body">
            {criteria.map((c) => {
              const value = form.ratings[c.id];
              return (
                <div className="rubric-row" key={c.id} role="radiogroup" aria-label={c.label}>
                  <div className="rubric-label">{c.label}</div>
                  {c.description && <div className="secondary-text">{c.description}</div>}
                  <div className="choice-row">
                    <div className="segmented">
                      {[1, 2, 3, 4, 5].map((n) => (
                        <button key={n} type="button" role="radio" aria-checked={value === n} className={value === n ? "active" : ""} onClick={() => setRating(c.id, n)}>{n}</button>
                      ))}
                    </div>
                    <button type="button" role="radio" aria-checked={value === INSUFFICIENT} className={`tab${value === INSUFFICIENT ? " active" : ""}`} onClick={() => setRating(c.id, INSUFFICIENT)}>
                      Insufficient information
                    </button>
                  </div>
                </div>
              );
            })}
            <div className="review-fields">
              <ChoiceGroup label="Verdict" hint="required">
                <div className="choice-row" role="radiogroup" aria-label="Verdict">
                  {(data.verdicts || []).map((v) => (
                    <button key={v} type="button" role="radio" aria-checked={form.verdict === v} className={`tab${form.verdict === v ? " active" : ""}`} onClick={() => setForm({ ...form, verdict: v })}>{humanize(v)}</button>
                  ))}
                </div>
              </ChoiceGroup>
              <ChoiceGroup label="Confidence in this judgement" hint="1 low – 5 high">
                <div className="choice-row">
                  <div className="segmented" role="radiogroup" aria-label="Confidence">
                    {[1, 2, 3, 4, 5].map((n) => (
                      <button key={n} type="button" role="radio" aria-checked={Number(form.confidence) === n} className={Number(form.confidence) === n ? "active" : ""}
                        onClick={() => setForm({ ...form, confidence: Number(form.confidence) === n ? "" : n })}>{n}</button>
                    ))}
                  </div>
                </div>
              </ChoiceGroup>
              {entityType === "company" && (
                <Field label="Evaluated against">
                  <select className="select" value={form.mandate_id} onChange={(e) => setForm({ ...form, mandate_id: e.target.value })}>
                    <option value="">No specific mandate</option>
                    {(mandates.data?.rows || []).map((m) => <option key={m.mandate_id} value={m.mandate_id}>{m.name}</option>)}
                  </select>
                </Field>
              )}
              {(data.rejection_reasons || []).length > 0 && (
                <ChoiceGroup label="Rejection reasons" hint="if any">
                  <div className="choice-row">
                    {data.rejection_reasons.map((reason) => (
                      <button key={reason} type="button" aria-pressed={form.rejection_reasons.includes(reason)} className={`tab${form.rejection_reasons.includes(reason) ? " active" : ""}`} onClick={() => toggleReason(reason)}>
                        {humanize(reason)}
                      </button>
                    ))}
                  </div>
                </ChoiceGroup>
              )}
              <Field label="Notes">
                <textarea className="textarea" value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} placeholder="What convinced you, what is missing" />
              </Field>
              {!form.verdict && <span className="secondary-text">Choose a verdict to submit.</span>}
              {action.feedback}
              {data.my_evaluation?.revisions?.length > 0 && (
                <span className="secondary-text">
                  Revisions: {data.my_evaluation.revisions.map((x) => `#${x.revision} ${fmtDate(x.changed_at)}`).join(" · ")}.{" "}
                  {data.my_evaluation.blind ? "Your first judgement was blind." : "Your first judgement was not blind."}
                </span>
              )}
            </div>
          </div>
        </Panel>
      </div>
    </>
  );
}

/* ----------------------------------------------------------------- signals */

const SIGNAL_CATEGORIES = ["founder_quality", "founder_temperature", "company_quality", "company_temperature", "observation"];

function WatchedFounderAlerts() {
  const alerts = useIntel("/api/intel/founder-alerts");
  return (
    <Panel title="Watched founder alerts" subtitle="Founding and stealth evidence detected in the last 90 days for people in your workspace’s collections.">
      <Loaded state={alerts}>
        {(data) => <SimpleTable head={["Person", "Evidence", "Detected"]} empty="Add a researcher or founder to a collection to watch for new activity."
          rows={(data.rows || []).map((a) => (
            <tr key={a.alert_id}>
              <td><a className="primary-text" href={`#founders/${a.person_id}`}>{a.full_name}</a></td>
              <td>
                {a.event_type === "company_founder_link" ? (
                  <>Founder linked to <a href={`#companies/${a.company_id}`}>{a.company_name || a.company_domain}</a></>
                ) : (
                  <>{a.event_type === "declared_stealth" ? "Reported in stealth by a public roster" :
                    a.event_type === "entered_stealth" ? "Newly reported stealth activity" : "Newly reported founder role"}
                  {(a.detail.organization || a.detail.evidence) &&
                    <div className="secondary-text">{a.detail.organization || a.detail.evidence}</div>}</>
                )}
              </td>
              <td>{fmtDate(a.detected_at)}</td>
            </tr>
          ))} />}
      </Loaded>
    </Panel>
  );
}

export function FounderAlerts() {
  return (
    <>
      <PageHead eyebrow="Tracked" title="Watched founders"
        description="New founding and stealth evidence for people in your collections. Add someone to a collection from their profile to watch them." />
      <WatchedFounderAlerts />
    </>
  );
}

export function Retention() {
  const r = useIntel("/api/retention");
  return (
    <>
      <PageHead eyebrow="Operations" title="Data retention"
        description="Startups someone on your team reviewed, noted, saved, contacted or labelled are kept. Everything else is deleted after its waiting period and marked as already checked, so it is never screened or sent to Claude again." />
      <Loaded state={r}>
        {(data) => {
          const legacy = data.legacy;
          const intelStore = data.intel || {};
          const deleting = data.legacy_mode === "deleting";
          return (
            <>
              <Panel title="Screening store" subtitle={legacy
                ? `Daily report from ${fmtDateTime(legacy.generated_at)}. Rejects go after ${legacy.rules.reject_days} days, anything else unreviewed after ${legacy.rules.unreviewed_days}.`
                : "The first daily report runs after 3am Eastern."}
                actions={<Badge tone={deleting ? "warn" : "info"}>{deleting ? "Deleting" : "Report only"}</Badge>}>
                <div className="panel-body stacked">
                  {!deleting && <Notice tone="info">Nothing is deleted yet. Deletion starts only when LEGACY_RETENTION_APPLY=true is set on the web service.</Notice>}
                  {legacy && (
                    <>
                      <KV rows={[
                        ["Screened companies", fmtNum(legacy.classifications)],
                        ["Kept (reviewed or tracked)", fmtNum(legacy.kept_domains)],
                        [deleting ? "Still due" : "Would be deleted now", fmtNum(legacy.due_rows)],
                        ["Space those rows use", `${fmtNum(legacy.due_payload_mb)} MB of text`],
                        ["Claude verdicts among them", fmtNum(legacy.claude_verdicts_among_due)],
                        ...(legacy.deleted ? [["Deleted in the last run", fmtNum(legacy.deleted.domains)]] : []),
                      ]} />
                      <SimpleTable head={["Bucket", "Rows due"]} empty="Nothing is due."
                        rows={Object.entries(legacy.due_by_bucket || {}).map(([bucket, counts]) => (
                          <tr key={bucket}><td>{humanize(bucket)}</td><td>{fmtNum(counts.rows)}</td></tr>
                        ))} />
                    </>
                  )}
                </div>
              </Panel>
              <Panel title="Intelligence store" subtitle={intelStore.error ? intelStore.error
                : `Disqualified startups go after ${intelStore.disqualified_days} days, unreviewed ones after ${intelStore.unreviewed_days}.`}
                actions={<Badge tone={intelStore.enabled ? "warn" : "info"}>{intelStore.enabled ? "Deleting" : "Off"}</Badge>}>
                <div className="panel-body">
                  <KV rows={[["Due at the next daily run", fmtNum(intelStore.due_now)]]} />
                </div>
              </Panel>
            </>
          );
        }}
      </Loaded>
    </>
  );
}

export function SignalsFeed() {
  const [entityType, setEntityType] = useState("all");
  const [category, setCategory] = useState("");
  const s = useIntel(`/api/intel/signals?entity_type=${entityType === "all" ? "" : entityType}&category=${category}&limit=200`);
  const label = useSignalLabels();
  const rows = s.data?.rows || [];
  return (
    <>
      <PageHead eyebrow="Monitor" title="Signals"
        description="Evidence of founder quality, momentum and company activity as it is detected. Each signal links to the profile it belongs to." />
      <WatchedFounderAlerts />
      <div className="card-toolbar">
        <div className="group">
          <Segmented options={[["all", "All"], ["company", "Companies", Building2], ["person", "Founders", UserRound]]} value={entityType} onChange={setEntityType} />
          <select className="select" aria-label="Category" value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">All categories</option>
            {SIGNAL_CATEGORIES.map((c) => <option key={c} value={c}>{humanize(c)}</option>)}
          </select>
        </div>
        {s.data && <span className="secondary-text">{fmtNum(rows.length)} most recent</span>}
      </div>
      <Panel>
        <Loaded state={s} lines={8}>{() => <SignalActivity rows={rows} label={label} empty="No signals match these filters." />}</Loaded>
      </Panel>
    </>
  );
}

/* --------------------------------------------------------- sources & jobs */

export function Research({ member }) {
  const providers = useIntel("/api/intel/providers");
  const jobsState = useIntel("/api/intel/jobs");
  const action = useAction();
  const [company, setCompany] = useState({ domain: "", name: "", crawl: true });
  const [person, setPerson] = useState({ full_name: "", linkedin_url: "", company_domain: "", title: "" });
  const canRun = canDo(member, "run_jobs");
  const refresh = () => {
    providers.reload();
    jobsState.reload();
  };
  const upload = (kind) => async (file) => {
    const form = new FormData();
    form.append("file", file);
    await action.run(() => call(`/api/intel/import/${kind}`, { method: "POST", form }),
      (r) => `${r.created} imported, ${r.duplicates} duplicates, ${r.errors} errors, ${(r.rejected || []).length} rejected rows.`);
    refresh();
  };
  const addCompany = (e) => {
    e.preventDefault();
    action.run(() => call("/api/intel/companies", { method: "POST", body: company }),
      (r) => (r.duplicate ? "Already known." : `Company ${r.company_created ? "created" : "updated"}${company.crawl ? " and crawl queued" : ""}.`))
      .then((r) => {
        if (r) setCompany({ domain: "", name: "", crawl: company.crawl });
        refresh();
      });
  };
  const addPerson = (e) => {
    e.preventDefault();
    action.run(() => call("/api/intel/people", { method: "POST", body: person }), "Person added.").then((r) => {
      if (r) setPerson({ full_name: "", linkedin_url: "", company_domain: "", title: "" });
      refresh();
    });
  };
  const queues = Object.entries(jobsState.data?.queues || {});
  const llm = providers.data?.llm;
  return (
    <>
      <PageHead
        eyebrow="Operations"
        title="Sources & jobs"
        description="Where companies and founders come from, how enrichment is configured, and the background work queue."
        actions={(
          <>
            <button type="button" className="button" onClick={refresh}><RefreshCw size={15} /> Refresh</button>
            <button type="button" className="button" disabled={!canRun || action.busy}
              onClick={() => action.run(() => call("/api/intel/tick", { method: "POST" }), (r) => `Scheduled ${r.enqueued} periodic jobs.`).then(refresh)}>Schedule periodic work</button>
            <button type="button" className="button primary" disabled={!canRun || action.busy}
              onClick={() => action.run(() => call("/api/intel/jobs/run?max_jobs=25", { method: "POST" }), (r) => `Ran ${r.results.length} jobs${r.results.length ? `: ${r.results.map((x) => x.status).join(", ")}` : " (none pending)"}.`).then(refresh)}>
              <Play size={15} /> Run pending jobs
            </button>
          </>
        )}
      />
      {!canRun && <Notice tone="info">You can view sources and jobs. Running them needs the run-jobs permission.</Notice>}
      {action.feedback}
      <Panel title="Discovery sources" subtitle="Each source reports new domains and companies. A run is queued as a job; run pending jobs to execute it.">
        <Loaded state={providers}>
          {(data) => (
            <SimpleTable head={["Source", "Status", "Watermark", "Last run", ""]} empty="No discovery sources configured." rows={(data.discovery || []).map((p) => (
              <tr key={p.provider}>
                <td><div className="primary-text">{humanize(p.provider)}</div><div className="secondary-text">{p.description}</div></td>
                <td>
                  <div className="tag-row">
                    {p.available ? <Badge tone="ok">available</Badge> : <Badge tone="muted">unavailable</Badge>}
                    {!p.enabled && <Badge tone="warn">disabled</Badge>}
                  </div>
                  {p.unavailable_reason && <div className="secondary-text">{p.unavailable_reason}</div>}
                </td>
                <td className="mono">{p.watermark ? String(p.watermark).slice(0, 40) : "—"}</td>
                <td>{p.last_run ? (
                  <>{humanize(p.last_run.status)}<div className="secondary-text">{fmtDate(p.last_run.started_at)} · {p.last_run.created} new · {p.last_run.duplicates} dup · {p.last_run.errors} err</div></>
                ) : <span className="secondary-text">never</span>}</td>
                <td className="num">
                  <button type="button" className="button small" disabled={!p.available || !canRun || action.busy}
                    onClick={() => action.run(() => call(`/api/intel/providers/${p.provider}/run`, { method: "POST" }), "Run queued. Run pending jobs to execute it.").then(refresh)}>
                    <Play size={13} /> Run
                  </button>
                </td>
              </tr>
            ))} />
          )}
        </Loaded>
      </Panel>
      <div className="grid-halves spaced">
        <Panel title="Enrichment providers"
          footer={<span>LLM {llm?.enabled ? `enabled (${llm.provider}, ${llm.default_model})` : "disabled"} · LinkedIn enrichment stays off until an authorised provider is configured.</span>}>
          <Loaded state={providers}>
            {(data) => (
              <SimpleTable head={["Provider", "State"]} empty="No enrichment providers." rows={(data.enrichment || []).map((p) => (
                <tr key={p.name}>
                  <td className="primary-text">{p.name} {p.active && <Badge>active</Badge>}</td>
                  <td>{p.enabled ? <Badge tone="ok">enabled</Badge> : <Badge tone="muted">disabled</Badge>}{p.reason && <div className="secondary-text">{p.reason}</div>}</td>
                </tr>
              ))} />
            )}
          </Loaded>
        </Panel>
        <Panel title="Add manually" subtitle="A company’s website is crawled for founders and team pages unless you untick it."
          footer={(
            <>
              <span>Bulk import from CSV</span>
              <div className="actions">
                <FileButton accept=".csv,text/csv" className="button small" onFile={upload("companies")} disabled={action.busy}><Upload size={13} /> Companies CSV</FileButton>
                <FileButton accept=".csv,text/csv" className="button small" onFile={upload("people")} disabled={action.busy}><Upload size={13} /> People CSV</FileButton>
              </div>
            </>
          )}>
          <form className="panel-body form-grid" onSubmit={addCompany}>
            <Field label="Company domain"><input className="input" placeholder="company.ai" value={company.domain} onChange={(e) => setCompany({ ...company, domain: e.target.value })} /></Field>
            <Field label="Name" hint="optional"><input className="input" value={company.name} onChange={(e) => setCompany({ ...company, name: e.target.value })} /></Field>
            <label className="check"><input type="checkbox" checked={company.crawl} onChange={(e) => setCompany({ ...company, crawl: e.target.checked })} /> Crawl the website</label>
            <div className="form-actions"><button type="submit" className="button small primary" disabled={action.busy || !(company.domain.trim() || company.name.trim())}><Plus size={13} /> Add company</button></div>
          </form>
          <form className="panel-body form-grid" onSubmit={addPerson}>
            <Field label="Full name"><input className="input" required value={person.full_name} onChange={(e) => setPerson({ ...person, full_name: e.target.value })} /></Field>
            <Field label="LinkedIn profile URL"><input className="input" type="url" value={person.linkedin_url} onChange={(e) => setPerson({ ...person, linkedin_url: e.target.value })} /></Field>
            <Field label="Company domain"><input className="input" value={person.company_domain} onChange={(e) => setPerson({ ...person, company_domain: e.target.value })} /></Field>
            <Field label="Title"><input className="input" value={person.title} onChange={(e) => setPerson({ ...person, title: e.target.value })} /></Field>
            <div className="form-actions full"><button type="submit" className="button small primary" disabled={action.busy}><Plus size={13} /> Add person</button></div>
          </form>
        </Panel>
      </div>
      <Panel title="Job queue" subtitle="Background work: discovery runs, crawls, enrichment and scoring."
        actions={queues.length ? <div className="tag-row">{queues.map(([q, counts]) => (
          <span className="tag" key={q}>{humanize(q)}: {Object.entries(counts).map(([s, n]) => `${n} ${s}`).join(", ")}</span>
        ))}</div> : null}>
        <Loaded state={jobsState}>
          {(data) => (
            <SimpleTable head={["Updated", "Queue", "Job", "Status", "Attempts", "Last error", ""]} empty="No jobs yet." rows={(data.rows || []).map((j) => (
              <tr key={j.job_id}>
                <td>{fmtStamp(j.updated_at)}</td>
                <td>{humanize(j.queue)}</td>
                <td>{j.job_type}<div className="secondary-text mono truncate">{JSON.stringify(j.payload).slice(0, 80)}</div></td>
                <td><Badge tone={JOB_TONE[j.status] ?? "muted"}>{j.status}</Badge></td>
                <td>{j.attempts}/{j.max_attempts}</td>
                <td className="secondary-text">{String(j.last_error || "").split("\n")[0].slice(0, 140)}</td>
                <td className="num">
                  <div className="actions">
                    {["queued", "failed", "dead"].includes(j.status) && (
                      <button type="button" className="button small" disabled={!canRun} onClick={() => action.run(() => call(`/api/intel/jobs/${j.job_id}/cancel`, { method: "POST" })).then(refresh)}>Cancel</button>
                    )}
                    {["dead", "cancelled"].includes(j.status) && (
                      <button type="button" className="button small" disabled={!canRun} onClick={() => action.run(() => call(`/api/intel/jobs/${j.job_id}/retry`, { method: "POST" })).then(refresh)}>Retry</button>
                    )}
                  </div>
                </td>
              </tr>
            ))} />
          )}
        </Loaded>
      </Panel>
    </>
  );
}

/* --------------------------------------------------------------- outreach */

const OUTREACH_STATUSES = ["drafted", "copied", "profile_opened", "sent", "replied", "meeting_booked", "follow_up_required", "closed"];
const DRAFT_STATES = new Set(["drafted", "copied", "profile_opened"]);
// Status changes offered as plain buttons. "sent" is never here: it needs
// the explicit "I sent this" confirmation.
const OUTREACH_NEXT = {
  drafted: ["closed"], copied: ["closed"], profile_opened: ["closed"],
  sent: ["replied", "follow_up_required", "meeting_booked", "closed"],
  follow_up_required: ["replied", "meeting_booked", "closed"],
  replied: ["meeting_booked", "follow_up_required", "closed"], meeting_booked: ["follow_up_required", "closed"], closed: [],
};

function OutreachTable({ rows, onOpen }) {
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Person</th><th>Company</th><th>Status</th><th>Owner</th><th>Channel</th><th>Updated</th></tr></thead>
        <tbody>
          {rows.map((o) => (
            <tr key={o.outreach_id} className="clickable" onClick={() => onOpen(o)}>
              <td>
                <div className="name-cell">
                  <Avatar name={o.full_name || o.company_name} size="small" />
                  <div>
                    <button type="button" className="link-button" onClick={(e) => { stop(e); onOpen(o); }}>{o.full_name || "Unknown person"}</button>
                    {o.draft_subject && <div className="secondary-text">{o.draft_subject}</div>}
                  </div>
                </div>
              </td>
              <td>{o.company_id ? <a href={`#companies/${o.company_id}`} onClick={stop}>{o.company_name || o.primary_domain}</a> : "—"}</td>
              <td><Badge tone={OUTREACH_TONE[o.status] ?? "muted"}>{humanize(o.status)}</Badge></td>
              <td>{o.display_name}</td>
              <td>{humanize(o.channel)}</td>
              <td>{fmtDate(o.updated_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function OutreachList() {
  const [status, setStatus] = useState("all");
  const [editing, setEditing] = useState(null);
  const list = useIntel(`/api/intel/outreach?status=${status === "all" ? "" : status}`);
  return (
    <>
      <PageHead eyebrow="Engage" title="Outreach"
        description="Draft, copy and track introductions. Nothing is sent from this platform: a message counts as sent only when you confirm you sent it." />
      <Tabs tabs={[["all", "All"], ...OUTREACH_STATUSES.map((s) => [s, humanize(s)])]} value={status} onChange={setStatus} />
      <Panel>
        <Loaded state={list} lines={5}>
          {(data) => (data.rows || []).length
            ? <OutreachTable rows={data.rows} onOpen={setEditing} />
            : <Empty title="No outreach here">Start a draft from any founder or company profile.</Empty>}
        </Loaded>
      </Panel>
      {editing && <OutreachEditor record={editing} onClose={() => { setEditing(null); list.reload(); }} />}
    </>
  );
}

function OutreachEditor({ record, onClose }) {
  const [current, setCurrent] = useState(record);
  const [body, setBody] = useState(record.draft_body || "");
  const [note, setNote] = useState("");
  const [linkedin, setLinkedin] = useState(record.linkedin_url || "");
  const [confirming, setConfirming] = useState(false);
  const [toast, setToast] = useState("");
  const textRef = useRef(null);
  const action = useAction();
  useEffect(() => {
    call(`/api/intel/outreach/${record.outreach_id}`).then((r) => {
      setCurrent(r);
      setBody(r.draft_body || "");
      if (r.linkedin_url) setLinkedin(r.linkedin_url);
    }).catch(() => {});
    if (!record.linkedin_url && record.person_id) {
      call(`/api/intel/people/${record.person_id}`).then((p) => setLinkedin((v) => v || p.linkedin_url || "")).catch(() => {});
    }
  }, [record.outreach_id]);
  const editable = DRAFT_STATES.has(current.status);
  const canConfirmSent = editable || current.status === "follow_up_required";
  const transition = (status, extra = {}) => action.run(() => call(`/api/intel/outreach/${current.outreach_id}/status`, {
    method: "POST", body: { status, note, draft_body: editable ? body : null, ...extra },
  })).then((r) => {
    if (r) {
      setCurrent(r);
      setNote("");
    }
    return r;
  });
  // Copying is recorded as "copied" and nothing more.
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(body);
    } catch {
      textRef.current?.select();
      action.setError("The browser blocked clipboard access. The message is selected: copy it with Ctrl+C or ⌘C.");
      return;
    }
    if (await transition("copied")) setToast("Copied. Recorded as copied, not sent.");
  };
  // A real link opens the profile reliably; the click records "profile_opened".
  const opened = () => {
    transition("profile_opened");
  };
  const markSent = async () => {
    if (await transition("sent", { confirm_sent: true })) {
      setConfirming(false);
      setToast("Recorded as sent.");
    }
  };
  const warnings = record.duplicate_warnings || [];
  return (
    <Modal wide title={current.draft_subject || "Outreach draft"} onClose={onClose} footer={(
      <>
        {editable && <button type="button" className="button" onClick={copy} disabled={action.busy}><Copy size={14} /> Copy message</button>}
        {editable && (linkedin
          ? <a className="button" href={linkedin} {...EXT} onClick={opened}>Open LinkedIn profile <ExternalLink size={14} /></a>
          : <button type="button" className="button" disabled>No LinkedIn profile</button>)}
        {canConfirmSent && <button type="button" className="button primary" onClick={() => setConfirming(true)} disabled={action.busy || confirming}><Send size={14} /> I sent this</button>}
        {(OUTREACH_NEXT[current.status] || []).map((s) => (
          <button key={s} type="button" className="button" onClick={() => transition(s)} disabled={action.busy}>{humanize(s)}</button>
        ))}
        <button type="button" className="button ghost" onClick={onClose}>Close</button>
      </>
    )}>
      <div className="meta-row flush">
        <Badge tone={OUTREACH_TONE[current.status] ?? "muted"}>{humanize(current.status)}</Badge>
        {current.full_name && <span>To <strong>{current.full_name}</strong></span>}
        {current.company_name && <span>{current.company_name}</span>}
        {current.channel && <span>via {humanize(current.channel)}</span>}
        {current.display_name && <span>Owner {current.display_name}</span>}
      </div>
      {warnings.length > 0 && (
        <Notice>
          <strong>Possible duplicate outreach.</strong> {warnings.map((w) => `${w.display_name} (${humanize(w.status)}, ${fmtDate(w.updated_at)})`).join("; ")}
        </Notice>
      )}
      <Field label="Message" hint={editable ? "edits are saved with the next step" : "locked once sent"}>
        <textarea ref={textRef} className="textarea tall" value={body} disabled={!editable} onChange={(e) => setBody(e.target.value)} />
      </Field>
      {(current.personalization || []).length > 0 && (
        <div>
          <div className="detail-label">Personalisation evidence</div>
          <div className="tag-row spaced-top">{current.personalization.map((p, i) => <span className="fact" key={i}>{p.text}</span>)}</div>
        </div>
      )}
      <Field label="Note" hint="optional, saved with the next status change">
        <input className="input" value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      {confirming && (
        <Notice tone="info">
          <strong>Did you send this message yourself?</strong> Confirm only once it has actually gone out, on LinkedIn, by email or elsewhere. Copying or opening a profile is not sending.
          <div className="form-actions">
            <button type="button" className="button small" onClick={() => setConfirming(false)}>Not yet</button>
            <button type="button" className="button small primary" onClick={markSent} disabled={action.busy}><Check size={13} /> Yes, I sent it</button>
          </div>
        </Notice>
      )}
      {action.feedback}
      {(current.events || []).length > 0 && (
        <div>
          <div className="detail-label">History</div>
          <ol className="timeline compact">
            {current.events.map((e, i) => (
              <li key={i}>
                <div className="timeline-title">{humanize(e.status)}</div>
                {e.note && <div className="timeline-org">{e.note}</div>}
                <div className="timeline-when">{fmtStamp(e.at)}</div>
              </li>
            ))}
          </ol>
        </div>
      )}
      <Toast onDone={() => setToast("")}>{toast}</Toast>
    </Modal>
  );
}

/* ------------------------------------------------------------ collections */

export function Collections() {
  const list = useIntel("/api/intel/collections");
  const [selected, setSelected] = useState("");
  const items = useIntel(selected ? `/api/intel/collections/${selected}` : null);
  const [name, setName] = useState("");
  const action = useAction();
  const rows = list.data?.rows || [];
  useEffect(() => {
    if (!selected && rows.length) setSelected(rows[0].collection_id);
  }, [rows.length]);
  const current = rows.find((c) => c.collection_id === selected);
  const create = (e) => {
    e.preventDefault();
    action.run(() => call("/api/intel/collections", { method: "POST", body: { name } }), "Collection created.").then((r) => {
      if (!r) return;
      setName("");
      list.reload();
      if (r.collection_id) setSelected(r.collection_id);
    });
  };
  const remove = (item) => action.run(() => call(`/api/intel/collections/${selected}/items/${item.entity_type}/${item.entity_id}`, { method: "DELETE" }))
    .then(() => {
      items.reload();
      list.reload();
    });
  return (
    <>
      <PageHead eyebrow="Curate" title="Collections"
        description="Hand-picked lists of companies and founders, private to this workspace. Add to a collection from any profile." />
      {action.feedback}
      <div className="grid-side">
        <Panel title="Your collections">
          <form className="panel-body filter-row" onSubmit={create}>
            <input className="input grow" aria-label="New collection name" placeholder="New collection name" value={name} onChange={(e) => setName(e.target.value)} required />
            <button type="submit" className="button small primary" disabled={action.busy || !name.trim()}><Plus size={13} /> Create</button>
          </form>
          <Loaded state={list}>
            {() => rows.length ? (
              <ul className="mini-list bordered">
                {rows.map((c) => (
                  <MiniRow key={c.collection_id} active={selected === c.collection_id} onClick={() => setSelected(c.collection_id)}
                    title={c.name} sub={`Created ${fmtDate(c.created_at)}`} right={<Badge tone="muted">{fmtNum(c.items)}</Badge>} />
                ))}
              </ul>
            ) : <Quiet>No collections yet.</Quiet>}
          </Loaded>
        </Panel>
        <Panel title={current?.name || "Collection"} subtitle={current ? `${fmtNum(current.items)} ${current.items === 1 ? "item" : "items"}${current.description ? ` · ${current.description}` : ""}` : undefined}>
          {!selected ? <Empty title="Pick a collection">Or create one on the left.</Empty> : (
            <Loaded state={items} lines={4}>
              {(data) => (data.rows || []).length ? (
                <div className="table-wrap"><table>
                  <thead><tr><th>Name</th><th>Type</th><th>Added</th><th /></tr></thead>
                  <tbody>{data.rows.map((i) => (
                    <tr key={i.entity_type + i.entity_id}>
                      <td>
                        <div className="name-cell">
                          <Avatar name={i.label} kind={i.entity_type === "company" ? "company" : "person"} size="small" />
                          <a className="primary-text" href={`#${entityPath(i.entity_type, i.entity_id)}`}>{i.label || i.entity_id}</a>
                        </div>
                        {i.note && <div className="secondary-text">{i.note}</div>}
                      </td>
                      <td>{i.entity_type === "company" ? "Company" : "Person"}</td>
                      <td>{fmtDate(i.added_at)}</td>
                      <td className="num"><button type="button" className="button small danger" onClick={() => remove(i)} disabled={action.busy}>Remove</button></td>
                    </tr>
                  ))}</tbody>
                </table></div>
              ) : <Empty title="Empty collection">Add founders or companies from their profile pages.</Empty>}
            </Loaded>
          )}
        </Panel>
      </div>
    </>
  );
}

/* --------------------------------------------------------------- mandates */

export function MandateList({ member }) {
  const list = useIntel("/api/intel/mandates");
  const templates = useIntel("/api/intel/mandates/templates");
  const action = useAction();
  const [compare, setCompare] = useState({ a: "", b: "" });
  const [comparison, setComparison] = useState(null);
  const canManage = canDo(member, "manage_mandates");
  const rows = list.data?.rows || [];
  const importFile = async (file) => {
    let values;
    try {
      values = JSON.parse(await file.text());
    } catch (err) {
      action.setError(`Not valid JSON: ${err.message}`);
      return;
    }
    await action.run(() => call("/api/intel/mandates/import", { method: "POST", body: { values } }), "Mandate imported.");
    list.reload();
  };
  const templateEntries = Object.entries(templates.data?.templates || {});
  return (
    <>
      <PageHead
        eyebrow="Invest"
        title="Mandates"
        description="Your firm’s investment criteria. Hard constraints decide eligibility, soft preferences decide thesis fit, and weights combine them into one ranking. Every edit is saved as a new version."
        actions={canManage ? (
          <>
            <FileButton accept=".json,application/json" onFile={importFile} disabled={action.busy}><Upload size={15} /> Import JSON</FileButton>
            <a className="button primary" href="#mandates/new"><Plus size={15} /> New mandate</a>
          </>
        ) : null}
      />
      {action.feedback}
      <Panel>
        <Loaded state={list} lines={4}>
          {() => rows.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Mandate</th><th>Status</th><th>Version</th><th className="num">Eligible</th><th className="num">Needs info</th><th className="num">Ineligible</th><th>Updated</th></tr></thead>
              <tbody>{rows.map((m) => (
                <tr key={m.mandate_id} className="clickable" onClick={() => go(`mandates/${m.mandate_id}`)}>
                  <td>
                    <a className="primary-text" href={`#mandates/${m.mandate_id}`} onClick={stop}>{m.name}</a>
                    {m.description && <div className="secondary-text truncate">{m.description}</div>}
                  </td>
                  <td>{m.active ? <Badge tone="ok">active</Badge> : <Badge tone="muted">inactive</Badge>}</td>
                  <td>v{m.current_version}</td>
                  <td className="num">{fmtNum(m.eligibility_counts?.eligible || 0)}</td>
                  <td className="num">{fmtNum(m.eligibility_counts?.needs_more_information || 0)}</td>
                  <td className="num">{fmtNum(m.eligibility_counts?.ineligible || 0)}</td>
                  <td>{fmtDate(m.updated_at)}</td>
                </tr>
              ))}</tbody>
            </table></div>
          ) : <Empty title="No mandates yet">{canManage ? "Create one from scratch or start from a template below." : "Ask a workspace admin to create one."}</Empty>}
        </Loaded>
      </Panel>
      {canManage && templateEntries.length > 0 && (
        <Panel title="Start from a template" subtitle="Illustrative starting points, not built-in logic. Everything can be edited after creating.">
          <SimpleTable head={["Template", "Description", ""]} rows={templateEntries.map(([key, t]) => (
            <tr key={key}>
              <td className="primary-text">{t.name}</td>
              <td className="secondary-text">{t.description}</td>
              <td className="num">
                <button type="button" className="button small" disabled={action.busy}
                  onClick={() => action.run(() => call("/api/intel/mandates", { method: "POST", body: { template: key } }), `Created “${t.name}” from template.`).then((r) => r && go(`mandates/${r.mandate_id}`))}>
                  <Plus size={13} /> Use template
                </button>
              </td>
            </tr>
          ))} />
        </Panel>
      )}
      <Panel title="Compare two mandates" subtitle="Rank the same companies under both and see where they agree.">
        <div className="panel-body filter-row">
          {["a", "b"].map((k) => (
            <select key={k} className="select" aria-label={`Mandate ${k.toUpperCase()}`} value={compare[k]} onChange={(e) => setCompare({ ...compare, [k]: e.target.value })}>
              <option value="">Mandate {k.toUpperCase()}…</option>
              {rows.map((m) => <option key={m.mandate_id} value={m.mandate_id}>{m.name}</option>)}
            </select>
          ))}
          <button type="button" className="button" disabled={!compare.a || !compare.b || action.busy}
            onClick={() => action.run(() => call(`/api/intel/mandates/compare?a=${compare.a}&b=${compare.b}`)).then((r) => r && setComparison(r))}>Compare</button>
        </div>
        {comparison && (
          <div className="panel-body stacked bordered">
            <div>Top-ranked overlap: <strong>{comparison.overlap}</strong> companies.</div>
            <div className="grid-halves">
              {["a", "b"].map((k) => (
                <div key={k}>
                  <div className="panel-title">{comparison[k].name}</div>
                  <div className="secondary-text">{Object.entries(comparison[k].counts || {}).map(([e, n]) => `${humanize(e)} ${n}`).join(" · ")} of {comparison[k].sampled} sampled</div>
                  <table>
                    <tbody>{(comparison[k].ranking || []).slice(0, 15).map((r, i) => (
                      <tr key={r.company_id}>
                        <td className="secondary-text">{i + 1}</td>
                        <td><a href={`#companies/${r.company_id}`}>{r.name || r.domain}</a></td>
                        <td className="num">{fmtNum(r.composite, 1)}</td>
                        <td><Eligibility value={r.eligibility} /></td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              ))}
            </div>
            <div>
              <div className="detail-label">Definition differences</div>
              <pre className="pre">{JSON.stringify(comparison.definition_diff, null, 2)}</pre>
            </div>
          </div>
        )}
      </Panel>
    </>
  );
}

const LIST_OPS = new Set(["in", "not_in", "any_of", "all_of", "none_of", "contains_text"]);
const NO_VALUE_OPS = new Set(["is_true", "is_false", "exists"]);
const NUMBER_OPS = new Set(["gte", "lte", "gt", "lt"]);

function valueToText(op, value) {
  if (value === undefined || value === null) return "";
  if (Array.isArray(value)) return value.join(", ");
  return String(value);
}
function textToValue(op, text) {
  if (NO_VALUE_OPS.has(op)) return undefined;
  if (LIST_OPS.has(op)) return String(text).split(",").map((v) => v.trim()).filter(Boolean);
  if (op === "between") return String(text).split(",").map((v) => Number(v.trim())).slice(0, 2);
  if (NUMBER_OPS.has(op)) return Number(text);
  return String(text);
}
const BLANK_DEFINITION = {
  name: "New mandate", description: "", entity_type: "company", hard_constraints: [], soft_preferences: [],
  composite: { weights: { company_quality: 20, company_temperature: 15, founder_quality: 20, founder_temperature: 15, thesis_fit: 30 }, team_aggregation: "top_plus_depth", confidence_adjustment: "none", rank_ineligible: false },
};

function CriteriaEditor({ title, subtitle, items, onChange, soft, fields, ops }) {
  const update = (i, patch) => onChange(items.map((item, j) => (j === i ? { ...item, ...patch } : item)));
  const add = () => onChange([...items, { id: `c${Date.now().toString(36)}`, label: "", field: Object.keys(fields)[0], op: "any_of", value: [], ...(soft ? { weight: 10 } : { unknown_policy: "needs_info" }) }]);
  return (
    <Panel title={title} subtitle={subtitle}
      actions={<button type="button" className="button small" onClick={add}><Plus size={13} /> Add {soft ? "preference" : "constraint"}</button>}>
      {items.length ? (
        <div className="table-wrap">
          <table className="criteria-table">
            <thead><tr><th>Label</th><th>Field</th><th>Operator</th><th>Value</th><th>{soft ? "Weight" : "If unknown"}</th><th><span className="sr-only">Remove</span></th></tr></thead>
            <tbody>
              {items.map((item, i) => (
                <tr key={item.id || i}>
                  <td><input className="input" aria-label="Label" value={item.label || ""} placeholder="Label" onChange={(e) => update(i, { label: e.target.value })} /></td>
                  <td>
                    <select className="select" aria-label="Field" value={item.field} onChange={(e) => update(i, { field: e.target.value })}>
                      {Object.entries(fields).map(([f, kind]) => <option key={f} value={f}>{f} ({kind})</option>)}
                    </select>
                  </td>
                  <td>
                    <select className="select" aria-label="Operator" value={item.op} onChange={(e) => update(i, { op: e.target.value, value: textToValue(e.target.value, valueToText(item.op, item.value)) })}>
                      {ops.map((o) => <option key={o} value={o}>{humanize(o)}</option>)}
                    </select>
                  </td>
                  <td>
                    {NO_VALUE_OPS.has(item.op) ? <span className="secondary-text">—</span> : (
                      <input className="input" aria-label="Value" value={valueToText(item.op, item.value)}
                        placeholder={LIST_OPS.has(item.op) ? "comma, separated" : item.op === "between" ? "low, high" : "value"}
                        onChange={(e) => update(i, { value: textToValue(item.op, e.target.value) })} />
                    )}
                  </td>
                  <td>
                    {soft ? (
                      <input className="input narrow" type="number" min="0" aria-label="Weight" value={item.weight ?? 0} onChange={(e) => update(i, { weight: Number(e.target.value) })} />
                    ) : (
                      <select className="select" aria-label="If unknown" value={item.unknown_policy || "needs_info"} onChange={(e) => update(i, { unknown_policy: e.target.value })}>
                        <option value="needs_info">Needs info</option><option value="pass">Pass</option><option value="fail">Fail</option>
                      </select>
                    )}
                  </td>
                  <td><button type="button" className="button ghost icon" aria-label="Remove" onClick={() => onChange(items.filter((_, j) => j !== i))}><X size={15} /></button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <Quiet>{soft ? "No preferences yet: every eligible company has the same thesis fit." : "No constraints yet: every company is eligible."}</Quiet>}
    </Panel>
  );
}

export function MandateEditor(props) {
  return <MandateEditorPage key={props.id} {...props} />;
}

function MandateEditorPage({ id, member }) {
  const isNew = id === "new";
  const mandate = useIntel(isNew ? null : `/api/intel/mandates/${id}`);
  const templates = useIntel("/api/intel/mandates/templates");
  const versionsState = useIntel(isNew ? null : `/api/intel/mandates/${id}/versions`);
  const [definition, setDefinition] = useState(isNew ? BLANK_DEFINITION : null);
  const [jsonText, setJsonText] = useState("");
  const [tab, setTab] = useState("criteria");
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState(null);
  const action = useAction();
  const canManage = canDo(member, "manage_mandates");
  useEffect(() => {
    if (mandate.data && !definition) setDefinition(mandate.data.definition);
  }, [mandate.data]);
  useEffect(() => {
    if (definition) setJsonText(JSON.stringify(definition, null, 2));
  }, [definition, tab]);
  if (!isNew && mandate.loading && !mandate.data) return <Loading lines={6} />;
  if (!isNew && mandate.error && !mandate.data) return <><Crumbs to="mandates" label="Mandates" current="Not found" /><Notice tone="error">{mandate.error}</Notice></>;
  if (templates.error && !templates.data) return <Notice tone="error">{templates.error}</Notice>;
  if (!definition || !templates.data) return <Loading lines={6} />;
  const { fields, ops, composite_components: components, team_aggregations: aggregations } = templates.data;
  const composite = definition.composite || BLANK_DEFINITION.composite;
  const setComposite = (patch) => setDefinition({ ...definition, composite: { ...composite, ...patch } });
  const totalWeight = (components || []).reduce((n, c) => n + Number(composite.weights?.[c] || 0), 0);
  const save = () => action.run(
    () => (isNew ? call("/api/intel/mandates", { method: "POST", body: { definition, note } }) : call(`/api/intel/mandates/${id}`, { method: "PUT", body: { definition, note } })),
    (r) => `Saved version ${r.current_version}.`,
  ).then((r) => {
    if (!r) return;
    setNote("");
    if (isNew) go(`mandates/${r.mandate_id}`);
    else {
      mandate.reload();
      versionsState.reload();
    }
  });
  const runPreview = () => action.run(() => call("/api/intel/mandates/preview", { method: "POST", body: { definition } })).then((r) => {
    if (r) {
      setPreview(r);
      setTab("preview");
    }
  });
  const applyJson = () => {
    try {
      setDefinition(JSON.parse(jsonText));
      action.setMessage("JSON applied to the editor (not yet saved).");
    } catch (e) {
      action.setError(`Invalid JSON: ${e.message}`);
    }
  };
  const m = mandate.data;
  return (
    <>
      <Crumbs to="mandates" label="Mandates" current={definition.name || "Untitled"} />
      <PageHead
        eyebrow={isNew ? "New mandate" : `Mandate · version ${m?.current_version}${m && !m.active ? " · inactive" : ""}`}
        title={definition.name || "Untitled mandate"}
        description={definition.description}
        actions={(
          <>
            <button type="button" className="button" disabled={action.busy} onClick={runPreview}><Eye size={15} /> Preview rankings</button>
            {!isNew && <button type="button" className="button" onClick={() => action.run(() => call(`/api/intel/mandates/${id}/export`)).then((r) => r && download(`${(definition.name || "mandate").replace(/\W+/g, "_")}.mandate.json`, r))}><Download size={15} /> Export</button>}
            {!isNew && canManage && (
              <>
                <button type="button" className="button" disabled={action.busy} onClick={() => action.run(() => call(`/api/intel/mandates/${id}/duplicate`, { method: "POST" })).then((r) => r && go(`mandates/${r.mandate_id}`))}>Duplicate</button>
                <button type="button" className="button" disabled={action.busy} onClick={() => action.run(() => call(`/api/intel/mandates/${id}/active`, { method: "POST", body: { active: !m?.active } }), "Updated.").then(() => mandate.reload())}>{m?.active ? "Deactivate" : "Activate"}</button>
                <button type="button" className="button outline" disabled={action.busy}
                  onClick={() => action.run(() => call(`/api/intel/mandates/${id}/evaluate?inline=true`, { method: "POST" }), (r) => `Evaluated ${r.evaluated}: ${Object.entries(r.counts || {}).map(([k, v]) => `${humanize(k)} ${v}`).join(", ")}.`)}>
                  <Play size={15} /> Evaluate all companies
                </button>
              </>
            )}
          </>
        )}
      />
      {canManage && (
        <div className="inline-bar">
          <input className="input grow" aria-label="Version note" placeholder="Version note: what changed and why" value={note} onChange={(e) => setNote(e.target.value)} />
          <button type="button" className="button primary" disabled={action.busy} onClick={save}><Save size={15} /> {isNew ? "Create mandate" : "Save as new version"}</button>
        </div>
      )}
      {action.feedback}
      <Tabs value={tab} onChange={setTab} tabs={[["criteria", "Criteria"], ["composite", "Ranking weights"], ["json", "JSON"], ["preview", "Preview"], ...(isNew ? [] : [["versions", "Version history"]])]} />
      {tab === "criteria" && (
        <div className="stack">
          <Panel title="Basics">
            <div className="panel-body form-grid">
              <Field label="Name"><input className="input" value={definition.name} onChange={(e) => setDefinition({ ...definition, name: e.target.value })} /></Field>
              <Field label="Description"><input className="input" value={definition.description || ""} onChange={(e) => setDefinition({ ...definition, description: e.target.value })} /></Field>
            </div>
          </Panel>
          <CriteriaEditor title="Hard constraints" subtitle="Eligibility. Unknown data yields “needs more information”, never a silent pass or fail, unless you choose otherwise per constraint."
            items={definition.hard_constraints || []} fields={fields} ops={ops} onChange={(items) => setDefinition({ ...definition, hard_constraints: items })} />
          <CriteriaEditor soft title="Soft preferences" subtitle="Thesis fit. Each matched preference adds its weight."
            items={definition.soft_preferences || []} fields={fields} ops={ops} onChange={(items) => setDefinition({ ...definition, soft_preferences: items })} />
        </div>
      )}
      {tab === "composite" && (
        <Panel title="Ranking weights" subtitle="How the composite opportunity score combines its parts. Missing components are dropped and the remaining weights renormalised."
          footer={<span>When founder quality is weighted, company quality leaves out its own founding-team criterion so the same evidence is not counted twice.</span>}>
          <div className="panel-body form-grid">
            {(components || []).map((c) => (
              <Field key={c} label={humanize(c)} hint={totalWeight ? `${Math.round((Number(composite.weights?.[c] || 0) / totalWeight) * 100)}% of the total` : undefined}>
                <input className="input" type="number" min="0" value={composite.weights?.[c] ?? 0} onChange={(e) => setComposite({ weights: { ...composite.weights, [c]: Number(e.target.value) } })} />
              </Field>
            ))}
            <Field label="Founding-team aggregation">
              <select className="select" value={composite.team_aggregation} onChange={(e) => setComposite({ team_aggregation: e.target.value })}>
                {(aggregations || []).map((a) => <option key={a} value={a}>{humanize(a)}</option>)}
              </select>
            </Field>
            <Field label="Data-confidence adjustment">
              <select className="select" value={composite.confidence_adjustment} onChange={(e) => setComposite({ confidence_adjustment: e.target.value })}>
                <option value="none">None</option><option value="shrink">Shrink low-confidence entities</option>
              </select>
            </Field>
            <label className="check full"><input type="checkbox" checked={Boolean(composite.rank_ineligible)} onChange={(e) => setComposite({ rank_ineligible: e.target.checked })} /> Also rank companies that fail hard constraints</label>
          </div>
        </Panel>
      )}
      {tab === "json" && (
        <Panel title="Definition JSON" subtitle="Saving validates the definition on the server; errors appear above."
          actions={<button type="button" className="button small" onClick={applyJson}>Apply to editor</button>}>
          <div className="panel-body"><textarea className="textarea code-input tall-code" aria-label="Mandate definition JSON" value={jsonText} onChange={(e) => setJsonText(e.target.value)} /></div>
        </Panel>
      )}
      {tab === "preview" && (
        <Panel title="Preview" subtitle={preview ? `${Object.entries(preview.counts || {}).map(([k, v]) => `${humanize(k)}: ${v}`).join(" · ")} of ${preview.sampled} companies sampled. Unsaved definition; nothing stored.` : undefined}>
          {preview ? (
            <SimpleTable head={["#", "Company", "Composite", "Thesis fit", "Eligibility"]} empty="No companies to rank." rows={preview.ranking.map((r, i) => (
              <tr key={r.company_id} className="clickable" onClick={() => go(`companies/${r.company_id}`)}>
                <td className="secondary-text">{i + 1}</td>
                <td><a className="primary-text" href={`#companies/${r.company_id}`} onClick={stop}>{r.name || r.domain}</a><div className="secondary-text">{r.domain}</div></td>
                <td>{fmtNum(r.composite, 1)}</td><td>{fmtNum(r.thesis_fit)}</td><td><Eligibility value={r.eligibility} /></td>
              </tr>
            ))} />
          ) : <Empty title="No preview yet">Press “Preview rankings” to rank companies under the current, unsaved definition.</Empty>}
        </Panel>
      )}
      {tab === "versions" && (
        <Panel title="Version history" subtitle="Every save is kept. Loading an old version puts it in the editor; save to make it current.">
          <Loaded state={versionsState}>
            {(data) => (
              <SimpleTable head={["Version", "Created", "By", "Note", ""]} rows={(data.rows || []).map((v) => (
                <tr key={v.mandate_version_id}>
                  <td className="primary-text">v{v.version}</td><td>{fmtStamp(v.created_at)}</td><td>{v.created_by}</td><td>{v.note}</td>
                  <td className="num">
                    <button type="button" className="button small" onClick={() => { setDefinition(v.definition); setTab("criteria"); action.setMessage(`Loaded v${v.version} into the editor. Save to make it the current version.`); }}>Load into editor</button>
                  </td>
                </tr>
              ))} />
            )}
          </Loaded>
        </Panel>
      )}
    </>
  );
}

/* -------------------------------------------------------------- analytics */

const PAID_PROVIDER_LABELS = {
  apify: "Apify",
  legacy_claude: "Claude diligence",
  intel_claude: "Intel Claude",
  crunchbase: "Crunchbase",
};
const SPEND_USD = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 4 });

function formatUsage(count, unit) {
  return `${fmtNum(count)} ${count === 1 ? unit.slice(0, -1) : unit}`;
}

export function Analytics() {
  const [cohort, setCohort] = useState(90);
  const [calType, setCalType] = useState("company");
  const [calKind, setCalKind] = useState("quality");
  const funnel = useIntel(`/api/intel/analytics/funnel?cohort_days=${cohort}`);
  const calibration = useIntel(`/api/intel/analytics/calibration?entity_type=${calType}&score_kind=${calKind}`);
  const signalsState = useIntel(`/api/intel/analytics/signals?entity_type=${calType}`);
  const agreement = useIntel("/api/intel/analytics/agreement");
  const sources = useIntel(`/api/intel/analytics/sources?cohort_days=${cohort}`);
  const spend = useIntel("/api/intel/analytics/spend");
  const signalLabel = useSignalLabels();
  const top = funnel.data?.stages?.[0]?.count || 0;
  const a = agreement.data;
  return (
    <>
      <PageHead eyebrow="Measure" title="Analytics"
        description="Is sourcing working? Funnel conversion, whether scores agree with investor judgement, which signals and sources lead to good opportunities, and what it costs." />
      <Panel title="Sourcing funnel" subtitle="Every stage follows the same cohort forward, so each rate compares like with like."
        actions={(
          <select className="select" aria-label="Cohort" value={cohort} onChange={(e) => setCohort(Number(e.target.value))}>
            {[30, 90, 180, 365].map((d) => <option key={d} value={d}>First seen in the last {d} days</option>)}
          </select>
        )}>
        <Loaded state={funnel} lines={6}>
          {(data) => (
            <SimpleTable head={["Stage", "Companies", "", "From previous", "From top"]} rows={(data.stages || []).map((s) => (
              <tr key={s.stage}>
                <td className="primary-text">{s.stage}</td>
                <td className="num">{fmtNum(s.count)}</td>
                <td className="bar-cell"><ScoreBar value={top ? (s.count / top) * 100 : 0} /></td>
                <td className="num">{pct(s.from_previous)}</td>
                <td className="num">{pct(s.from_top)}</td>
              </tr>
            ))} />
          )}
        </Loaded>
      </Panel>
      <div className="card-toolbar section-toolbar">
        <h2 className="section-title">Scores against judgement</h2>
        <div className="group">
          <Segmented options={[["company", "Companies", Building2], ["person", "Founders", UserRound]]} value={calType} onChange={setCalType} />
          <Segmented options={[["quality", "Quality"], ["temperature", "Temperature"]]} value={calKind} onChange={setCalKind} />
        </div>
      </div>
      <div className="grid-halves">
        <Panel title="Positive-verdict rate by score band"
          subtitle={`Uses the score each investor saw at their first rating. Unrated entities are excluded, not treated as negatives.${calibration.data ? ` ${fmtNum(calibration.data.evaluated)} evaluated.` : ""}`}>
          <Loaded state={calibration}>
            {(data) => (
              <SimpleTable head={["Band", "Evaluated", "Positive", "Rate", ""]} empty="No evaluations with score snapshots yet." rows={(data.bands || []).map((b) => (
                <tr key={b.band}>
                  <td className="primary-text">{b.band}</td><td className="num">{fmtNum(b.evaluated)}</td><td className="num">{fmtNum(b.positive)}</td>
                  <td className="num">{pct(b.positive_rate)}</td><td className="bar-cell"><ScoreBar value={(b.positive_rate || 0) * 100} /></td>
                </tr>
              ))} />
            )}
          </Loaded>
        </Panel>
        <Panel title="Signal usefulness" subtitle="Positive-verdict rate with and without each signal. Descriptive, not causal; small samples are flagged.">
          <Loaded state={signalsState}>
            {(data) => (
              <SimpleTable head={["Signal", "With", "Rate", "Without", "Rate", "Lift"]} empty="Needs evaluated entities." rows={(data.rows || []).map((s) => (
                <tr key={s.signal_type}>
                  <td>{signalLabel(s.signal_type)} {s.small_sample && <Badge tone="warn" title="Fewer than 20 entities with or without the signal">small sample</Badge>}</td>
                  <td className="num">{fmtNum(s.with_signal)}</td><td className="num">{pct(s.with_positive_rate)}</td>
                  <td className="num">{fmtNum(s.without_signal)}</td><td className="num">{pct(s.without_positive_rate)}</td>
                  <td className="num">{s.lift === null || s.lift === undefined ? "—" : `${s.lift > 0 ? "+" : ""}${(s.lift * 100).toFixed(0)} pts`}</td>
                </tr>
              ))} />
            )}
          </Loaded>
        </Panel>
      </div>
      <h2 className="section-title">Reviewer agreement</h2>
      <div className="stat-grid">
        <Stat label="Entities with 2+ reviews" value={a ? fmtNum(a.entities_with_multiple_reviews) : "—"} />
        <Stat label="Reviewer pairs" value={a ? fmtNum(a.pairs) : "—"} />
        <Stat label="Agreement" value={a && has(a.agreement_rate) ? pct(a.agreement_rate) : "—"} note="Positive vs not, across reviewer pairs" />
      </div>
      <Panel title="Discovery sources"
        subtitle={`Companies first seen in the last ${cohort} days count once per source. Shortlisted companies match a current mandate and received a positive investor verdict.`}>
        <Loaded state={sources}>
          {(data) => (
            <SimpleTable head={["Source", "Companies", "Thesis matches", "Match rate", "Evaluated", "Positive reviews", "Shortlisted"]}
              empty="No companies from discovery sources in this cohort." rows={(data.rows || []).map((s) => (
                <tr key={s.provider}>
                  <td className="primary-text">{humanize(s.provider)}</td>
                  <td className="num">{fmtNum(s.companies)}</td><td className="num">{fmtNum(s.eligible)}</td>
                  <td className="num">{pct(s.match_rate)}</td><td className="num">{fmtNum(s.evaluated)}</td>
                  <td className="num">{fmtNum(s.positive)}
                    {has(s.positive_rate_of_evaluated) && <div className="secondary-text">{pct(s.positive_rate_of_evaluated)} of reviewed</div>}
                  </td>
                  <td className="num">{fmtNum(s.shortlisted)}</td>
                </tr>
              ))} />
          )}
        </Loaded>
      </Panel>
      <Panel title="Paid provider usage" subtitle="Last 30 days across this installation. Repeats include scheduled refreshes. Unpriced usage has no recorded dollar amount.">
        <Loaded state={spend}>
          {(data) => (
            <SimpleTable head={["Provider", "Usage", "Repeated", "Reported", "Estimated", "Unpriced", "Limits"]}
              rows={(data.rows || []).map((p) => (
                <tr key={p.provider}>
                  <td><span className="primary-text">{PAID_PROVIDER_LABELS[p.provider]}</span>
                    <div className="secondary-text">{p.configured ? "Configured" : "Off or unavailable"}</div>
                  </td>
                  <td className="num">{has(p.units) ? formatUsage(p.units, p.unit) : "—"}
                    {p.provider === "apify" && <div className="secondary-text">{formatUsage(p.calls, "actor runs")}</div>}
                  </td>
                  <td className="num">{has(p.repeat_units) ? fmtNum(p.repeat_units) : "—"}
                    {p.tracked_units > 0 && <div className="secondary-text">of {fmtNum(p.tracked_units)} tracked</div>}
                  </td>
                  <td className="num">{has(p.reported_usd) ? SPEND_USD.format(p.reported_usd) : "—"}</td>
                  <td className="num">{has(p.estimated_usd) ? SPEND_USD.format(p.estimated_usd) : "—"}</td>
                  <td className="num">{has(p.unpriced_units) ? fmtNum(p.unpriced_units) : "—"}</td>
                  <td>{formatUsage(p.daily_limit, p.unit)}/day
                    {has(p.hourly_limit) && <div className="secondary-text">{formatUsage(p.hourly_limit, p.unit)}/hour</div>}
                    {has(p.monthly_limit_usd) && <div className="secondary-text">{usd(p.monthly_limit_usd)}/month</div>}
                  </td>
                </tr>
              ))} />
          )}
        </Loaded>
      </Panel>
    </>
  );
}

/* --------------------------------------------------------------- settings */

const HEX = /^#[0-9a-f]{6}$/i;
const LOGO_TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/svg+xml"]);
// The server accepts a data: URL up to 400,000 characters; base64 adds a
// third, so the file itself must stay under ~300 KB.
const MAX_LOGO_BYTES = 299_000;
const MAX_LOGO_CHARS = 400_000;

/** What the shell shows today: defaults, then the workspace firm name, then saved values. */
function effectiveBranding(workspace) {
  const stored = workspace?.settings?.branding || {};
  const saved = Object.fromEntries(Object.entries(stored).filter(([key, value]) => key in DEFAULT_BRANDING && value));
  return { ...DEFAULT_BRANDING, firm_name: workspace?.firm_name || "", ...saved };
}

function BrandingPanel({ workspace, canEdit, onChanged }) {
  const saved = effectiveBranding(workspace);
  const savedKey = JSON.stringify(saved);
  const [draft, setDraft] = useState(saved);
  const [logoError, setLogoError] = useState("");
  const action = useAction();
  useEffect(() => setDraft(saved), [savedKey]);
  const set = (key) => (e) => setDraft({ ...draft, [key]: e.target.value });
  const accentOk = HEX.test(draft.accent || "");
  const accent = accentOk ? draft.accent : DEFAULT_BRANDING.accent;
  const isData = String(draft.logo_url || "").startsWith("data:");
  // Preview only what the server would accept, so typing never fetches http:.
  const previewLogo = /^(https:\/\/\S+|data:image\/)/.test(draft.logo_url || "") ? draft.logo_url : "";
  const product = draft.product_name.trim() || DEFAULT_BRANDING.product_name;
  const firm = draft.firm_name.trim();
  const onLogo = (file) => {
    setLogoError("");
    if (!LOGO_TYPES.has(file.type)) {
      setLogoError("Use a PNG, JPEG, WebP or SVG image.");
      return;
    }
    if (file.size > MAX_LOGO_BYTES) {
      setLogoError(`That image is ${Math.round(file.size / 1024)} KB. Logos must be under 300 KB: export a smaller file, or link an https:// image instead.`);
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const url = String(reader.result || "");
      if (url.length > MAX_LOGO_CHARS) setLogoError("That image is too large once encoded. Logos must be under 300 KB.");
      else setDraft((d) => ({ ...d, logo_url: url }));
    };
    reader.onerror = () => setLogoError("Could not read that file.");
    reader.readAsDataURL(file);
  };
  const save = () => {
    if (!accentOk) {
      action.setError("The accent colour must be a hex value like #3448c5.");
      return;
    }
    const branding = {
      product_name: draft.product_name.trim(), firm_name: firm, logo_url: String(draft.logo_url || "").trim(), accent: draft.accent.toLowerCase(),
    };
    action.run(() => call("/api/intel/workspace/settings", { method: "PATCH", body: { values: { branding } } }), "Branding saved.")
      .then((r) => r && onChanged?.());
  };
  return (
    <Panel
      title="Branding"
      subtitle="Your product name, firm name, logo and accent colour, shown in the header, on the sign-in page and in the browser tab for everyone in this workspace."
      footer={(
        <>
          <span>{canEdit ? "Changes apply as soon as you save." : "Only workspace admins can change branding."}</span>
          <div className="actions">
            <button type="button" className="button ghost" disabled={!canEdit} onClick={() => { setDraft({ ...DEFAULT_BRANDING }); setLogoError(""); }}>Reset to defaults</button>
            <button type="button" className="button primary" disabled={!canEdit || action.busy} onClick={save}><Save size={15} /> Save branding</button>
          </div>
        </>
      )}
    >
      <div className="panel-body form-grid">
        <Field label="Product name" hint="up to 40 characters">
          <input className="input" maxLength={40} value={draft.product_name} onChange={set("product_name")} placeholder={DEFAULT_BRANDING.product_name} disabled={!canEdit} />
        </Field>
        <Field label="Firm name" hint={workspace?.firm_name ? `blank uses “${workspace.firm_name}”` : "up to 80 characters"}>
          <input className="input" maxLength={80} value={draft.firm_name} onChange={set("firm_name")} placeholder="Your firm" disabled={!canEdit} />
        </Field>
        <Field label="Logo URL" hint="an https:// image, or upload one below">
          <input className="input" type="url" value={isData ? "" : draft.logo_url} onChange={set("logo_url")} disabled={!canEdit}
            placeholder={isData ? `Uploaded image (${Math.round((draft.logo_url.length * 3) / 4 / 1024)} KB)` : "https://…"} />
        </Field>
        <div className="field">
          <span>Accent colour</span>
          <div className="color-field">
            <input type="color" aria-label="Pick the accent colour" value={accent.toLowerCase()} onChange={set("accent")} disabled={!canEdit} />
            <input className="input" aria-label="Accent colour hex" maxLength={7} value={draft.accent} onChange={set("accent")} disabled={!canEdit} />
          </div>
          {!accentOk && <span className="hint">Use a six-digit hex value like #3448c5.</span>}
        </div>
        <div className="field full">
          <span>Logo image<span className="hint"> · PNG, JPEG, WebP or SVG under 300 KB</span></span>
          <div className="logo-thumb">
            {previewLogo ? <img src={previewLogo} alt="Current logo" /> : <span className="secondary-text">{draft.logo_url ? "Not previewed: use an https:// image." : "No logo: the header shows a monogram."}</span>}
            <FileButton accept="image/png,image/jpeg,image/webp,image/svg+xml" className="button small" onFile={onLogo} disabled={!canEdit}><Upload size={13} /> Upload image</FileButton>
            {draft.logo_url && <button type="button" className="button small ghost" disabled={!canEdit} onClick={() => setDraft({ ...draft, logo_url: "" })}>Remove logo</button>}
          </div>
          {logoError && <Notice tone="error">{logoError}</Notice>}
        </div>
        <div className="field full">
          <span>Preview</span>
          <div className="brand-preview" style={{ "--brand": accent, "--brand-shadow": "transparent" }}>
            <div className="site-logo">
              {previewLogo
                ? <img src={previewLogo} alt={firm || product} />
                : <><span className="brand-mark" aria-hidden="true">{monogram({ firm_name: firm, product_name: product })}</span>{firm && <span className="brand-name">{firm}</span>}</>}
              <span className="site-logo-product">{product}</span>
            </div>
            <div className="actions" aria-hidden="true">
              <span className="nav-pill active">Overview</span>
              <span className="button primary">Primary action</span>
            </div>
          </div>
        </div>
        <div className="full">{action.feedback}</div>
      </div>
    </Panel>
  );
}

function JsonSettingEditor({ title, value, onSave, disabled, hint }) {
  const [text, setText] = useState(JSON.stringify(value, null, 2));
  const [error, setError] = useState("");
  useEffect(() => setText(JSON.stringify(value, null, 2)), [JSON.stringify(value)]);
  const save = () => {
    try {
      setError("");
      onSave(JSON.parse(text));
    } catch (e) {
      setError(`Invalid JSON: ${e.message}`);
    }
  };
  return (
    <Panel title={title} subtitle={hint}
      footer={disabled ? <span>Read only</span> : <><span>JSON</span><button type="button" className="button small primary" onClick={save}>Save</button></>}>
      <div className="panel-body">
        <textarea className="textarea code-input" aria-label={title} value={text} onChange={(e) => setText(e.target.value)} disabled={disabled} />
        {error && <Notice tone="error">{error}</Notice>}
      </div>
    </Panel>
  );
}

export function Settings({ member, workspace, onChanged }) {
  const [tab, setTab] = useState("workspace");
  const perms = new Set(member?.permissions || []);
  const ws = useIntel("/api/intel/workspace");
  const configs = useIntel(tab === "scoring" ? "/api/intel/scoring/configs" : null);
  const system = useIntel(tab === "system" ? "/api/intel/settings" : null);
  const registry = useIntel(tab === "signals" ? "/api/intel/signal-registry" : null);
  const audit = useIntel(tab === "audit" ? "/api/intel/audit" : null);
  const rubricCompany = useIntel(tab === "rubrics" ? "/api/intel/rubrics/company" : null);
  const rubricPerson = useIntel(tab === "rubrics" ? "/api/intel/rubrics/person" : null);
  const action = useAction();
  const [newMember, setNewMember] = useState({ handle: "", display_name: "", role: "analyst", passcode: "" });
  const [newWorkspace, setNewWorkspace] = useState({ slug: "", name: "", firm_name: "" });
  const [configDraft, setConfigDraft] = useState(null);
  const s = workspace?.settings || {};
  const canSettings = perms.has("manage_settings");
  const patch = (values) => action.run(() => call("/api/intel/workspace/settings", { method: "PATCH", body: { values } }), "Workspace settings saved.").then((r) => r && onChanged?.());
  const saveConfig = () => {
    let definition;
    try {
      definition = JSON.parse(configDraft.text);
    } catch (e) {
      action.setError(`Invalid JSON: ${e.message}`);
      return;
    }
    action.run(() => call("/api/intel/scoring/configs", { method: "POST", body: { definition, make_default: configDraft.makeDefault } }),
      (r) => `Saved ${r.config.config_id}${r.recompute_batches ? `; ${r.recompute_batches} recompute batches queued` : ""}.`)
      .then((r) => {
        if (r) {
          setConfigDraft(null);
          configs.reload();
        }
      });
  };
  return (
    <>
      <PageHead eyebrow="Workspace" title="Settings" description={`${workspace?.name || "This workspace"}${workspace?.slug ? ` · ${workspace.slug}` : ""}. Branding, review policy, members, scoring and system configuration.`} />
      <Tabs value={tab} onChange={setTab} tabs={[["workspace", "Workspace"], ["members", "Members"], ["scoring", "Scoring configs"], ["rubrics", "Evaluation rubrics"], ["system", "System settings"], ["signals", "Signal registry"], ["audit", "Audit log"]]} />
      {action.feedback}
      {tab === "workspace" && (
        <div className="stack">
          <BrandingPanel workspace={workspace} canEdit={canSettings} onChanged={onChanged} />
          <div className="grid-halves">
            <Panel title="Review policy">
              <div className="panel-body">
                <label className="check">
                  <input type="checkbox" checked={Boolean(s.blind_review)} disabled={!canSettings} onChange={(e) => patch({ blind_review: e.target.checked })} />
                  Blind review: hide scores and other investors’ verdicts until each investor submits their own evaluation
                </label>
              </div>
            </Panel>
            <Panel title="Outreach defaults" subtitle="Used in every new draft.">
              <form className="panel-body stacked" onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); patch({ outreach: { firm_intro: f.get("firm_intro"), signature: f.get("signature") } }); }}>
                <Field label="Firm introduction"><textarea className="textarea" name="firm_intro" defaultValue={s.outreach?.firm_intro || ""} placeholder="One short paragraph about your firm" disabled={!canSettings} /></Field>
                <Field label="Signature"><textarea className="textarea" name="signature" defaultValue={s.outreach?.signature || ""} disabled={!canSettings} /></Field>
                <div className="form-actions"><button type="submit" className="button small primary" disabled={!canSettings || action.busy}>Save</button></div>
              </form>
            </Panel>
            <JsonSettingEditor title="Verdicts" hint="The verdicts investors can choose in a review." value={s.verdicts || []} disabled={!canSettings} onSave={(v) => patch({ verdicts: v })} />
            <JsonSettingEditor title="Rejection reasons" hint="Structured reasons offered in a review." value={s.rejection_reasons || []} disabled={!canSettings} onSave={(v) => patch({ rejection_reasons: v })} />
            {member?.system_admin && (
              <Panel title="New workspace" subtitle="For another firm or team. Shared intelligence stays shared; mandates, evaluations, comments, outreach and collections stay private to each workspace.">
                <form className="panel-body form-grid" onSubmit={(e) => { e.preventDefault(); action.run(() => call("/api/intel/workspaces", { method: "POST", body: newWorkspace }), "Workspace created. Switch to it from your account menu.").then((r) => r && onChanged?.()); }}>
                  <Field label="Slug"><input className="input" required value={newWorkspace.slug} onChange={(e) => setNewWorkspace({ ...newWorkspace, slug: e.target.value })} /></Field>
                  <Field label="Workspace name"><input className="input" required value={newWorkspace.name} onChange={(e) => setNewWorkspace({ ...newWorkspace, name: e.target.value })} /></Field>
                  <Field label="Firm name" full><input className="input" value={newWorkspace.firm_name} onChange={(e) => setNewWorkspace({ ...newWorkspace, firm_name: e.target.value })} /></Field>
                  <div className="form-actions full"><button type="submit" className="button small primary" disabled={action.busy}>Create workspace</button></div>
                </form>
              </Panel>
            )}
          </div>
        </div>
      )}
      {tab === "members" && (
        <div className="grid-halves">
          <Panel title="Members">
            <Loaded state={ws}>
              {(data) => (
                <SimpleTable head={["Member", "Role", "Sign-in", "Added"]} rows={(data.members || []).map((m) => (
                  <tr key={m.member_id}>
                    <td><div className="name-cell"><Avatar name={m.display_name || m.handle} size="small" /><div><div className="primary-text">{m.display_name || m.handle}</div><div className="secondary-text">{m.handle}</div></div></div></td>
                    <td>{humanize(m.role)}</td>
                    <td>{m.handle === "admin" ? "Admin login" : "Passcode"}</td>
                    <td>{fmtDate(m.created_at)}</td>
                  </tr>
                ))} />
              )}
            </Loaded>
          </Panel>
          {perms.has("manage_members") ? (
            <Panel title="Add member" subtitle={`Members sign in with workspace “${workspace?.slug || ""}”, their handle and passcode.`}>
              <form className="panel-body form-grid" onSubmit={(e) => {
                e.preventDefault();
                action.run(() => call("/api/intel/workspace/members", { method: "POST", body: newMember }), "Member added.").then((r) => {
                  if (r) {
                    setNewMember({ handle: "", display_name: "", role: "analyst", passcode: "" });
                    ws.reload();
                  }
                });
              }}>
                <Field label="Handle"><input className="input" required autoComplete="off" value={newMember.handle} onChange={(e) => setNewMember({ ...newMember, handle: e.target.value })} /></Field>
                <Field label="Display name"><input className="input" value={newMember.display_name} onChange={(e) => setNewMember({ ...newMember, display_name: e.target.value })} /></Field>
                <Field label="Role">
                  <select className="select" value={newMember.role} onChange={(e) => setNewMember({ ...newMember, role: e.target.value })}>
                    {["viewer", "analyst", "admin", "owner"].map((r) => <option key={r} value={r}>{humanize(r)}</option>)}
                  </select>
                </Field>
                <Field label="Passcode" hint="8+ characters"><input className="input" type="password" required minLength={8} autoComplete="new-password" value={newMember.passcode} onChange={(e) => setNewMember({ ...newMember, passcode: e.target.value })} /></Field>
                <div className="form-actions full"><button type="submit" className="button small primary" disabled={action.busy}><Plus size={13} /> Add member</button></div>
              </form>
            </Panel>
          ) : <Panel title="Add member"><Quiet>Only owners can add members.</Quiet></Panel>}
        </div>
      )}
      {tab === "scoring" && (
        <div className="stack">
          <Notice tone="info">Universal scores use one default config per score kind. Editing creates a new immutable version; making it the default queues a background recompute, and old runs stay reproducible.</Notice>
          <Panel title="Scoring configs">
            <Loaded state={configs}>
              {(data) => (
                <SimpleTable head={["Config", "Kind", "Default", "Created", ""]} rows={(data.rows || []).map((c) => (
                  <tr key={c.config_id}>
                    <td><div className="mono">{c.config_id}</div>{c.definition?.description && <div className="secondary-text">{c.definition.description}</div>}</td>
                    <td>{SCORE_TITLES[c.score_kind] || humanize(c.score_kind)}</td>
                    <td>{c.is_default ? <Badge tone="ok">default</Badge> : ""}</td>
                    <td>{fmtDate(c.created_at)}<div className="secondary-text">{c.created_by}</div></td>
                    <td className="num">
                      <div className="actions">
                        <button type="button" className="button small" onClick={() => setConfigDraft({ text: JSON.stringify(c.definition, null, 2), makeDefault: false })}>Edit as new version</button>
                        {!c.is_default && member?.system_admin && (
                          <button type="button" className="button small" onClick={() => action.run(() => call(`/api/intel/scoring/configs/${encodeURIComponent(c.config_id)}/default`, { method: "POST" }), (r) => `Default changed; ${r.recompute_batches} recompute batches queued.`).then(() => configs.reload())}>Make default</button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))} />
              )}
            </Loaded>
          </Panel>
          {configDraft && (
            <Panel title="New config version"
              footer={(
                <>
                  {member?.system_admin
                    ? <label className="check"><input type="checkbox" checked={configDraft.makeDefault} onChange={(e) => setConfigDraft({ ...configDraft, makeDefault: e.target.checked })} /> Make default and recompute</label>
                    : <span />}
                  <div className="actions">
                    <button type="button" className="button small" onClick={() => setConfigDraft(null)}>Cancel</button>
                    <button type="button" className="button small primary" disabled={!canSettings || action.busy} onClick={saveConfig}>Save version</button>
                  </div>
                </>
              )}>
              <div className="panel-body"><textarea className="textarea code-input tall-code" aria-label="Config JSON" value={configDraft.text} onChange={(e) => setConfigDraft({ ...configDraft, text: e.target.value })} /></div>
            </Panel>
          )}
        </div>
      )}
      {tab === "rubrics" && (
        <div className="grid-halves">
          {[["company", rubricCompany], ["person", rubricPerson]].map(([type, r]) => (r.data ? (
            <JsonSettingEditor key={type} title={`${type === "company" ? "Company" : "Founder"} rubric · v${r.data.version}`} value={r.data.definition} disabled={!canSettings}
              hint="Saving creates a new rubric version; past evaluations keep the version they used."
              onSave={(v) => action.run(() => call(`/api/intel/rubrics/${type}`, { method: "PUT", body: { values: v } }), "Rubric saved.").then(() => r.reload())} />
          ) : <Panel key={type} title={type === "company" ? "Company rubric" : "Founder rubric"}><Loaded state={r}>{() => null}</Loaded></Panel>))}
        </div>
      )}
      {tab === "system" && (
        <Loaded state={system} lines={4}>
          {(data) => (
            <div className="grid-halves">
              {Object.entries(data || {}).map(([key, value]) => (
                <JsonSettingEditor key={key} title={humanize(key)} value={value} disabled={!member?.system_admin}
                  hint={key === "deep_crawl" ? "Crawl threshold is independent of founder scoring. exploration_rate reserves part of each batch for below-threshold companies." : undefined}
                  onSave={(v) => action.run(() => call(`/api/intel/settings/${key}`, { method: "PUT", body: { values: v } }), "Saved.").then(() => system.reload())} />
              ))}
            </div>
          )}
        </Loaded>
      )}
      {tab === "signals" && (
        <Panel title="Signal registry" subtitle="Every signal the platform can detect, and whether it counts toward scores.">
          <Loaded state={registry}>
            {(data) => (
              <SimpleTable head={["Signal", "Category", "Entity", "Scoring", "Kind", "Detector", "Description"]} rows={(data.rows || []).map((r) => (
                <tr key={r.signal_type}>
                  <td><div className="primary-text">{r.label}</div><div className="secondary-text mono">{r.signal_type}</div></td>
                  <td>{humanize(r.category)}</td><td>{humanize(r.entity_type)}</td>
                  <td>{r.scoring ? "Yes" : <Badge tone="muted">non-scoring</Badge>}</td>
                  <td>{r.enduring ? "Enduring" : "Event"}</td><td>{r.detector}</td><td className="secondary-text">{r.description}</td>
                </tr>
              ))} />
            )}
          </Loaded>
        </Panel>
      )}
      {tab === "audit" && (
        <Panel title="Audit log" subtitle="The latest changes in this workspace.">
          <Loaded state={audit}>
            {(data) => (
              <SimpleTable head={["When", "Actor", "Action", "Entity"]} rows={(data.rows || []).map((a) => (
                <tr key={a.audit_id}>
                  <td>{fmtDateTime(a.created_at)}</td><td>{a.actor}</td><td>{humanize(a.action)}</td>
                  <td>{a.entity_type} <span className="secondary-text mono">{a.entity_id}</span></td>
                </tr>
              ))} />
            )}
          </Loaded>
        </Panel>
      )}
    </>
  );
}

export const Companies = () => <EntityBrowser type="company" />;
export const Founders = () => <EntityBrowser type="person" />;
export { useIntel, go };
