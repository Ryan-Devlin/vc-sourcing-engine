// Pipeline and operations pages: screening deal flow, CertStream, funnel
// attrition, domain intake and crawler, SEC Form D, talent monitor, LLM review
// queue, competitive landscapes and system health. The app shell (shell.jsx)
// owns navigation, auth and branding; presentation comes from theme.css and
// ui.jsx, with the few page-specific pieces in pages-legacy.css.
//
// The screening model behind these pages encodes one built-in investment
// thesis. Its outputs are labelled neutrally ("Fit score", "Legacy thesis
// fit") so the product reads the same for any firm.
import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import {
  Bot, Download, FileSpreadsheet, Globe2, MailCheck, Pause, Play, RefreshCw,
  RotateCcw, Search, Upload, Users, XCircle,
} from "lucide-react";
import { addedAtValue, daysAgoLabel, dealAgeLabel, formatCount as fmt } from "./domain";
import {
  Badge, Empty, Field, KV, Loading, Modal, Notice, PageHead, Pager, Panel,
  Score, Segmented, Stat, Tabs, Toast, humanize,
} from "./ui";
import "./pages-legacy.css";

/* ------------------------------------------------------------------ constants */

const EYEBROW = "Discovery pipeline";
const BUCKET_TABS = [
  ["investable", "Investable"],
  ["review", "Needs review"],
  ["denied", "Hard denied"],
  ["yes", "Labelled YES"],
  ["no", "Labelled NO"],
];
const ZONE_BUCKET_TABS = BUCKET_TABS.filter(([id]) => id !== "denied");
const LABEL_REJECT_REASONS = [
  ["wrong_fit", "Wrong thesis fit"],
  ["consumer", "Consumer company"],
  ["services_consulting", "Services or consulting"],
  ["too_late_stage", "Too late-stage"],
  ["portfolio_conflict", "Too close to portfolio"],
  ["weak_product", "Weak or unclear product"],
  ["wrong_geography", "Wrong geography"],
  ["not_a_company", "Not a real company"],
  ["other", "Other"],
];
const FAST_REJECT_REASONS = [
  ["wrong_fit", "Wrong thesis fit"],
  ["crowded_market", "Crowded market"],
  ["weak_product", "Weak or unclear product"],
  ["services_consulting", "Services or consulting"],
  ["consumer", "Consumer company"],
  ["too_late_stage", "Too late-stage"],
  ["portfolio_conflict", "Too close to portfolio"],
  ["wrong_geography", "Wrong geography"],
  ["not_a_company", "Not a real company"],
  ["other", "Other"],
];

/* ------------------------------------------------------------------ formatting */

const pct = (value) => `${(Number(value || 0) * 100).toFixed(1)}%`;
const num = (value) => Number(value || 0).toLocaleString();
const has = (value) => value !== null && value !== undefined && value !== "";
const words = (value) => String(value || "").replaceAll("_", " ");

function statusTone(value) {
  const s = String(value || "").toLowerCase();
  if (["healthy", "ok", "completed", "verified", "running", "succeeded", "done"].includes(s)) return "ok";
  if (["error", "failed", "unhealthy", "critical", "down"].includes(s)) return "bad";
  if (["warning", "degraded", "queued", "reviewing", "researching", "exporting", "starting", "pending"].includes(s)) return "warn";
  return "muted";
}
function bucketTone(bucket) {
  const b = String(bucket || "").toLowerCase();
  if (["priority", "investable"].includes(b)) return "ok";
  if (["reject", "hard_denied", "screened_out", "denied"].includes(b)) return "muted";
  return "warn";
}
function decisionTone(decision) {
  const d = String(decision || "").toUpperCase();
  return d === "KEEP" ? "ok" : d === "REJECT" ? "bad" : "warn";
}
function apiSort(sort) {
  // These strings are the API's sort parameter values, not display copy.
  const names = {
    company_name: sort.direction === "asc" ? "Company: A to Z" : "Company: Z to A",
    domain: sort.direction === "asc" ? "Domain: A to Z" : "Domain: Z to A",
    fit_score: sort.direction === "asc" ? "Fit: low to high" : "Fit: high to low",
    updated_at: sort.direction === "asc" ? "Oldest classified" : "Recently classified",
    added_at: sort.direction === "asc" ? "Date added: oldest first" : "Date added: newest first",
  };
  return names[sort.key] || "Recently classified";
}
function shortClaudeReason(value) {
  const reason = String(value || "No written reason was saved for this decision.")
    .replace(/\s+/g, " ")
    .trim();
  return reason.length > 260 ? `${reason.slice(0, 257)}…` : reason;
}
function moneyCompact(value) {
  const amount = Number(value || 0);
  if (!amount) return "Undisclosed";
  if (amount >= 1_000_000) return `$${(amount / 1_000_000).toFixed(amount >= 10_000_000 ? 0 : 1)}M`;
  if (amount >= 1_000) return `$${Math.round(amount / 1_000)}K`;
  return `$${amount.toLocaleString()}`;
}
function claudeScorecard(row) {
  const d = row.claude_dimensions || {};
  const dimensions = [
    ["Thesis", d.thesis_fit], ["Enterprise", d.enterprise_value],
    ["Product", d.product_depth], ["Moat", d.technical_moat],
    ["Stage", d.stage_fit], ["Evidence", d.evidence_confidence],
  ].filter(([, value]) => value !== "" && value !== undefined);
  const breakdown = dimensions.length ? ` ${dimensions.map(([name, value]) => `${name} ${value}/5`).join(" · ")}.` : "";
  const unknowns = row.claude_unknowns && row.claude_unknowns !== "none" ? ` Unknowns: ${row.claude_unknowns}.` : "";
  const rationale = row.claude_reasoning || "No written rationale.";
  const concern = row.claude_concerns && !rationale.includes(row.claude_concerns)
    ? ` Concern: ${row.claude_concerns}.` : "";
  return shortClaudeReason(`${rationale}.${concern}${breakdown}${unknowns}`);
}
function claudePending(row) {
  return ["queued", "reviewing"].includes(String(row.claude_queue_status || "").toLowerCase());
}
function platformRecommendation(row) {
  const bucket = String(row.routing_bucket || "").toLowerCase();
  if (bucket === "priority") return ["ok", "Platform · Investable"];
  if (["reject", "hard_denied", "screened_out"].includes(bucket)) return ["muted", "Platform · Denied"];
  return ["warn", "Platform · Review"];
}
function signalCheckedLabel(value) {
  if (!value) return "Signals not checked";
  const checked = new Date(value);
  if (Number.isNaN(checked.getTime())) return "Signals checked";
  return `Signals checked ${dealAgeLabel(value).toLowerCase()}`;
}
function scorecardTitle(row) {
  const card = row.scorecard && typeof row.scorecard === "object" ? row.scorecard : {};
  const labels = {
    thesis: "Thesis", product: "Product", buyer: "Buyer",
    technical_depth: "Technical", wedge: "Wedge", moat: "Moat", team: "Team",
  };
  const parts = Object.entries(labels)
    .filter(([key]) => Number.isFinite(Number(card[key])))
    .map(([key, label]) => `${label}: ${Number(card[key])}/100`);
  return parts.length ? parts.join(" · ") : "Screening score";
}
function validateDomainInput(value) {
  const text = String(value || "").trim();
  if (!text) return { domain: "", error: "Enter a domain or website URL." };
  try {
    const parsed = new URL(text.includes("://") ? text : `https://${text}`);
    const host = parsed.hostname.toLowerCase().replace(/^www\./, "").replace(/\.$/, "");
    const labels = host.split(".");
    const validLabels = labels.length >= 2 && labels.every((label) =>
      label && label.length <= 63 && !label.startsWith("-") &&
      !label.endsWith("-") && /^[a-z0-9-]+$/i.test(label)
    );
    const validTld = labels.at(-1)?.length >= 2 && /^(?:[a-z]{2,63}|xn--[a-z0-9-]+)$/i.test(labels.at(-1));
    if (!validLabels || !validTld || /^\d+(?:\.\d+){3}$/.test(host)) {
      throw new Error("invalid host");
    }
    return { domain: host, error: "" };
  } catch {
    return { domain: "", error: "Enter a complete domain such as company.com or https://company.ai." };
  }
}
function durationLabel(seconds) {
  // Absent and instant must not render the same: a check we cannot time is
  // not a check that answered immediately.
  if (seconds === null || seconds === undefined) return "";
  const value = Number(seconds);
  if (!Number.isFinite(value) || value < 0) return "";
  if (value < 1) return "<1s";
  if (value < 90) return `${Math.round(value)}s`;
  if (value < 5400) return `${(value / 60).toFixed(value < 600 ? 1 : 0)}m`;
  if (value < 172800) return `${(value / 3600).toFixed(1)}h`;
  return `${(value / 86400).toFixed(1)}d`;
}
const localTime = (value) => (value ? new Date(value).toLocaleString() : "—");

/* ------------------------------------------------------------------ API */

const AdminContext = createContext({ admin: false, requestLogin: () => {} });
const useAdmin = () => useContext(AdminContext);
const inflightGets = new Map();
const responseCache = new Map();
const RESPONSE_CACHE_MS = 60_000;

async function api(path, options = {}) {
  const method = String(options.method || "GET").toUpperCase();
  const request = async () => {
    const attempts = method === "GET" ? 2 : 1;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const controller = new AbortController();
      const timeout = window.setTimeout(() => controller.abort(), method === "GET" ? 15000 : 12000);
      let r;
      try {
        r = await fetch(path, {
          headers: {
            ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
            ...(options.headers || {}),
          },
          ...options,
          signal: options.signal || controller.signal,
        });
      } catch (error) {
        if (error.name === "AbortError") throw new Error("The server took too long to save. Please retry.");
        throw error;
      } finally {
        window.clearTimeout(timeout);
      }
      if (r.ok) return r.json();
      const text = await r.text();
      let payload;
      try { payload = JSON.parse(text); } catch {}
      if ([502, 503, 504].includes(r.status) && attempt < attempts - 1) {
        await new Promise((resolve) => setTimeout(resolve, 300));
        continue;
      }
      const error = new Error(payload?.message || text || `Request failed ${r.status}`);
      error.status = r.status;
      error.payload = payload;
      throw error;
    }
    throw new Error("Service temporarily unavailable");
  };
  if (method !== "GET") {
    // A mutation can affect several homepage views. Never hydrate a later
    // navigation from pre-mutation data.
    responseCache.clear();
    return request();
  }
  if (inflightGets.has(path)) return inflightGets.get(path);
  const pending = request()
    .then((data) => {
      responseCache.set(path, { data, savedAt: Date.now() });
      return data;
    })
    .finally(() => inflightGets.delete(path));
  inflightGets.set(path, pending);
  return pending;
}
async function requestClaudeReview(domain, overrideDailyLimit = false) {
  return api(`/api/claude/review/${encodeURIComponent(domain)}`, {
    method: "POST",
    body: JSON.stringify({ override_daily_limit: overrideDailyLimit }),
  });
}
async function waitForClaude(domain, onStatus) {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    const state = await api(`/api/claude/review/${encodeURIComponent(domain)}`);
    onStatus(state.status);
    if (state.status === "completed") return state.result;
    if (state.status === "failed") throw new Error(state.error || "LLM review failed");
    await new Promise((resolve) => setTimeout(resolve, 3000));
  }
  throw new Error("The LLM review is still queued and will continue in the background");
}
function useApi(path, deps = []) {
  const cached = responseCache.get(path);
  const [state, set] = useState(() => ({
    data: cached && Date.now() - cached.savedAt < RESPONSE_CACHE_MS ? cached.data : null,
    error: "",
    loading: true,
  }));
  useEffect(() => {
    let live = true;
    let retryTimer = null;
    // Refresh in place. Clearing or hiding previously rendered data here makes
    // tall cards/tables collapse to a one-line loader, which changes the page
    // height and forces the browser to move the user's scroll position.
    set((s) => ({ ...s, loading: true, error: "" }));
    const load = () => {
      api(path)
        .then((data) => live && set({ data, error: "", loading: false }))
        .catch(() => {
          if (!live) return;
          // Containers are swapped during deploys. Keep stale content when
          // available, otherwise show a neutral loader, and retry until the
          // replacement is healthy instead of pinning a permanent 502 card.
          set((current) => ({ ...current, error: "", loading: !current.data }));
          retryTimer = window.setTimeout(load, 1000);
        });
    };
    load();
    return () => {
      live = false;
      if (retryTimer) window.clearTimeout(retryTimer);
    };
  }, deps);
  return state;
}

/* ------------------------------------------------------------------ shared pieces */

function ErrorBox({ children }) {
  return <Notice tone="error">{children}</Notice>;
}

function SectionHead({ title, description, actions }) {
  return (
    <div className="ops-section-head">
      <div>
        <h2>{title}</h2>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </div>
  );
}

/** A worker's state with its controls. state: "ok" | "warn" | "" (paused). */
function WorkerStrip({ state = "", title, detail, label, children }) {
  return (
    <section className="ops-strip" aria-label={label || title}>
      <div className="ops-strip-state">
        <span className={`status-pill ${state}`}><span className="status-dot" />{title}</span>
        {detail && <span className="secondary-text">{detail}</span>}
      </div>
      {children && <div className="actions">{children}</div>}
    </section>
  );
}

/** ui.Pager counts by offset; these pages count by page number. */
function PageNav({ page, setPage, total, pageSize = 100 }) {
  return (
    <Pager
      offset={(page - 1) * pageSize}
      limit={pageSize}
      total={total}
      onChange={(offset) => setPage(Math.floor(offset / pageSize) + 1)}
    />
  );
}

function DeferredContent({ children, minHeight = 260 }) {
  const [ready, setReady] = useState(false);
  const anchor = useRef(null);
  useEffect(() => {
    if (ready) return undefined;
    if (!("IntersectionObserver" in window)) {
      setReady(true);
      return undefined;
    }
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return;
        setReady(true);
        observer.disconnect();
      },
      { rootMargin: "700px 0px" },
    );
    if (anchor.current) observer.observe(anchor.current);
    return () => observer.disconnect();
  }, [ready]);
  return (
    <div ref={anchor} className="ops-deferred" style={{ minHeight }}>
      {ready ? children : null}
    </div>
  );
}

function FitScore({ value, title, big = false }) {
  return <Score value={has(value) ? value : null} title={title} big={big} />;
}

/** The LLM's decision, with its rationale and rubric on hover or focus. */
function ReviewBadge({ row, prefix = "" }) {
  const score = row.claude_score !== "" && row.claude_score !== undefined
    ? ` · ${row.claude_score}${prefix ? "/100" : ""}` : "";
  return (
    <span className="ops-tip-anchor" tabIndex={0}>
      <Badge tone={decisionTone(row.claude_decision)}>{prefix}{row.claude_decision}{score}</Badge>
      <span className="ops-tip" role="tooltip">{claudeScorecard(row)}</span>
    </span>
  );
}

function PendingBadge({ row }) {
  const reviewing = String(row.claude_queue_status || "").toLowerCase() === "reviewing";
  return (
    <Badge tone="violet" title={reviewing ? "The LLM review is running now" : "Waiting in the durable LLM review queue"}>
      <Bot size={13} aria-hidden="true" /> {reviewing ? "LLM reviewing" : "Queued for LLM review"}
    </Badge>
  );
}

function DealStatus({ row, workflow = false }) {
  const [platformTone, platformLabel] = platformRecommendation(row);
  const claudeReject = String(row.claude_decision || row.decision || "").toUpperCase() === "REJECT";
  const humanYes = String(row.manual_override_target || row.label || "").toLowerCase() === "yes";
  const stage = String(row.tracking_status || "tracking").toLowerCase();
  const stageLabel = stage === "reached_out" ? "Reached out" : stage === "meeting" ? "Meeting" : "Tracking";
  return (
    <>
      {workflow && <Badge tone="solid">{stageLabel}</Badge>}
      {!workflow && humanYes && <Badge tone="ok">Human · YES</Badge>}
      <Badge tone={platformTone}>{platformLabel}</Badge>
      {workflow && claudeReject && <Badge tone="warn">Human override</Badge>}
    </>
  );
}

function GreenFlagTags({ row }) {
  const claudeVerifiedYes = String(row.claude_decision || row.decision || "").toUpperCase() === "KEEP";
  const humanYes = String(row.manual_override_target || row.label || "").toLowerCase() === "yes";
  // Tracking is an explicit human override: keep verified positive signals
  // visible there even when the LLM's overall decision was REJECT.
  const trackedOverride = row.tracked === true;
  if (!claudeVerifiedYes && !humanYes && !trackedOverride) return null;
  const claudeFlags = Array.isArray(row.claude_green_flags)
    ? row.claude_green_flags
    : Array.isArray(row.green_flags) ? row.green_flags : [];
  const websiteFlags = Array.isArray(row.website_green_flags) ? row.website_green_flags : [];
  // Merging two sources means the same flag can arrive twice, so this dedup
  // has to stay -- but on the type *and* the label. On the type alone it threw
  // away the second employer and the second school, which is the same mistake
  // normalize_green_flags was making on the server and undid the fix there.
  const flagKey = (flag) => `${String(flag.type || "")}|${String(flag.label || "").toLowerCase()}`;
  const flags = [...claudeFlags, ...websiteFlags].filter((flag, index, all) =>
    index === all.findIndex((candidate) => flagKey(candidate) === flagKey(flag))
  );
  if (!flags.length) return null;
  return (
    <div className="tag-row" aria-label="Positive diligence signals">
      {flags.slice(0, 6).map((flag) => {
        const source = /^https?:\/\//i.test(String(flag.source || "")) ? flag.source : "";
        const Tag = source ? "a" : "span";
        return (
          <Tag
            className="tag ops-flag"
            key={flagKey(flag)}
            title={flag.evidence || "Verified by diligence"}
            {...(source ? { href: source, target: "_blank", rel: "noreferrer" } : {})}
          >
            {flag.label}
          </Tag>
        );
      })}
    </div>
  );
}

function TrackButton({ row, onChanged }) {
  const { admin, requestLogin } = useAdmin();
  const [tracked, setTracked] = useState(Boolean(row.tracked));
  const [busy, setBusy] = useState(false);
  useEffect(() => setTracked(Boolean(row.tracked)), [row.domain, row.tracked]);
  return (
    <button
      type="button"
      className={`button small${tracked ? "" : " outline"}`}
      disabled={tracked || busy}
      title={tracked ? "Already tracking" : "Add to the shared Tracking view"}
      onClick={async () => {
        if (!admin) return requestLogin();
        setBusy(true);
        try {
          await api("/api/tracking", { method: "POST", body: JSON.stringify({ domain: row.domain }) });
          setTracked(true);
          onChanged?.();
          window.dispatchEvent(new CustomEvent("tracking-changed"));
        } finally {
          setBusy(false);
        }
      }}
    >
      {busy ? "Saving…" : tracked ? "Tracking" : "Track"}
    </button>
  );
}

function LabelModal({ target, onClose, onSaved }) {
  const [rating, setRating] = useState(target.rating ?? (target.label === "yes" ? 85 : 10));
  const [reason, setReason] = useState("wrong_fit");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const rejecting = target.label === "no";
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      await api("/api/labels", {
        method: "POST",
        body: JSON.stringify({
          domain: target.domain,
          label: target.label,
          rating: Number(rating),
          reason: rejecting ? `manual_reject:${reason}${note.trim() ? ` — ${note.trim()}` : ""}` : "react_review",
        }),
      });
      onSaved();
    } catch (requestError) {
      setError(requestError.payload?.detail || requestError.message || "Decision could not be saved. Please retry.");
    } finally {
      setSaving(false);
    }
  };
  return (
    <Modal
      title={`Mark ${target.domain} ${target.label.toUpperCase()}`}
      onClose={onClose}
      footer={<>
        <button type="button" className="button" onClick={onClose}>Cancel</button>
        <button type="button" className="button primary" disabled={saving} onClick={save}>
          {saving ? "Saving…" : "Save decision"}
        </button>
      </>}
    >
      <Field label="Fit score" hint="0–100">
        <input className="input" type="number" min="0" max="100" value={rating} onChange={(e) => setRating(e.target.value)} />
      </Field>
      {rejecting && <>
        <Field label="Why are you rejecting it?">
          <select className="select" value={reason} onChange={(e) => setReason(e.target.value)}>
            {LABEL_REJECT_REASONS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select>
        </Field>
        <Field label="Short note" hint="optional, one sentence">
          <textarea className="textarea" rows="2" maxLength="240" value={note} onChange={(e) => setNote(e.target.value)} placeholder="What specifically made this a no?" />
        </Field>
      </>}
      <Notice tone="error">{error}</Notice>
    </Modal>
  );
}

function RejectButton({ row, onSaved }) {
  const { admin, requestLogin } = useAdmin();
  const [target, setTarget] = useState(null);
  return <>
    <button type="button" className="button small danger" title="Reject to Hard denied and NO" onClick={() => {
      if (!admin) return requestLogin();
      setTarget({ domain: row.domain, label: "no", rating: Number(row.fit_score || row.rating || row.score || 0) });
    }}>Reject</button>
    {target && (
      <LabelModal target={target} onClose={() => setTarget(null)} onSaved={() => {
        setTarget(null);
        onSaved?.();
      }} />
    )}
  </>;
}

function OverrideModal({ domain, onClose, onOverride }) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal
      title="Daily LLM call limit reached"
      onClose={onClose}
      footer={<>
        <button type="button" className="button" disabled={busy} onClick={onClose}>Cancel</button>
        <button type="button" className="button primary" disabled={busy} onClick={async () => {
          setBusy(true);
          try { await onOverride(); } finally { setBusy(false); }
        }}>
          {busy ? "Sending…" : "Override and send"}
        </button>
      </>}
    >
      <p className="signal-copy" style={{ margin: 0 }}>
        LLM review has reached today’s configured call limit. Override it for <strong>{domain}</strong> and send one additional paid call?
      </p>
    </Modal>
  );
}

const CLAMP_KEYS = new Set(["company_name", "title", "description", "snippet", "thesis_pillar", "Detail", "detail", "error"]);
const SHORT_CLAMP_KEYS = new Set(["Detail", "detail", "error"]);

function Table({ rows, columns, onLabel, onReject, onClaude, claudeBusy, sort, onSort, onTrack }) {
  // The header is never dropped, even with nothing to show. It carries the
  // sort controls, so returning early on an empty result took away the only
  // way to undo the ordering that emptied it.
  const empty = !rows?.length;
  const hasActions = Boolean(onLabel || onReject || onClaude || onTrack);
  return (
    <div className="table-wrap">
      <table className={columns.length > 6 ? "ops-dense" : undefined}>
        <thead>
          <tr>
            {columns.map((c) => {
              const active = sort?.key === c.key;
              return (
                <th key={c.key} className={c.num ? "num" : undefined}
                  aria-sort={c.sortable && onSort && active ? (sort.direction === "asc" ? "ascending" : "descending") : undefined}>
                  {c.sortable && onSort ? (
                    <button type="button" className={`sort${active ? " active" : ""}`} onClick={() => onSort(c.key)}>
                      {c.label}
                      <span aria-hidden="true">{active ? (sort.direction === "asc" ? "↑" : "↓") : "↕"}</span>
                    </button>
                  ) : c.label}
                </th>
              );
            })}
            {hasActions && <th>Actions</th>}
          </tr>
        </thead>
        <tbody>
          {empty && (
            <tr>
              <td colSpan={columns.length + (hasActions ? 1 : 0)}>
                <Empty>No records found.</Empty>
              </td>
            </tr>
          )}
          {(rows || []).map((row, i) => {
            const bucketed = Number(row.manual_override || 0) === 1 || Boolean(row.manual_override_target || row.label);
            const bucketLabel = String(row.manual_override_target || row.label || "").toUpperCase();
            return (
              <tr key={row.domain || i}>
                {columns.map((c) => (
                  <td key={c.key} className={c.num ? "num" : undefined} style={c.minWidth ? { minWidth: c.minWidth } : undefined}>
                    {c.render ? c.render(row) : CLAMP_KEYS.has(c.key) ? (
                      <span className={`ops-clamp${SHORT_CLAMP_KEYS.has(c.key) ? " short" : ""}`} title={String(row[c.key] ?? "")}>
                        {String(row[c.key] ?? "")}
                      </span>
                    ) : String(row[c.key] ?? "")}
                  </td>
                ))}
                {hasActions && (
                  <td>
                    <div className="ops-row-actions">
                      {onLabel && (
                        <button type="button" className="button small" disabled={bucketed}
                          title={bucketed ? `Already bucketed ${bucketLabel}` : "Move to YES"}
                          onClick={() => onLabel(row, "yes")}>
                          Yes
                        </button>
                      )}
                      {onReject && (
                        <button type="button" className="button small danger" disabled={bucketed}
                          title={bucketed ? `Already bucketed ${bucketLabel}` : "Reject to Hard denied and NO"}
                          aria-label={`Reject ${row.domain}`}
                          onClick={() => onReject(row)}>
                          Reject
                        </button>
                      )}
                      {onClaude && (
                        <button type="button" className="button small"
                          disabled={claudeBusy === row.domain || Boolean(row.claude_decision) || claudePending(row)}
                          title={row.claude_decision
                            ? `Reviewed: ${row.claude_decision}`
                            : claudePending(row) ? "Already queued for LLM review" : "Send this company for LLM review"}
                          onClick={() => onClaude(row)}>
                          <Bot size={13} aria-hidden="true" />
                          {claudeBusy === row.domain
                            ? "Reviewing…"
                            : row.claude_decision
                              ? "Reviewed"
                              : claudePending(row)
                                ? String(row.claude_queue_status).toLowerCase() === "reviewing" ? "LLM reviewing" : "Queued"
                                : "Send to LLM"}
                        </button>
                      )}
                      {onTrack && row.domain && (
                        // TrackButton owns its admin gate, busy state and label,
                        // and broadcasts "tracking-changed" so the Tracking view
                        // updates without this table knowing about it.
                        <TrackButton row={row} onChanged={() => onTrack(row)} />
                      )}
                    </div>
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const ADDED_COLUMN = {
  key: "added_at",
  label: "Date added",
  // Sorts newest-to-oldest and back. Ordering by the date is what makes "what
  // came in recently" legible without hiding anything.
  sortable: true,
  render: (row) => (
    <span className="ops-nowrap" title={addedAtValue(row) || "unknown"}>
      {daysAgoLabel(addedAtValue(row))}
    </span>
  ),
};
const companyCols = [
  {
    key: "company_name", label: "Company", sortable: true, minWidth: 150,
    render: (r) => <span className="primary-text ops-clamp" title={r.company_name || ""}>{r.company_name}</span>,
  },
  {
    key: "domain", label: "Domain", sortable: true,
    render: (r) => <a className="ops-link" href={r.final_url || `https://${r.domain}`} target="_blank" rel="noreferrer">{r.domain}</a>,
  },
  {
    key: "routing_bucket", label: "Bucket",
    render: (r) => r.routing_bucket ? <Badge tone={bucketTone(r.routing_bucket)}>{humanize(r.routing_bucket)}</Badge> : "—",
  },
  {
    key: "fit_score", label: "Fit score", sortable: true, num: true,
    render: (r) => <FitScore value={r.fit_score} title={scorecardTitle(r)} />,
  },
  {
    // Evidence-backed flags the screener already found in the page: the
    // specific label, not a category, because "Ex-Google" and "MIT team" are
    // the whole point. Every tag carries the sentence it came from in its
    // tooltip -- a pedigree claim with no evidence trail is not a signal
    // anyone should act on. Not sortable: these live inside record_json.
    key: "website_green_flags", label: "Signals", minWidth: 120,
    render: (r) => {
      const flags = Array.isArray(r.website_green_flags) ? r.website_green_flags : [];
      if (!flags.length) return <span className="secondary-text">—</span>;
      return (
        <div className="tag-row">
          {flags.map((flag, index) => (
            <span key={`${flag.type || "flag"}-${index}`} className="tag" title={flag.evidence || flag.label || ""}>
              {flag.label}
            </span>
          ))}
        </div>
      );
    },
  },
  {
    key: "claude_decision", label: "LLM review",
    render: (r) => r.claude_decision ? <ReviewBadge row={r} /> : <span className="secondary-text">Not reviewed</span>,
  },
  {
    key: "thesis_pillar", label: "Category",
    render: (r) => {
      const value = words(r.thesis_pillar);
      return <span className="ops-clamp" title={value}>{value}</span>;
    },
  },
  ADDED_COLUMN,
  { key: "description", label: "Description", minWidth: 200 },
];
const basketCols = [
  {
    key: "domain", label: "Domain",
    render: (row) => <a className="ops-link" href={row.url} target="_blank" rel="noreferrer">{row.domain}</a>,
  },
  { key: "rating", label: "Fit score", num: true, render: (row) => <FitScore value={row.rating} /> },
  ADDED_COLUMN,
];

/** One company in a card grid: score, name, status, description, actions. */
function DealCard({ row, badges, children, actions }) {
  const fullText = row.description || row.claude_summary || row.claude_reasoning || "Company description is being enriched.";
  const text = row.description || row.claude_summary || shortClaudeReason(row.claude_reasoning) || "Company description is being enriched.";
  const stamp = row.classified_at || row.updated_at;
  return (
    <article className="ops-deal">
      <div className="ops-deal-top">
        <FitScore value={row.fit_score} title={scorecardTitle(row)} big />
        <span className="secondary-text" title={stamp}>{dealAgeLabel(stamp)}</span>
      </div>
      <div>
        <h3 className="ops-deal-name">{row.company_name || row.domain}</h3>
        <a className="ops-link" href={row.final_url || `https://${row.domain}`} target="_blank" rel="noreferrer">{row.domain}</a>
      </div>
      <div className="tag-row">
        {badges}
        <span className="tag">{words(row.thesis_pillar || "uncategorized")}</span>
      </div>
      <p className="ops-deal-desc" title={fullText}>{text}</p>
      <GreenFlagTags row={row} />
      {children}
      {actions && <div className="ops-deal-foot">{actions}</div>}
    </article>
  );
}

/* ------------------------------------------------------------------ screening deal flow */

function FastReviewQueue() {
  const { admin, requestLogin } = useAdmin();
  const [wave, setWave] = useState(0);
  const [cursor, setCursor] = useState(0);
  const [dismissed, setDismissed] = useState([]);
  const [reason, setReason] = useState("wrong_fit");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [keyboardEnabled, setKeyboardEnabled] = useState(false);
  const result = useApi(
    `/api/classifications?bucket=review&scope=history&page=1&page_size=25&sort=Recently%20classified&t=${wave}`,
    [wave],
  );
  const rows = (result.data?.rows || []).filter((row) =>
    !row.hidden && !row.tracked && !row.manual_override && !dismissed.includes(row.domain)
  );
  const activeIndex = rows.length ? Math.min(cursor, rows.length - 1) : 0;
  const row = rows[activeIndex];
  const flash = (value) => {
    setMessage(value);
    setTimeout(() => setMessage(""), 2200);
  };
  const finish = (domain, value) => {
    setDismissed((current) => [...current, domain]);
    setCursor((current) => Math.min(current, Math.max(0, rows.length - 2)));
    setNote("");
    flash(value);
  };
  const decide = async (label) => {
    if (!row || busy) return;
    if (!admin) return requestLogin();
    setBusy(label);
    try {
      await api("/api/labels", {
        method: "POST",
        body: JSON.stringify({
          domain: row.domain,
          label,
          rating: Number(row.fit_score || 0),
          reason: label === "no"
            ? `manual_reject:${reason}${note.trim() ? ` — ${note.trim()}` : ""}`
            : "fast_review_yes",
        }),
      });
      finish(row.domain, `${row.domain} saved to ${label.toUpperCase()}`);
    } catch (error) {
      flash(error.payload?.detail || error.message || "Decision could not be saved");
    } finally {
      setBusy("");
    }
  };
  const track = async () => {
    if (!row || busy) return;
    if (!admin) return requestLogin();
    setBusy("track");
    try {
      await api("/api/tracking", { method: "POST", body: JSON.stringify({ domain: row.domain }) });
      finish(row.domain, `${row.domain} moved to Tracking`);
      window.dispatchEvent(new CustomEvent("tracking-changed"));
    } catch (error) {
      flash(error.payload?.detail || error.message || "Company could not be tracked");
    } finally {
      setBusy("");
    }
  };
  useEffect(() => {
    if (!keyboardEnabled) return undefined;
    const onKeyDown = (event) => {
      const tag = String(event.target?.tagName || "").toLowerCase();
      if (["input", "textarea", "select"].includes(tag) || event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key.toLowerCase() === "y") { event.preventDefault(); decide("yes"); }
      if (event.key.toLowerCase() === "r") { event.preventDefault(); decide("no"); }
      if (event.key.toLowerCase() === "t") { event.preventDefault(); track(); }
      if (event.key === "ArrowLeft") { event.preventDefault(); setCursor((value) => Math.max(0, value - 1)); }
      if (event.key === "ArrowRight") { event.preventDefault(); setCursor((value) => Math.min(rows.length - 1, value + 1)); }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [row, busy, admin, reason, note, rows.length, keyboardEnabled]);

  return (
    <Panel
      title="Fast review"
      subtitle="One company at a time. Decisions save immediately and advance the queue."
      actions={<>
        {keyboardEnabled && (
          <span className="ops-shortcuts secondary-text" aria-label="Keyboard shortcuts">
            <kbd>Y</kbd> YES <kbd>R</kbd> Reject <kbd>T</kbd> Track <kbd>←</kbd><kbd>→</kbd> Browse
          </span>
        )}
        <button type="button" className={`button small${keyboardEnabled ? " outline" : ""}`} aria-pressed={keyboardEnabled}
          onClick={() => setKeyboardEnabled((value) => !value)}>
          Keyboard shortcuts {keyboardEnabled ? "on" : "off"}
        </button>
      </>}
    >
      <Toast>{message}</Toast>
      {result.loading && !result.data ? <Loading /> : result.error && !result.data ? (
        <div className="panel-body"><ErrorBox>{result.error}</ErrorBox></div>
      ) : !row ? (
        <Empty title="Review wave complete">
          <button type="button" className="button" onClick={() => { setDismissed([]); setCursor(0); setWave((value) => value + 1); }}>
            Load next companies
          </button>
        </Empty>
      ) : (
        <div className="ops-review">
          <div className="ops-review-main">
            <div className="ops-deal-top">
              <FitScore value={row.fit_score} title={scorecardTitle(row)} big />
              <Badge tone="muted">{activeIndex + 1} of {rows.length}</Badge>
            </div>
            <div>
              <h3 className="ops-deal-name">{row.company_name || row.domain}</h3>
              <a className="ops-link" href={row.final_url || `https://${row.domain}`} target="_blank" rel="noreferrer">{row.domain}</a>
            </div>
            <div className="tag-row">
              <span className="tag">{words(row.thesis_pillar || "uncategorized")}</span>
              {row.claude_decision && <ReviewBadge row={row} prefix="LLM " />}
            </div>
            <p className="signal-copy" style={{ margin: 0 }}>{row.description || "No useful description was retained."}</p>
            <GreenFlagTags row={row} />
          </div>
          <div className="ops-review-side">
            <Field label="Rejection reason">
              <select className="select" value={reason} onChange={(event) => setReason(event.target.value)}>
                {FAST_REJECT_REASONS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
              </select>
            </Field>
            <Field label="Note" hint="optional">
              <input className="input" value={note} maxLength="240" onChange={(event) => setNote(event.target.value)} placeholder="One useful sentence for calibration" />
            </Field>
            <div className="ops-review-buttons">
              <button type="button" className="button primary" disabled={Boolean(busy)} onClick={() => decide("yes")}><kbd>Y</kbd> YES</button>
              <button type="button" className="button" disabled={Boolean(busy)} onClick={track}><kbd>T</kbd> Track</button>
              <button type="button" className="button danger" disabled={Boolean(busy)} onClick={() => decide("no")}><kbd>R</kbd> Reject</button>
            </div>
            <div className="ops-review-browse">
              <button type="button" className="button small ghost" disabled={activeIndex === 0} onClick={() => setCursor((value) => Math.max(0, value - 1))}>← Previous</button>
              <button type="button" className="button small ghost" disabled={activeIndex >= rows.length - 1} onClick={() => setCursor((value) => Math.min(rows.length - 1, value + 1))}>Skip →</button>
            </div>
          </div>
        </div>
      )}
    </Panel>
  );
}

function HomePage() {
  const overview = useApi("/api/overview", []);
  const d = overview.data;
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title="Screening deal flow"
        description="Track, review and advance the strongest companies the screening pipeline has found."
        actions={d && <Badge tone={statusTone(d.overall)}>System {String(d.overall).toLowerCase()}</Badge>}
      />
      {overview.error && !overview.data ? (
        <ErrorBox>{overview.error}</ErrorBox>
      ) : !d ? (
        <Loading />
      ) : (
        <div className="stat-grid">
          <Stat label="Companies classified" value={fmt(d.counts.classifications)} />
          <Stat label="Investable" value={fmt(d.buckets.investable)} />
          <Stat label="Needs review" value={fmt(d.buckets.review)} />
          <Stat label="Hard denied" value={fmt(d.buckets.denied)} />
        </div>
      )}
      <TrackingDeals />
      <FastReviewQueue />
      <GoodDeals />
      <DeferredContent minHeight={420}>
        <CompaniesTable showRunScope={false} />
      </DeferredContent>
    </div>
  );
}

function GoodDeals() {
  const { admin, requestLogin } = useAdmin();
  const [refresh, setRefresh] = useState(0);
  const [claudeOverride, setClaudeOverride] = useState(null);
  const [claudeBusy, setClaudeBusy] = useState("");
  const [message, setMessage] = useState("");
  useEffect(() => {
    const refreshDeals = () => setRefresh((value) => value + 1);
    window.addEventListener("tracking-changed", refreshDeals);
    return () => window.removeEventListener("tracking-changed", refreshDeals);
  }, []);
  const deals = useApi(
    "/api/classifications?bucket=investable&page=1&page_size=25&sort=Recently%20detected",
    [refresh],
  );
  if (deals.loading && !deals.data) return <Loading />;
  if (deals.error && !deals.data) return <ErrorBox>{deals.error}</ErrorBox>;
  const rows = (deals.data?.rows || []).filter((row) => !row.hidden && !row.tracked).slice(0, 8);
  if (!rows.length) return null;
  const sendClaude = async (row, overrideDailyLimit = false) => {
    if (!admin) return requestLogin();
    setClaudeBusy(row.domain);
    try {
      await requestClaudeReview(row.domain, overrideDailyLimit);
      setClaudeOverride(null);
      setMessage(`${row.domain} queued for LLM review`);
      setRefresh((value) => value + 1);
    } catch (error) {
      if (error.status === 429) setClaudeOverride(row);
      else setMessage(`LLM review could not start for ${row.domain}: ${error.message}`);
    } finally {
      setClaudeBusy("");
    }
  };
  return (
    <section className="ops-section">
      <SectionHead
        title="Good deals"
        description="Strong candidates from the screening model, whether or not the LLM has reviewed them."
      />
      <Notice tone="info">{message}</Notice>
      <div className="card-grid">
        {rows.map((row) => (
          <DealCard
            key={row.domain}
            row={row}
            badges={<>
              <DealStatus row={row} />
              {row.claude_decision ? <ReviewBadge row={row} prefix="LLM " /> : claudePending(row) ? <PendingBadge row={row} /> : null}
              {row.form_d_match && (
                <a className="badge violet" href={row.form_d_filing_url} target="_blank" rel="noreferrer"
                  title={`Form D filed ${row.form_d_filing_date} · ${moneyCompact(row.form_d_offering_amount)} offering`}>
                  Form D · {moneyCompact(row.form_d_offering_amount)}
                </a>
              )}
            </>}
            actions={<>
              {!row.claude_decision && !claudePending(row) && (
                <button type="button" className="button small" disabled={claudeBusy === row.domain} onClick={() => sendClaude(row)}
                  title="Not reviewed yet. Send this company for LLM review.">
                  <Bot size={13} aria-hidden="true" />
                  {claudeBusy === row.domain ? "Queueing…" : "Send to LLM"}
                </button>
              )}
              <span className="nav-spacer" />
              <RejectButton row={row} onSaved={() => setRefresh((value) => value + 1)} />
              <TrackButton row={row} />
            </>}
          />
        ))}
      </div>
      {claudeOverride && (
        <OverrideModal
          domain={claudeOverride.domain}
          onClose={() => setClaudeOverride(null)}
          onOverride={() => sendClaude(claudeOverride, true)}
        />
      )}
    </section>
  );
}

function TrackingDeals() {
  const { admin, requestLogin } = useAdmin();
  const [refresh, setRefresh] = useState(0);
  const [trackingView, setTrackingView] = useState("tracking");
  const [signalBusy, setSignalBusy] = useState("");
  useEffect(() => {
    const refreshTracking = () => setRefresh((value) => value + 1);
    window.addEventListener("tracking-changed", refreshTracking);
    return () => window.removeEventListener("tracking-changed", refreshTracking);
  }, []);
  const result = useApi("/api/tracking?limit=100", [refresh]);
  if (result.loading && !result.data) return <Loading />;
  if (result.error && !result.data) return <ErrorBox>{result.error}</ErrorBox>;
  const allRows = result.data?.rows || [];
  const activeCount = allRows.filter((row) => (row.tracking_status || "tracking") === "tracking").length;
  const reachedOutCount = allRows.filter((row) => row.tracking_status === "reached_out").length;
  const meetingCount = allRows.filter((row) => row.tracking_status === "meeting").length;
  const rows = allRows.filter((row) => (row.tracking_status || "tracking") === trackingView).slice(0, 8);
  const refreshTracking = () => {
    setRefresh((value) => value + 1);
    window.dispatchEvent(new CustomEvent("tracking-changed"));
  };
  const refreshSignals = async (domain = "") => {
    if (!admin) return requestLogin();
    setSignalBusy(domain || "all");
    try {
      await api(
        domain ? `/api/green-flags/${encodeURIComponent(domain)}/refresh` : "/api/tracking/green-flags/refresh",
        { method: "POST" },
      );
      refreshTracking();
    } finally {
      setSignalBusy("");
    }
  };
  const setStage = async (row, status) => {
    if (!admin) return requestLogin();
    await api(`/api/tracking/${encodeURIComponent(row.domain)}`, { method: "PATCH", body: JSON.stringify({ status }) });
    refreshTracking();
  };
  return (
    <section className="ops-section">
      <SectionHead
        title="Tracking"
        description="Companies the team is following, saved across sessions."
        actions={<>
          <Badge tone="muted">{fmt(result.data?.total || 0)} tracked</Badge>
          <button type="button" className="button small" disabled={Boolean(signalBusy)} onClick={() => refreshSignals()}
            title="Recheck retained evidence for every tracked company">
            <RefreshCw className={signalBusy === "all" ? "ops-spin" : ""} size={13} aria-hidden="true" />
            {signalBusy === "all" ? "Checking…" : "Refresh all signals"}
          </button>
        </>}
      />
      <Tabs
        value={trackingView}
        onChange={setTrackingView}
        tabs={[
          ["tracking", "Tracking", activeCount],
          ["reached_out", "Reached out", reachedOutCount],
          ["meeting", "Meeting", meetingCount],
        ]}
      />
      {!rows.length ? (
        <div className="panel">
          <Empty>
            {trackingView === "tracking"
              ? "Select Track on a good deal to add it here."
              : trackingView === "reached_out"
                ? "Companies marked Reached out appear here."
                : "Companies with an active meeting appear here."}
          </Empty>
        </div>
      ) : (
        <div className="card-grid">
          {rows.map((row) => (
            <DealCard
              key={row.domain}
              row={row}
              badges={<>
                <DealStatus row={row} workflow />
                {row.claude_decision && <ReviewBadge row={row} prefix="LLM " />}
              </>}
              actions={<>
                <button type="button" className="button small"
                  title={trackingView === "tracking" ? "Mark as reached out" : "Move back one stage"}
                  onClick={() => setStage(row, trackingView === "meeting" ? "reached_out" : trackingView === "reached_out" ? "tracking" : "reached_out")}>
                  {trackingView === "tracking" ? <MailCheck size={14} aria-hidden="true" /> : <RotateCcw size={14} aria-hidden="true" />}
                  {trackingView === "tracking" ? "Reached out" : "Move back"}
                </button>
                {trackingView === "reached_out" && (
                  <button type="button" className="button small" title="Move to Meeting" onClick={() => setStage(row, "meeting")}>
                    <MailCheck size={14} aria-hidden="true" /> Meeting
                  </button>
                )}
                {trackingView === "meeting" && (
                  <button type="button" className="button small" title="Build a sourced competitive landscape" onClick={() => {
                    sessionStorage.setItem("landscape_prefill", row.domain);
                    location.hash = "landscape";
                  }}>
                    <FileSpreadsheet size={14} aria-hidden="true" /> Build landscape
                  </button>
                )}
                <span className="nav-spacer" />
                <button type="button" className="button small ghost" title="Remove from Tracking" onClick={async () => {
                  if (!admin) return requestLogin();
                  await api(`/api/tracking/${encodeURIComponent(row.domain)}`, { method: "DELETE" });
                  refreshTracking();
                }}>
                  Untrack
                </button>
                <button type="button" className="button small danger" title="Add domain and score to YES, then remove this card" onClick={async () => {
                  if (!admin) return requestLogin();
                  if (!window.confirm(`Kill ${row.domain}? This adds it to YES and removes it from active review views.`)) return;
                  await api(`/api/tracking/${encodeURIComponent(row.domain)}/kill`, { method: "POST" });
                  refreshTracking();
                }}>
                  <XCircle size={14} aria-hidden="true" /> Kill
                </button>
              </>}
            >
              <div className="ops-deal-check">
                <span title={row.green_flags_checked_at || ""}>{signalCheckedLabel(row.green_flags_checked_at)}</span>
                <button type="button" className="link-button" disabled={Boolean(signalBusy)} onClick={() => refreshSignals(row.domain)}
                  title="Recheck this company's retained evidence">
                  <RefreshCw className={signalBusy === row.domain ? "ops-spin" : ""} size={11} aria-hidden="true" />{" "}
                  {signalBusy === row.domain ? "Checking…" : "Refresh"}
                </button>
              </div>
            </DealCard>
          ))}
        </div>
      )}
    </section>
  );
}

function CompaniesTable({ showRunScope = false }) {
  const { admin, requestLogin } = useAdmin();
  const [bucket, setBucket] = useState("investable");
  const [scope, setScope] = useState(showRunScope ? "current" : "history");
  const [page, setPage] = useState(1);
  const [refresh, setRefresh] = useState(0);
  const [label, setLabel] = useState(null);
  const [toast, setToast] = useState("");
  const [sort, setSort] = useState({ key: "updated_at", direction: "desc" });
  const [claudeBusy, setClaudeBusy] = useState("");
  const [claudeOverride, setClaudeOverride] = useState(null);
  const basket = bucket === "yes" || bucket === "no";
  const query = basket
    ? `/api/labels?label=${bucket}&page=${page}&page_size=100`
    : `/api/classifications?bucket=${bucket}&scope=${scope}&page=${page}&page_size=100&sort=${encodeURIComponent(apiSort(sort))}`;
  const result = useApi(query, [bucket, scope, page, refresh, sort.key, sort.direction]);
  const save = (row, label) => setLabel({ domain: row.domain, label });
  const reject = (row) => setLabel({ domain: row.domain, label: "no", rating: Number(row.fit_score || row.rating || 0) });
  const sendClaude = async (row, overrideDailyLimit = false) => {
    if (!admin) return requestLogin();
    setClaudeBusy(row.domain);
    try {
      const response = await requestClaudeReview(row.domain, overrideDailyLimit);
      if (overrideDailyLimit) setClaudeOverride(null);
      if (response.status === "already_reviewed") {
        setToast(`${row.domain} already has an LLM review`);
      } else {
        setToast(`${row.domain} queued for LLM review`);
        const decision = await waitForClaude(row.domain, (status) =>
          setToast(`${row.domain}: ${status === "reviewing" ? "LLM reviewing…" : "queued for LLM review"}`),
        );
        setToast(`${row.domain}: LLM ${decision.decision} · score ${decision.fit_score}`);
      }
      setRefresh((value) => value + 1);
    } catch (error) {
      if (error.status === 429) setClaudeOverride(row);
      else setToast(`LLM review could not start for ${row.domain}: ${error.message}`);
    } finally {
      setClaudeBusy("");
      setTimeout(() => setToast(""), 5000);
    }
  };
  return (
    <>
      <Toast>{toast}</Toast>
      <Panel
        title="Classification results"
        subtitle="Every screened company by bucket. Pages load from the server, never the whole corpus."
        actions={
          <a className="button small" href={basket ? `/api/export/labels/${bucket}` : `/api/export/classifications/${bucket}?scope=${scope}`}>
            <Download size={14} aria-hidden="true" /> Export bucket CSV
          </a>
        }
      >
        <div className="filterbar">
          <Tabs value={bucket} onChange={(value) => { setBucket(value); setPage(1); }} tabs={BUCKET_TABS} />
          {showRunScope && !basket && <>
            <span className="nav-spacer" />
            <Segmented
              value={scope}
              onChange={(value) => { setScope(value); setPage(1); }}
              options={[["current", "Current run"], ["history", "All history"]]}
            />
          </>}
        </div>
        {result.loading && !result.data ? (
          <Loading />
        ) : result.error && !result.data ? (
          <div className="panel-body"><ErrorBox>{result.error}</ErrorBox></div>
        ) : basket ? (
          <>
            <Table rows={result.data.rows.filter((row) => !row.hidden)} columns={basketCols} onReject={admin ? reject : requestLogin} />
            <PageNav page={page} setPage={setPage} total={result.data.total} />
          </>
        ) : (
          <>
            <Table
              rows={result.data.rows.filter((r) => !r.hidden)}
              columns={companyCols}
              onTrack={() => setRefresh((value) => value + 1)}
              onLabel={admin ? save : (_, label) => requestLogin(label)}
              onReject={admin ? reject : requestLogin}
              onClaude={admin ? sendClaude : requestLogin}
              claudeBusy={claudeBusy}
              sort={sort}
              onSort={(key) => {
                setSort((current) => ({
                  key,
                  direction: current.key === key && current.direction === "desc" ? "asc" : "desc",
                }));
                setPage(1);
              }}
            />
            <PageNav page={page} setPage={setPage} total={result.data.total} />
          </>
        )}
      </Panel>
      {label && (
        <LabelModal
          target={label}
          onClose={() => setLabel(null)}
          onSaved={() => {
            setToast(`${label.domain} saved to ${label.label.toUpperCase()}`);
            setLabel(null);
            setRefresh((x) => x + 1);
            setTimeout(() => setToast(""), 2500);
          }}
        />
      )}
      {claudeOverride && (
        <OverrideModal
          domain={claudeOverride.domain}
          onClose={() => setClaudeOverride(null)}
          onOverride={() => sendClaude(claudeOverride, true)}
        />
      )}
    </>
  );
}

/* ------------------------------------------------------------------ CertStream */

const EXTENSIONS = [".ai", ".app", ".dev", ".io", ".co", ".xyz", ".tech", ".com"];

function RunFilters({ running }) {
  const { admin, requestLogin } = useAdmin();
  const result = useApi("/api/pipeline/filters", []);
  const [form, setForm] = useState(null);
  const [message, setMessage] = useState("");
  const edited = useRef(false);
  const updateForm = (next) => {
    edited.current = true;
    setForm(next);
  };
  useEffect(() => {
    // Seed from the server, but never overwrite edits in progress. useApi
    // hands back a new object on every fetch (and retries once a second while
    // the API is briefly unreachable during a deploy), so keying this on
    // result.data used to snap a half-changed extension list back to the saved
    // value mid-edit.
    if (result.data && !edited.current) setForm(result.data);
  }, [result.data]);
  const save = async () => {
    if (!admin) return requestLogin();
    if (running) return;
    const saved = await api("/api/pipeline/filters", { method: "POST", body: JSON.stringify(form) });
    edited.current = false;
    setForm(saved);
    setMessage("Filters saved. The pipeline uses them for incoming domains.");
  };
  const list = (value) => value.split(",").map((x) => x.trim()).filter(Boolean);
  return (
    <Panel
      title="Run filters"
      subtitle="Which certificate domains enter screening."
      footer={form && <>
        <span>{message}</span>
        <button type="button" className="button primary" disabled={running} onClick={save}>
          {running ? "Pause to edit filters" : admin ? "Save filters" : "Admin login to edit"}
        </button>
      </>}
    >
      {!form ? (
        result.error ? <div className="panel-body"><ErrorBox>{result.error}</ErrorBox></div> : <Loading />
      ) : (
        <div className="panel-body ops-form">
          {running && <Notice>Pause CertStream to unlock and change these filters.</Notice>}
          <div className="ops-checks" role="group" aria-label="Domain extensions">
            {EXTENSIONS.map((extension) => (
              <label className="check" key={extension}>
                <input
                  type="checkbox"
                  disabled={running}
                  checked={form.selected_extensions.includes(extension)}
                  onChange={(event) => {
                    updateForm({
                      ...form,
                      selected_extensions: event.target.checked
                        ? [...form.selected_extensions, extension]
                        : form.selected_extensions.filter((value) => value !== extension),
                    });
                  }}
                />
                {extension}
              </label>
            ))}
          </div>
          <div className="form-grid">
            <Field label="Include keywords" hint="comma separated">
              <input className="input" disabled={running} value={form.include_keywords.join(", ")} placeholder="robotics, security, infrastructure"
                onChange={(e) => updateForm({ ...form, include_keywords: list(e.target.value) })} />
            </Field>
            <Field label="Exclude keywords" hint="comma separated">
              <input className="input" disabled={running} value={form.exclude_keywords.join(", ")} placeholder="casino, dating, consumer"
                onChange={(e) => updateForm({ ...form, exclude_keywords: list(e.target.value) })} />
            </Field>
            <Field label="Minimum fit score">
              <input className="input" type="number" disabled={running} min="0" max="100" value={form.minimum_score}
                onChange={(e) => updateForm({ ...form, minimum_score: Number(e.target.value) })} />
            </Field>
            <Field label="LLM review calls per day" hint="rolling 24-hour paid-call cap; the hourly safety cap stays at 100">
              <div className="ops-inline">
                <input type="range" className="ops-range" disabled={running} min="1" max="1000" step="25"
                  value={form.claude_daily_limit ?? 400} aria-label="LLM review calls per day (slider)"
                  onChange={(e) => updateForm({ ...form, claude_daily_limit: Number(e.target.value) })} />
                <input className="input ops-num" type="number" disabled={running} min="1" max="5000"
                  value={form.claude_daily_limit ?? 400}
                  onChange={(e) => updateForm({ ...form, claude_daily_limit: Math.max(1, Math.min(5000, Number(e.target.value) || 1)) })} />
              </div>
            </Field>
          </div>
        </div>
      )}
    </Panel>
  );
}

function CertStreamPage() {
  const { admin, requestLogin } = useAdmin();
  const [tick, setTick] = useState(0);
  const [controlBusy, setControlBusy] = useState(false);
  const [requestedState, setRequestedState] = useState(null);
  const [controlMessage, setControlMessage] = useState("");
  const status = useApi("/api/certstream/status", [tick]);
  useEffect(() => {
    const id = setInterval(() => {
      if (document.visibilityState === "visible") setTick((x) => x + 1);
    }, 30000);
    return () => clearInterval(id);
  }, []);
  const s = status.data || {};
  // Before the first response there is no data, and rendering fmt(undefined)
  // showed a confident "0" in every tile that then jumped to the real number
  // -- indistinguishable from the run actually resetting. Show a placeholder
  // until real numbers exist.
  const metric = (value) => (status.data === null || value === undefined || value === null ? "—" : fmt(value));
  const desiredRunning = requestedState ?? s.desired_running ?? s.running;
  useEffect(() => {
    if (s.desired_running === requestedState) setRequestedState(null);
  }, [s.desired_running, requestedState]);
  const control = async (desired) => {
    setRequestedState(desired);
    setControlMessage(desired ? "Starting CertStream…" : "Pause requested…");
    setControlBusy(true);
    try {
      await api("/api/runtime/pipeline", { method: "POST", body: JSON.stringify({ desired }) });
      setControlMessage(
        desired
          ? "CertStream resumed. New domains are being collected."
          : "CertStream paused. Intake is disconnected; no new domains will be collected.",
      );
      setTick((x) => x + 1);
    } catch (error) {
      setRequestedState(null);
      setControlMessage(`Could not change CertStream state: ${error.message}`);
    } finally {
      setControlBusy(false);
    }
  };
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title="CertStream monitor"
        description="Collects newly issued domains from the public certificate-transparency feed and screens them. Worker state refreshes every 30 seconds, independently of the results table."
      />
      <WorkerStrip
        label="CertStream worker"
        state={desiredRunning ? (s.running ? "ok" : "warn") : ""}
        title={desiredRunning ? (s.running ? "Running" : "Starting") : "Paused"}
        detail={desiredRunning
          ? "Collecting certificate domains and screening the queue."
          : "Intake and new screening are stopped. A batch already under way may finish safely."}
      >
        <button type="button" className="button primary" disabled={controlBusy || desiredRunning} onClick={() => (admin ? control(true) : requestLogin())}>
          <Play size={15} aria-hidden="true" /> Start
        </button>
        <button type="button" className="button" disabled={controlBusy || !desiredRunning}
          onClick={() => (admin ? window.confirm("Pause CertStream screening safely?") && control(false) : requestLogin())}>
          <Pause size={15} aria-hidden="true" /> Pause
        </button>
        <button type="button" className="button icon" aria-label="Refresh worker state" title="Refresh worker state" onClick={() => setTick((x) => x + 1)}>
          <RefreshCw size={16} aria-hidden="true" />
        </button>
      </WorkerStrip>
      <Notice tone="info">{controlMessage}</Notice>
      <div className="stat-grid">
        {/* One total, then the disjoint parts it splits into, so the row adds
            back up to the first tile. Everything is counted per certificate
            (sightings), so a domain renewed during the run counts again. */}
        <Stat label="Seen on the feed" value={metric(s.new_domains_received ?? s.domains_received)} note="Sightings, one per certificate" />
        {(s.feed_parts || []).map((part) => (
          <Stat key={part.key} label={part.label} value={metric(part.value)} />
        ))}
      </div>
      <ErrorBox>{s.classification_store_warning}</ErrorBox>
      <RunFilters running={Boolean(desiredRunning)} />
      <CompaniesTable showRunScope />
    </div>
  );
}

/* ------------------------------------------------------------------ domain intake and crawler */

function CorpusCompanies({ kind }) {
  const { admin, requestLogin } = useAdmin();
  const [bucket, setBucket] = useState("investable");
  const [page, setPage] = useState(1);
  const [refresh, setRefresh] = useState(0);
  const [label, setLabel] = useState(null);
  const [sort, setSort] = useState({ key: "updated_at", direction: "desc" });
  const [claudeBusy, setClaudeBusy] = useState("");
  const [claudeOverride, setClaudeOverride] = useState(null);
  const [toast, setToast] = useState("");
  const reject = (row) => admin
    ? setLabel({ domain: row.domain, label: "no", rating: Number(row.fit_score || row.rating || 0) })
    : requestLogin();
  const basket = bucket === "yes" || bucket === "no";
  const pageSize = 25;
  const result = useApi(
    basket
      ? `/api/labels?label=${bucket}&page=${page}&page_size=${pageSize}`
      : `/api/corpus/${kind}?bucket=${bucket}&page=${page}&page_size=${pageSize}&sort=${encodeURIComponent(apiSort(sort))}`,
    [bucket, page, refresh, sort.key, sort.direction],
  );
  return (
    <>
      <Toast>{toast}</Toast>
      <Panel
        title={kind === "zone" ? "Retained companies" : "Crawled companies"}
        subtitle={kind === "zone"
          ? "Only high-scoring review candidates and approved Investable companies are kept; rejected site content is discarded."
          : "Only companies sourced through domain intake."}
      >
        <div className="filterbar">
          <Tabs
            value={bucket}
            tabs={kind === "zone" ? ZONE_BUCKET_TABS : BUCKET_TABS}
            onChange={(value) => { setBucket(value); setPage(1); }}
          />
        </div>
        {result.loading && !result.data ? (
          <Loading />
        ) : result.error && !result.data ? (
          <div className="panel-body"><ErrorBox>{result.error}</ErrorBox></div>
        ) : basket ? (
          <Table rows={result.data.rows} columns={basketCols} onReject={reject} />
        ) : (
          <>
            <Table
              rows={result.data.rows}
              columns={companyCols}
              onTrack={() => setRefresh((value) => value + 1)}
              onLabel={(row, label) => (admin ? setLabel({ domain: row.domain, label }) : requestLogin())}
              onReject={reject}
              onClaude={async (row) => {
                if (!admin) return requestLogin();
                setClaudeBusy(row.domain);
                try {
                  const response = await requestClaudeReview(row.domain);
                  if (response.status === "already_reviewed") {
                    setToast(`${row.domain} was already reviewed`);
                  } else {
                    setToast(`${row.domain} queued for LLM review`);
                    const decision = await waitForClaude(row.domain, (status) =>
                      setToast(`${row.domain}: ${status === "reviewing" ? "LLM reviewing…" : "queued for LLM review"}`),
                    );
                    setToast(`${row.domain}: LLM ${decision.decision} · score ${decision.fit_score}`);
                  }
                  setRefresh((value) => value + 1);
                } catch (error) {
                  if (error.status === 429) setClaudeOverride(row);
                  else setToast(`LLM review could not start for ${row.domain}: ${error.message}`);
                } finally {
                  setClaudeBusy("");
                  setTimeout(() => setToast(""), 5000);
                }
              }}
              claudeBusy={claudeBusy}
              sort={sort}
              onSort={(key) => {
                setSort((current) => ({
                  key,
                  direction: current.key === key && current.direction === "desc" ? "asc" : "desc",
                }));
                setPage(1);
              }}
            />
            <PageNav page={page} setPage={setPage} total={result.data.total} pageSize={pageSize} />
          </>
        )}
      </Panel>
      {label && (
        <LabelModal
          target={label}
          onClose={() => setLabel(null)}
          onSaved={() => {
            setLabel(null);
            setRefresh((x) => x + 1);
          }}
        />
      )}
      {claudeOverride && (
        <OverrideModal
          domain={claudeOverride.domain}
          onClose={() => setClaudeOverride(null)}
          onOverride={async () => {
            setClaudeBusy(claudeOverride.domain);
            try {
              await requestClaudeReview(claudeOverride.domain, true);
              setToast(`${claudeOverride.domain} queued with daily-limit override`);
              setClaudeOverride(null);
              setRefresh((value) => value + 1);
            } catch (error) {
              setToast(`Override failed: ${error.message}`);
            } finally {
              setClaudeBusy("");
            }
          }}
        />
      )}
    </>
  );
}

function CrawlerDiscoveries() {
  const { admin, requestLogin } = useAdmin();
  const [refresh, setRefresh] = useState(0);
  const [claudeBusy, setClaudeBusy] = useState("");
  const [claudeOverride, setClaudeOverride] = useState(null);
  const [message, setMessage] = useState("");
  const result = useApi("/api/corpus/zone/candidates?limit=25", [refresh]);
  if (result.loading && !result.data) return <Loading />;
  if (result.error && !result.data) return <ErrorBox>{result.error}</ErrorBox>;
  const rows = (result.data?.rows || []).filter((row) => !row.hidden && !row.tracked).slice(0, 8);
  const sendClaude = async (row, overrideDailyLimit = false) => {
    if (!admin) return requestLogin();
    setClaudeBusy(row.domain);
    try {
      await requestClaudeReview(row.domain, overrideDailyLimit);
      setClaudeOverride(null);
      setMessage(`${row.domain} queued for LLM review`);
      setRefresh((value) => value + 1);
    } catch (error) {
      if (error.status === 429) setClaudeOverride(row);
      else setMessage(`LLM review could not start for ${row.domain}: ${error.message}`);
    } finally {
      setClaudeBusy("");
    }
  };
  return (
    <section className="ops-section">
      <SectionHead
        title="Qualified new candidates"
        description="High-scoring companies kept for team or LLM review. Only approved companies become Investable."
        actions={<Badge tone="muted">{fmt(result.data?.total || 0)} qualified</Badge>}
      />
      <Notice tone="info">{message}</Notice>
      {!rows.length ? (
        <div className="panel">
          <Empty title="No qualified candidate is waiting">
            The crawler is screening the ranked frontier; the next qualified company appears here automatically.
          </Empty>
        </div>
      ) : (
        <div className="card-grid">
          {rows.map((row) => (
            <DealCard
              key={row.domain}
              row={row}
              badges={<>
                <DealStatus row={row} />
                {row.claude_decision ? <ReviewBadge row={row} prefix="LLM " /> : claudePending(row) ? <PendingBadge row={row} /> : null}
              </>}
              actions={<>
                {!row.claude_decision && !claudePending(row) && (
                  <button type="button" className="button small" disabled={claudeBusy === row.domain} onClick={() => sendClaude(row)}>
                    <Bot size={13} aria-hidden="true" />
                    {claudeBusy === row.domain ? "Queueing…" : "Send to LLM"}
                  </button>
                )}
                <span className="nav-spacer" />
                <RejectButton row={row} onSaved={() => setRefresh((value) => value + 1)} />
                <TrackButton row={row} onChanged={() => setRefresh((value) => value + 1)} />
              </>}
            />
          ))}
        </div>
      )}
      {claudeOverride && (
        <OverrideModal
          domain={claudeOverride.domain}
          onClose={() => setClaudeOverride(null)}
          onOverride={() => sendClaude(claudeOverride, true)}
        />
      )}
    </section>
  );
}

function SearchCorpusPage({ kind }) {
  const { admin, requestLogin } = useAdmin();
  const isAi = kind === "ai";
  const [metricsTick, setMetricsTick] = useState(0);
  const [controlBusy, setControlBusy] = useState(false);
  const metrics = useApi(`/api/corpus/${kind}/stats`, [kind, metricsTick]);
  const runtime = useApi("/api/runtime", [metricsTick]);
  const [upload, setUpload] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [quickDomain, setQuickDomain] = useState("");
  const [quickResult, setQuickResult] = useState(null);
  const [quickBusy, setQuickBusy] = useState(false);
  const crawlerUpdatedAt = Date.parse(metrics.data?.updated_at || "");
  const crawlerStale = Boolean(
    isAi &&
    Number(metrics.data?.pending || 0) > 0 &&
    Number.isFinite(crawlerUpdatedAt) &&
    Date.now() - crawlerUpdatedAt > 120000,
  );
  useEffect(() => {
    if (!metrics.data?.pending) return undefined;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") setMetricsTick((value) => value + 1);
    }, 15000);
    return () => clearInterval(timer);
  }, [metrics.data?.pending]);
  const serviceKey = isAi ? "ai_crawler" : "zone_crawler";
  const service = runtime.data?.services?.[serviceKey] || {};
  const desiredRunning = Boolean(service.desired);
  const controlCrawler = async (desired) => {
    if (!admin) return requestLogin();
    setControlBusy(true);
    try {
      await api(`/api/runtime/${serviceKey}`, { method: "POST", body: JSON.stringify({ desired }) });
      setMetricsTick((value) => value + 1);
    } finally {
      setControlBusy(false);
    }
  };
  const submitQuick = async (event) => {
    event.preventDefault();
    if (!admin) return requestLogin();
    const validated = validateDomainInput(quickDomain);
    if (validated.error) {
      setQuickResult({ error: validated.error });
      return;
    }
    setQuickBusy(true);
    setQuickResult(null);
    try {
      const response = await api("/api/ai/domain", { method: "POST", body: JSON.stringify({ domain: validated.domain }) });
      setQuickResult(response);
      setQuickDomain("");
      setMetricsTick((value) => value + 1);
    } catch (error) {
      setQuickResult({ error: error.payload?.detail || error.message });
    } finally {
      setQuickBusy(false);
    }
  };
  const uploadFile = async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    setUploading(true);
    setUpload(null);
    const body = new FormData();
    body.append("file", f);
    try {
      const r = await api("/api/ai/upload", { method: "POST", body });
      setUpload(r);
      setMetricsTick((value) => value + 1);
    } catch (error) {
      setUpload({ error: error.message });
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  };
  const m = metrics.data;
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title={isAi ? "Domain intake" : "Domain crawler"}
        description={isAi
          ? "Paste one website or upload a domain list. Every domain goes through the same scraping, scoring, bucketing and LLM review as the rest of the pipeline."
          : "Ranks newly registered .com and .app domains from daily zone files, discards low-value sites and surfaces only investable companies."}
      />
      <WorkerStrip
        label={isAi ? "Intake crawler" : "Zone crawler"}
        state={desiredRunning ? "ok" : ""}
        title={desiredRunning ? "Crawler enabled" : "Crawler paused"}
        detail={humanize(m?.crawler_phase || m?.crawler_status || service.actual_status || (desiredRunning ? "starting" : "paused"))}
      >
        <button type="button" className="button primary" disabled={controlBusy || desiredRunning || runtime.loading} onClick={() => controlCrawler(true)}>
          <Play size={15} aria-hidden="true" /> Start
        </button>
        <button type="button" className="button" disabled={controlBusy || !desiredRunning || runtime.loading} onClick={() => controlCrawler(false)}>
          <Pause size={15} aria-hidden="true" /> Pause
        </button>
        <button type="button" className="button icon" aria-label="Refresh crawler state" title="Refresh crawler state" onClick={() => setMetricsTick((value) => value + 1)}>
          <RefreshCw size={16} aria-hidden="true" />
        </button>
      </WorkerStrip>
      {!isAi && <CrawlerDiscoveries />}
      {metrics.loading && !m ? (
        <Loading />
      ) : metrics.error && !m ? (
        <ErrorBox>Metrics unavailable: {metrics.error}</ErrorBox>
      ) : (
        <div className="stat-grid">
          {isAi ? (
            <>
              <Stat label="Domains available" value={fmt(m.available)} />
              <Stat label="Waiting to scrape" value={fmt(m.pending)} />
              <Stat label="Scraped" value={fmt(m.crawled)} tone="ok" />
              <Stat label="Failed" value={fmt(m.failed)} />
            </>
          ) : (
            <>
              <Stat label="New domains today" value={fmt(m.new_today)} />
              <Stat label="Skipped as low priority" value={fmt(m.quarantined)} />
              <Stat label="Domains checked" value={fmt(m.attempted)} />
              <Stat label="Passed quick screen" value={fmt(m.promising)} />
              <Stat label="Scraped" value={fmt(m.scraped)} tone="ok" />
              <Stat label="Failed to reach" value={fmt(m.failed)} />
            </>
          )}
        </div>
      )}
      {!isAi && Boolean(m?.daily_intake) && (
        <div className="stat-grid">
          {["yesterday", "today"].map((label) => {
            const view = m.daily_intake?.[label];
            const byTld = view?.by_tld || {};
            const tlds = Object.keys(byTld).sort();
            const detail = view?.imported
              ? tlds.map((tld) => `.${tld} ${fmt(byTld[tld].new_domains)}`).join(" · ")
              : "No snapshot imported";
            return (
              <Stat
                key={label}
                label={label === "today" ? "Pulled in today" : "Pulled in yesterday"}
                value={view?.imported ? fmt(view.new_domains) : "—"}
                note={`${detail}${view?.day ? ` · ${view.day}` : ""}`}
              />
            );
          })}
        </div>
      )}
      {!isAi && Boolean(m?.zone_deltas?.length) && (
        <>
          {(m.zones || []).map((zone) => {
            // A .com import runs for the better part of an hour against
            // .app's minute, and a repeat snapshot produces a real zero. Both
            // read as "no domains today" unless the page says otherwise.
            if (zone.state === "importing") {
              return (
                <Notice tone="info" key={zone.tld}>
                  <strong>.{zone.tld}</strong> is still importing
                  {zone.discovered_domains ? ` — ${num(zone.discovered_domains)} domains to diff, which takes about an hour for .com` : ""}.
                  Today’s additions appear when it finishes.
                </Notice>
              );
            }
            if (zone.state === "interrupted") {
              return (
                <Notice key={zone.tld}>
                  <strong>.{zone.tld}</strong>’s last import was cut short, most likely by a restart. Today’s additions are not in yet; it will be retried automatically.
                </Notice>
              );
            }
            if (zone.state === "repeat") {
              return (
                <Notice tone="info" key={zone.tld}>
                  <strong>.{zone.tld}</strong>: CZDS served the same zone file as last time, so there is genuinely nothing new to queue. It will be retried automatically.
                </Notice>
              );
            }
            if (zone.state === "error") {
              return <ErrorBox key={zone.tld}>.{zone.tld} import failed: {zone.import_error}</ErrorBox>;
            }
            return null;
          })}
          {m.snapshot_error && (
            <ErrorBox>
              Daily snapshot failed: {m.snapshot_error}
              {m.last_snapshot_attempt_at ? ` · attempted ${new Date(m.last_snapshot_attempt_at).toLocaleString()}` : ""}
            </ErrorBox>
          )}
          <Panel title="Zone snapshots" subtitle="New domains found by diffing each day’s zone file against the last.">
            <div className="panel-body">
              <KV rows={m.zone_deltas.map((zone) => [
                `.${zone.tld}`,
                <>
                  {zone.is_baseline
                    ? `Baseline of ${fmt(zone.snapshot_domains)} domains. Nothing to diff against yet; the first daily comparison runs tomorrow.`
                    : zone.is_today
                      ? `+${fmt(zone.new_domains)} new today (vs ${fmt(zone.unchanged_domains)} already known)`
                      : `Last snapshot +${fmt(zone.new_domains)}`}
                  {zone.snapshot_at && <span className="secondary-text"> · {new Date(zone.snapshot_at).toLocaleString()}</span>}
                </>,
              ])} />
            </div>
          </Panel>
        </>
      )}
      {isAi && m && (
        <Notice tone={crawlerStale ? "" : "info"}>
          <strong>Intake crawler: {crawlerStale ? "needs restart" : words(m.crawler_status || "unknown")}</strong>
          {" · "}{fmt(m.processed)} processed in total
          {m.updated_at ? ` · last worker update ${new Date(m.updated_at).toLocaleString()}` : ""}
          {crawlerStale && " · No heartbeat received for two minutes."}
          {m.last_error && <div>Last error: {m.last_error}</div>}
        </Notice>
      )}
      {isAi && (
        <div className="grid-halves">
          <Panel title="Check a domain" subtitle="Paste a domain or full website URL to run it through the platform now.">
            <div className="panel-body">
              <form className="ops-inline" onSubmit={submitQuick}>
                <input
                  className="input search-input"
                  type="text"
                  inputMode="url"
                  value={quickDomain}
                  onChange={(event) => {
                    setQuickDomain(event.target.value);
                    if (quickResult?.error) setQuickResult(null);
                  }}
                  placeholder="company.com"
                  aria-label="Domain or website URL"
                  required
                />
                <button className="button primary" type="submit" disabled={quickBusy || !quickDomain.trim()}>
                  {quickBusy ? <RefreshCw className="ops-spin" size={15} aria-hidden="true" /> : <Globe2 size={15} aria-hidden="true" />}
                  {quickBusy ? "Processing…" : "Run through platform"}
                </button>
                {!admin && <button type="button" className="link-button" onClick={requestLogin}>Admin login to submit</button>}
              </form>
              {quickResult?.error && <div className="ops-gap"><ErrorBox>{quickResult.error}</ErrorBox></div>}
              {quickResult && !quickResult.error && (
                <div className="ops-result">
                  <div className="tag-row">
                    <FitScore value={quickResult.score} />
                    <Badge tone={bucketTone(quickResult.bucket)}>{quickResult.bucket}</Badge>
                  </div>
                  <div className="primary-text">{quickResult.company_name || quickResult.domain}</div>
                  <div className="secondary-text">{quickResult.reason}</div>
                  <div className="secondary-text">{quickResult.description}</div>
                </div>
              )}
            </div>
          </Panel>
          <Panel title="Upload domains" subtitle="A CSV or text file of domains. New ones are queued; known ones are skipped.">
            <div className="panel-body">
              <div className="ops-inline">
                <Field label="Domain list" hint="CSV or TXT">
                  <input className="input" type="file" accept=".csv,.txt" disabled={!admin} onChange={uploadFile} />
                </Field>
                {!admin && <button type="button" className="link-button" onClick={requestLogin}>Admin login to upload</button>}
              </div>
              {uploading && <p className="secondary-text"><Upload size={13} aria-hidden="true" /> Reading the file and adding new domains…</p>}
              {upload?.error && <div className="ops-gap"><ErrorBox>{upload.error}</ErrorBox></div>}
              {upload && !upload.error && (
                <div className="ops-result">
                  <div className="primary-text">{fmt(upload.added)} new domains queued</div>
                  <div className="secondary-text">{fmt(upload.received)} unique received · {fmt(upload.duplicates)} already known</div>
                  <div className="secondary-text">They move from Waiting to scrape → Crawled → Searchable automatically.</div>
                </div>
              )}
            </div>
          </Panel>
        </div>
      )}
      <CorpusCompanies kind={kind} />
    </div>
  );
}

/* ------------------------------------------------------------------ SEC Form D */

function FormDPage() {
  const { admin, requestLogin } = useAdmin();
  const [bucket, setBucket] = useState("investable");
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const result = useApi(`/api/form-d?bucket=${bucket}&limit=100`, [bucket, tick]);
  const data = result.data;
  const control = async (desired) => {
    if (!admin) return requestLogin();
    setBusy(true);
    try {
      await api("/api/form-d/control", { method: "POST", body: JSON.stringify({ desired }) });
      setTick((value) => value + 1);
    } finally { setBusy(false); }
  };
  const refresh = async () => {
    if (!admin) return requestLogin();
    setBusy(true);
    try {
      await api("/api/form-d/refresh", { method: "POST" });
      setTick((value) => value + 1);
    } finally { setBusy(false); }
  };
  const money = (value) => (value ? `$${Number(value).toLocaleString()}` : "Not disclosed");
  const signal = (row) => {
    if (row.reason === "raise_above_target_stage") return "Raise is above the target stage";
    if (row.reason === "pooled_or_investment_fund") return "Fund or investment vehicle";
    if (row.reason === "real_estate_or_investment_vehicle") return "Real estate or investment vehicle";
    if (row.reason === "missing_issuer_identity") return "Incomplete issuer information";
    if (String(row.reason).includes("venture_relevant_industry")) return "Operating company in a target sector";
    return "Needs a quick review";
  };
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title="SEC Form D"
        description="Early fundraising signals from SEC Form D filings, filtered to the target stage."
      />
      <WorkerStrip
        label="EDGAR monitor"
        state={data?.desired ? "ok" : ""}
        title={data?.desired ? "EDGAR monitoring enabled" : "EDGAR monitoring paused"}
        detail="Checks the SEC every 10 minutes, within its fair-access limits."
      >
        <button type="button" className="button primary" disabled={busy || data?.desired} onClick={() => control(true)}>
          <Play size={15} aria-hidden="true" /> Start
        </button>
        <button type="button" className="button" disabled={busy || !data?.desired} onClick={() => control(false)}>
          <Pause size={15} aria-hidden="true" /> Pause
        </button>
        <button type="button" className="button icon" disabled={busy} aria-label="Pull the latest SEC filings now" title="Pull the latest SEC filings now" onClick={refresh}>
          <RefreshCw size={16} aria-hidden="true" />
        </button>
      </WorkerStrip>
      {result.loading && !data ? <Loading /> : result.error && !data ? <ErrorBox>{result.error}</ErrorBox> : data && <>
        <div className="stat-grid">
          <Stat label="New leads" value={fmt(data.counts?.investable || 0)} />
          <Stat label="Quick review" value={fmt(data.counts?.review || 0)} />
          <Stat label="Domains found" value={fmt(data.counts?.domains || 0)} />
          <Stat label="Filtered automatically" value={fmt(data.counts?.denied || 0)} />
        </div>
        <Panel title="Filings" subtitle="Issuers from recent Form D filings, with the website we matched where one could be verified.">
          <div className="filterbar">
            <Tabs value={bucket} onChange={setBucket} tabs={[
              ["investable", "New leads", data.counts?.investable],
              ["review", "Quick review", data.counts?.review],
              ["denied", "Filtered out", data.counts?.denied],
            ]} />
          </div>
          <Table rows={data.rows || []} columns={[
            { key: "company_name", label: "Issuer", minWidth: 160, render: (row) => <span className="primary-text">{row.company_name}</span> },
            {
              key: "domain", label: "Website",
              render: (row) => row.domain
                ? <a className="ops-link" href={`https://${row.domain}`} target="_blank" rel="noreferrer">{row.domain}</a>
                : <span className="secondary-text">{row.domain_status === "unresolved" ? "Not verified" : "Resolving…"}</span>,
            },
            { key: "filing_date", label: "Filed", render: (row) => <span className="ops-nowrap">{row.filing_date}</span> },
            { key: "industry", label: "Industry" },
            { key: "offering_amount", label: "Target raise", num: true, render: (row) => money(row.offering_amount) },
            { key: "amount_sold", label: "Raised", num: true, render: (row) => money(row.amount_sold) },
            { key: "investors", label: "Investors", num: true },
            { key: "reason", label: "Signal", render: signal },
            {
              key: "filing_url", label: "Filing",
              render: (row) => <a className="ops-link ops-nowrap" href={row.filing_url} target="_blank" rel="noreferrer">Open filing</a>,
            },
            ADDED_COLUMN,
          ]} />
        </Panel>
      </>}
    </div>
  );
}

/* ------------------------------------------------------------------ system health */

function HealthPage() {
  const { admin, requestLogin } = useAdmin();
  const [full, setFull] = useState(false);
  const [tick, setTick] = useState(0);
  const health = useApi(`/api/health?full=${full}&refresh=${tick}`, [full, tick]);
  const d = health.data;
  const head = (
    <PageHead
      eyebrow={EYEBROW}
      title="System health"
      description="Worker controls and database health checks, without rerunning unrelated views."
      actions={<>
        {d && <Badge tone={statusTone(d.overall)}>{d.overall}</Badge>}
        <button type="button" className="button" disabled={health.loading} onClick={() => {
          setFull(true);
          setTick((value) => value + 1);
        }}>
          {health.loading ? "Running full checks…" : "Run full checks"}
        </button>
      </>}
    />
  );
  if (health.loading && !d) return <div className="ops-page">{head}<Loading /></div>;
  if (health.error && !d) return <div className="ops-page">{head}<ErrorBox>{health.error}</ErrorBox></div>;
  const services = d.runtime?.services || {};
  const control = async (service, desired) => {
    if (!admin) return requestLogin();
    await api(`/api/runtime/${service}`, { method: "POST", body: JSON.stringify({ desired }) });
    setTick((x) => x + 1);
  };
  return (
    <div className="ops-page">
      {head}
      <div className="stat-grid">
        <Stat label="Companies" value={fmt(d.counts.classifications)} />
        <Stat label="Human decisions" value={fmt(d.counts.manual_decisions)} />
        <Stat label="Pipeline pending" value={fmt(d.counts.pipeline_pending)} />
        <Stat label=".ai searchable" value={fmt(d.counts.ai_indexed)} />
        <Stat label=".com/.app searchable" value={fmt(d.counts.zone_indexed)} />
      </div>
      <Panel
        title="Workers"
        subtitle="What each service has been asked to do, and what it is actually doing."
        actions={<>
          <button type="button" className="button small" onClick={() => control("all", true)}>
            <Play size={14} aria-hidden="true" /> Resume all
          </button>
          <button type="button" className="button small" onClick={() => window.confirm("Pause every worker safely?") && control("all", false)}>
            <Pause size={14} aria-hidden="true" /> Pause all
          </button>
        </>}
      >
        <div className="table-wrap">
          <table>
            <thead><tr><th>Service</th><th>Requested</th><th>Actual state</th><th>Actions</th></tr></thead>
            <tbody>
              {Object.entries(services).map(([key, row]) => (
                <tr key={key}>
                  <td className="primary-text">{humanize(key)}</td>
                  <td><Badge tone={row.desired ? "ok" : "muted"}>{row.desired ? "Enabled" : "Paused"}</Badge></td>
                  <td>{words(row.actual_status || "unknown")}</td>
                  <td>
                    <div className="ops-row-actions">
                      <button type="button" className="button small" disabled={row.desired} onClick={() => control(key, true)}>Start</button>
                      <button type="button" className="button small" disabled={!row.desired} onClick={() => control(key, false)}>Pause</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
      <Panel title="Health checks">
        <Table
          rows={d.checks || []}
          columns={[
            { key: "Check", label: "Check", render: (row) => <span className="primary-text">{row.Check}</span> },
            { key: "Status", label: "Status", render: (row) => <Badge tone={statusTone(row.Status)}>{row.Status}</Badge> },
            { key: "Detail", label: "Detail", minWidth: 280 },
          ]}
        />
      </Panel>
      {admin && <AdminActivity />}
    </div>
  );
}

function AdminActivity() {
  const activity = useApi("/api/admin/audit?limit=100", []);
  return (
    <Panel title="Admin activity" subtitle="Append-only history of operational and review actions.">
      {activity.loading && !activity.data ? (
        <Loading />
      ) : activity.error && !activity.data ? (
        <div className="panel-body"><ErrorBox>{activity.error}</ErrorBox></div>
      ) : (
        <Table
          rows={activity.data.rows}
          columns={[
            { key: "created_at", label: "Time", render: (row) => <span className="ops-nowrap" title={row.created_at}>{localTime(row.created_at)}</span> },
            { key: "action", label: "Action", render: (row) => <span className="primary-text">{row.action}</span> },
            { key: "target", label: "Target" },
            { key: "detail", label: "Detail", minWidth: 240 },
          ]}
        />
      )}
    </Panel>
  );
}

/* ------------------------------------------------------------------ LLM review queue */

function ClaudeQueuePage() {
  const { admin, requestLogin } = useAdmin();
  const [tick, setTick] = useState(0);
  const [overrideDomain, setOverrideDomain] = useState("");
  const [message, setMessage] = useState("");
  const queue = useApi("/api/claude/queue", [tick]);
  useEffect(() => {
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") setTick((v) => v + 1);
    }, 5000);
    return () => clearInterval(timer);
  }, []);
  const retry = async (domain) => {
    if (!admin) return requestLogin();
    try {
      await requestClaudeReview(domain);
      setMessage(`${domain} queued for retry`);
      setTick((v) => v + 1);
    } catch (error) {
      if (error.status === 429) setOverrideDomain(domain);
      else setMessage(`Retry failed: ${error.message}`);
    }
  };
  const d = queue.data || { rows: [], counts: {} };
  const budgetError = (row) => String(row.error || "").toLowerCase().includes("budget");
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title="LLM review queue"
        description="Paid LLM diligence jobs. They are durable and keep running through navigation and deploys."
        actions={<>
          <button type="button" className="button" onClick={async () => {
            if ("Notification" in window) await Notification.requestPermission();
          }}>
            Enable completion notifications
          </button>
          <button type="button" className="button" onClick={() => setTick((v) => v + 1)}>
            <RefreshCw size={15} aria-hidden="true" /> Refresh
          </button>
        </>}
      />
      <div className="stat-grid">
        <Stat label="Queued" value={fmt(d.counts.queued)} />
        <Stat label="Reviewing" value={fmt(d.counts.reviewing)} />
        <Stat label="Completed" value={fmt(d.counts.completed)} tone="ok" />
        <Stat label="Failed" value={fmt(d.counts.failed)} />
      </div>
      <Notice tone="info">{message}</Notice>
      <Panel title="Review jobs" subtitle="Refreshes every five seconds while this tab is visible.">
        {queue.loading && !queue.data ? (
          <Loading />
        ) : queue.error && !queue.data ? (
          <div className="panel-body"><ErrorBox>{queue.error}</ErrorBox></div>
        ) : (
          <Table
            rows={d.rows}
            columns={[
              {
                key: "domain", label: "Domain",
                render: (row) => <a className="ops-link" href={`https://${row.domain}`} target="_blank" rel="noreferrer">{row.domain}</a>,
              },
              { key: "status", label: "Status", render: (row) => <Badge tone={statusTone(row.status)}>{humanize(row.status)}</Badge> },
              { key: "decision", label: "Decision", render: (row) => row.decision ? <Badge tone={decisionTone(row.decision)}>{row.decision}</Badge> : "—" },
              { key: "fit_score", label: "LLM score", num: true, render: (row) => <FitScore value={row.fit_score} /> },
              {
                key: "rubric", label: "Rubric",
                render: (row) => row.thesis_fit !== undefined ? (
                  <span className="ops-tip-anchor mono" tabIndex={0}>
                    T{row.thesis_fit} · E{row.enterprise_value} · P{row.product_depth} · M{row.technical_moat} · S{row.stage_fit}
                    <span className="ops-tip" role="tooltip">
                      {claudeScorecard({
                        ...row,
                        claude_reasoning: row.reasoning,
                        claude_concerns: row.concerns,
                        claude_unknowns: row.unknowns,
                        claude_dimensions: row,
                      })}
                    </span>
                  </span>
                ) : <span className="secondary-text">No rubric (older review)</span>,
              },
              {
                key: "requested_at", label: "Requested",
                render: (row) => <span className="ops-nowrap" title={row.requested_at || "unknown"}>{daysAgoLabel(row.requested_at)}</span>,
              },
              { key: "error", label: "Error", minWidth: 200 },
              {
                key: "retry", label: "Action",
                render: (row) => row.status === "failed" ? (
                  <button type="button" className="button small" onClick={() => {
                    if (budgetError(row)) setOverrideDomain(row.domain);
                    else retry(row.domain);
                  }}>
                    {budgetError(row) ? "Override and retry" : "Retry"}
                  </button>
                ) : "",
              },
            ]}
          />
        )}
      </Panel>
      {overrideDomain && (
        <OverrideModal
          domain={overrideDomain}
          onClose={() => setOverrideDomain("")}
          onOverride={async () => {
            await requestClaudeReview(overrideDomain, true);
            setMessage(`${overrideDomain} queued with daily-limit override`);
            setOverrideDomain("");
            setTick((value) => value + 1);
          }}
        />
      )}
    </div>
  );
}

function ClaudeNotifier() {
  const { admin } = useAdmin();
  const seen = useRef({});
  useEffect(() => {
    if (!admin) return undefined;
    const check = async () => {
      try {
        const data = await api("/api/claude/queue?limit=50");
        for (const row of data.rows) {
          const before = seen.current[row.domain];
          if (
            before &&
            before !== row.status &&
            ["completed", "failed"].includes(row.status) &&
            "Notification" in window &&
            Notification.permission === "granted"
          )
            new Notification(`LLM review ${row.status}`, {
              body: `${row.domain}${row.decision ? ` · ${row.decision}` : ""}`,
            });
          seen.current[row.domain] = row.status;
        }
      } catch {}
    };
    check();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") check();
    }, 10000);
    return () => clearInterval(timer);
  }, [admin]);
  return null;
}

function GlobalWorkerControls() {
  const { admin } = useAdmin();
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const runtime = useApi("/api/runtime", [tick]);
  useEffect(() => {
    if (!admin) return undefined;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") setTick((value) => value + 1);
    }, 30000);
    return () => clearInterval(timer);
  }, [admin]);
  if (!admin) return null;
  const services = runtime.data?.services || {};
  const values = Object.values(services);
  const allRunning = values.length > 0 && values.every((row) => row.desired);
  const allPaused = values.length > 0 && values.every((row) => !row.desired);
  const activeCount = values.filter((row) =>
    row.desired && /running|screening|crawling|importing|starting|listening|idle|waiting/.test(
      String(row.actual_status || "").toLowerCase(),
    )
  ).length;
  const control = async (desired) => {
    if (!desired && !window.confirm("Pause every worker safely?")) return;
    setBusy(true);
    try {
      await api("/api/runtime/all", { method: "POST", body: JSON.stringify({ desired }) });
      setTick((value) => value + 1);
    } finally {
      setBusy(false);
    }
  };
  return (
    <WorkerStrip
      label="Global worker controls"
      state={allPaused ? "" : allRunning ? "ok" : "warn"}
      title={allRunning ? "All workers enabled" : allPaused ? "All workers paused" : "Mixed worker state"}
      detail={allRunning ? `${activeCount} of ${values.length} active` : ""}
    >
      <button type="button" className="button small" disabled={busy || allRunning || runtime.loading} onClick={() => control(true)}>
        <Play size={14} aria-hidden="true" /> Resume all
      </button>
      <button type="button" className="button small" disabled={busy || allPaused || runtime.loading} onClick={() => control(false)}>
        <Pause size={14} aria-hidden="true" /> Pause all
      </button>
      <button type="button" className="button small icon" disabled={busy} aria-label="Refresh worker state" title="Refresh worker state" onClick={() => setTick((value) => value + 1)}>
        <RefreshCw size={14} aria-hidden="true" />
      </button>
    </WorkerStrip>
  );
}

/* ------------------------------------------------------------------ competitive landscape */

function CompetitiveLandscapePage() {
  const { admin, requestLogin } = useAdmin();
  const [website, setWebsite] = useState(() => {
    const value = sessionStorage.getItem("landscape_prefill") || "";
    sessionStorage.removeItem("landscape_prefill");
    return value;
  });
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const jobs = useApi(`/api/competitive-landscapes?t=${tick}`, [tick]);
  const active = (jobs.data?.jobs || []).some((job) => ["queued", "researching", "exporting"].includes(job.status));
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") setTick((value) => value + 1);
    }, 5000);
    return () => clearInterval(timer);
  }, [active]);
  const submit = async (event) => {
    event.preventDefault();
    if (!admin) return requestLogin();
    setBusy(true); setError(""); setMessage("");
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    const attachments = form.getAll("materials").filter((file) => file?.name && file.size > 0);
    form.delete("materials");
    attachments.forEach((file) => form.append("materials", file));
    try {
      const result = await api("/api/competitive-landscapes", { method: "POST", body: form });
      setMessage(`Research job ${result.job_id.slice(0, 8)} is queued. You can leave this page; it keeps running.`);
      formElement.reset();
      setWebsite("");
      setTick((value) => value + 1);
    } catch (err) {
      setError(err.payload?.detail || err.message || "Upload failed");
    } finally { setBusy(false); }
  };
  const rows = jobs.data?.jobs || [];
  const completed = rows.filter((job) => job.status === "completed").length;
  const failed = rows.filter((j) => j.status === "failed").length;
  const retry = async (jobId) => {
    if (!admin) return requestLogin();
    setError("");
    try {
      await api(`/api/competitive-landscapes/${jobId}/retry`, { method: "POST" });
      setTick((value) => value + 1);
    } catch (err) {
      setError(err.payload?.detail || err.message || "Retry failed");
    }
  };
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title="Competitive landscape"
        description="Turn a company website and supporting materials into a sourced workbook of direct competitors."
      />
      <div className="stat-grid">
        <Stat label="Total analyses" value={fmt(rows.length)} />
        <Stat label="In progress" value={fmt(rows.length - completed - failed)} />
        <Stat label="Completed" value={fmt(completed)} tone="ok" />
        <Stat label="Competitors mapped" value={fmt(rows.reduce((sum, job) => sum + Number(job.competitor_count || 0), 0))} />
      </div>
      <Panel title="Build a landscape" subtitle="An LLM researches the market and fills every field it can source; unknown data is left blank, never invented.">
        <form onSubmit={submit}>
          <div className="panel-body form-grid">
            <Field label="Company website">
              <input className="input" name="website" type="text" inputMode="url" placeholder="https://company.com" value={website} onChange={(event) => setWebsite(event.target.value)} required />
            </Field>
            <Field label="Competitors to map" hint="5–75">
              <input className="input" name="requested_count" type="number" min="5" max="75" defaultValue="25" required />
            </Field>
            <Field label="Supporting materials" hint="optional · PDF, DOCX, XLSX, CSV, TXT" full>
              <input className="input" name="materials" type="file" accept=".pdf,.docx,.xlsx,.csv,.txt,.md" multiple />
            </Field>
            <Field label="Research notes" hint="optional" full>
              <textarea className="textarea" name="notes" rows="3" placeholder="Product positioning, geographies, competitor types, or specific questions…" />
            </Field>
            {(message || error) && (
              <div className="field full">
                <Notice tone="ok">{message}</Notice>
                <Notice tone="error">{error}</Notice>
              </div>
            )}
          </div>
          <div className="panel-foot">
            <span>{!admin && "Admin login is required to start paid research."}</span>
            <button className="button primary" type="submit" disabled={busy}>
              {busy
                ? <><RefreshCw className="ops-spin" size={15} aria-hidden="true" /> Uploading…</>
                : <><FileSpreadsheet size={15} aria-hidden="true" /> Build landscape</>}
            </button>
          </div>
        </form>
      </Panel>
      <Panel
        title="Analysis history"
        subtitle="Research continues in the background, even after you close the browser."
        actions={
          <button type="button" className="button small" onClick={() => setTick((value) => value + 1)}>
            <RefreshCw size={14} aria-hidden="true" /> Refresh
          </button>
        }
      >
        {jobs.loading && !jobs.data ? <Loading /> : rows.length === 0 ? <Empty>No competitive landscapes yet.</Empty> : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Company</th><th>Website</th><th>Status</th><th className="num">Competitors</th>
                  <th>Requested</th><th>Completed</th><th>Action</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((job) => (
                  <tr key={job.job_id}>
                    <td className="primary-text">{job.company_name || "Researching…"}</td>
                    <td>{job.website}</td>
                    <td>
                      <Badge tone={statusTone(job.status)}>{humanize(job.status)}</Badge>
                      {job.error && <div className="secondary-text ops-bad-text">{job.error}</div>}
                    </td>
                    <td className="num">{fmt(job.competitor_count || 0)}</td>
                    <td className="ops-nowrap">{localTime(job.created_at)}</td>
                    <td className="ops-nowrap">{localTime(job.completed_at)}</td>
                    <td>
                      {job.status === "completed" ? (
                        <a className="button small" href={`/api/competitive-landscapes/${job.job_id}/download`}>
                          <Download size={14} aria-hidden="true" /> Download
                        </a>
                      ) : job.status === "failed" ? (
                        <button type="button" className="button small" onClick={() => retry(job.job_id)}>
                          <RefreshCw size={14} aria-hidden="true" /> Retry
                        </button>
                      ) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}

/* ------------------------------------------------------------------ talent monitor */

const FOUNDER_VIEWS = [
  ["priority", "Priority signals"],
  ["universe", "Talent universe"],
  ["activity", "Activity monitor"],
  ["identity", "Identity review"],
  ["settings", "Settings"],
];
const ANALYST_STATUSES = ["new", "monitoring", "priority", "contact_now", "watch", "needs_research", "false_positive", "not_relevant", "archived"];
const CONFIDENCE_TONE = { high: "ok", medium: "warn", low: "muted" };
const JSON_HEADERS = { "Content-Type": "application/json" };
// The API's neutral alias for the built-in single-thesis fit score.
const legacyFit = (row) => row.legacy_thesis_fit_score;

function FounderProfile({ candidateId, onClose, onChanged }) {
  const { admin, requestLogin } = useAdmin();
  const profile = useApi(`/api/founder-signals/candidates/${candidateId}`, [candidateId]);
  const [busy, setBusy] = useState(false);
  if (profile.loading && !profile.data) return <Modal title="Talent profile" onClose={onClose} wide><Loading /></Modal>;
  const row = profile.data;
  if (!row) return null;
  const act = async (action, value = "") => {
    if (!admin) return requestLogin();
    setBusy(true);
    try {
      await api(`/api/founder-signals/candidates/${candidateId}/action`, { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ action, value }) });
      onChanged(); onClose();
    } finally { setBusy(false); }
  };
  const scores = [
    ["Priority", row.overall_priority_score],
    ["Transition", row.founder_transition_score],
    ["Talent", row.talent_score],
    ["Legacy thesis fit", legacyFit(row)],
    ["Identity confidence", row.identity_confidence],
  ];
  return (
    <Modal
      wide
      title={row.full_name}
      onClose={onClose}
      footer={<>
        <label className="ops-inline-label">
          Analyst status
          <select className="select" defaultValue={row.analyst_status} onChange={(event) => act("status", event.target.value)} disabled={busy}>
            {ANALYST_STATUSES.map((value) => <option key={value} value={value}>{humanize(value)}</option>)}
          </select>
        </label>
        <span className="nav-spacer" />
        <button type="button" className="button" onClick={() => act("monitoring", row.monitoring_status === "active" ? "inactive" : "active")} disabled={busy}>
          {row.monitoring_status === "active" ? "Stop monitoring" : "Start monitoring"}
        </button>
        <button type="button" className="button primary" onClick={() => act("outreach", "completed")} disabled={busy}>Mark outreach completed</button>
      </>}
    >
      <p className="lede">{row.current_title}{row.current_employer ? ` · ${row.current_employer}` : ""}</p>
      <div className="stat-grid">
        {scores.map(([label, value]) => <Stat key={label} label={label} value={has(value) ? value : "—"} />)}
      </div>
      <div className="grid-halves">
        <Panel title="Professional profile">
          <div className="panel-body">
            <KV rows={[
              ["School / lab", [row.school, row.research_laboratory].filter(Boolean).join(" · ") || "Not verified"],
              ["Location", row.geographic_location || "Not verified"],
              ["Technical focus", (row.technical_categories || []).join(", ") || "Not set"],
              ["GitHub", row.github_username
                ? <a className="ops-link" href={row.github_profile_url} target="_blank" rel="noreferrer">@{row.github_username}</a>
                : "Unresolved"],
            ]} />
          </div>
        </Panel>
        <Panel title="Activity" subtitle="Public events per month">
          <div className="panel-body">
            {(row.activity_monthly || []).length ? (
              <div className="ops-activity" role="img" aria-label="Monthly public activity">
                {(row.activity_monthly || []).slice(0, 6).reverse().map((month) => (
                  <div key={month.metric_month} title={`${month.total_activity} events`}>
                    <span style={{ height: `${Math.max(5, Math.min(100, month.total_activity * 4))}%` }} />
                    <small>{month.metric_month.slice(5)}</small>
                  </div>
                ))}
              </div>
            ) : <Empty>No activity collected yet.</Empty>}
          </div>
        </Panel>
      </div>
      <div className="stack">
        <Panel title="Verified pedigree">
          {row.pedigree?.length ? (
            <div className="signal-list">
              {row.pedigree.map((item) => (
                <div className="signal-item" key={item.evidence_id}>
                  <div className="signal-top">
                    <span className="signal-title">{item.label}</span>
                    <Badge tone={item.verification_status === "verified" ? "ok" : "warn"}>
                      {item.verification_status === "verified" ? "Verified" : "Needs review"} · {item.confidence}%
                    </Badge>
                  </div>
                  <div className="signal-copy">{item.evidence}</div>
                  <div className="meta-row"><a href={item.source_url} target="_blank" rel="noreferrer">{humanize(item.provider)}</a></div>
                </div>
              ))}
            </div>
          ) : <Empty>No non-GitHub pedigree evidence collected yet.</Empty>}
        </Panel>
        <Panel title="Signal history">
          {row.signals?.length ? (
            <div className="signal-list">
              {row.signals.map((signal) => (
                <div className="signal-item" key={signal.signal_id}>
                  <div className="signal-top">
                    <span className="signal-title">{humanize(signal.signal_type)}</span>
                    <span className="secondary-text">{new Date(signal.event_at).toLocaleDateString()}</span>
                  </div>
                  <div className="signal-copy">{signal.explanation}</div>
                  <div className="meta-row">{signal.evidence}</div>
                </div>
              ))}
            </div>
          ) : <Empty>No credible founder-transition signal yet.</Empty>}
        </Panel>
        <Panel title="Collaborators">
          {row.relationships?.length ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Collaborator</th><th>Relationship</th><th className="num">Strength</th></tr></thead>
                <tbody>
                  {row.relationships.map((item) => (
                    <tr key={item.relationship_id}>
                      <td className="primary-text">{item.collaborator_name || item.collaborator_username}</td>
                      <td>{words(item.relationship_type)}</td>
                      <td className="num">{item.strength}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <Empty>No public collaborator links detected.</Empty>}
        </Panel>
      </div>
    </Modal>
  );
}

function FounderSignalsPage() {
  const { admin, requestLogin } = useAdmin();
  const [view, setView] = useState("priority");
  const [tick, setTick] = useState(0);
  const [selected, setSelected] = useState("");
  const [query, setQuery] = useState("");
  const [minimumScore, setMinimumScore] = useState(0);
  const [sort, setSort] = useState("priority");
  const [message, setMessage] = useState("");
  const overview = useApi("/api/founder-signals/overview", [tick]);
  const candidateUrl = `/api/founder-signals/candidates?page_size=100&minimum_score=${view === "priority" ? Math.max(50, minimumScore) : minimumScore}&sort=${sort}&q=${encodeURIComponent(query)}`;
  const candidates = useApi(candidateUrl, [tick, view, query, minimumScore, sort]);
  const identities = useApi("/api/founder-signals/identity-review", [tick]);
  const settings = useApi("/api/founder-signals/settings", [tick]);
  const jobs = useApi("/api/founder-signals/jobs", [tick]);
  const rows = candidates.data?.rows || [];
  const mutate = async (path, options = {}) => {
    if (!admin) return requestLogin();
    setMessage("");
    try {
      const result = await api(path, options);
      setTick((value) => value + 1);
      return result;
    } catch (err) {
      setMessage(err.payload?.detail || err.message);
    }
  };
  const upload = async (event) => {
    const input = event.target;
    const file = input.files?.[0];
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    const result = await mutate("/api/founder-signals/import", { method: "POST", body });
    if (result) setMessage(`${result.created} people imported · ${result.identity_review} possible duplicates need review`);
    input.value = "";
  };
  const addPerson = async (event) => {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    const values = Object.fromEntries(form.entries());
    values.technical_categories = String(values.technical_categories || "").split(",").map((v) => v.trim()).filter(Boolean);
    const result = await mutate("/api/founder-signals/candidates", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ values }) });
    if (result?.status === "needs_review") setMessage("Possible duplicate found. Review the existing identity before creating another record.");
    else formElement.reset();
  };
  const runJob = async (job_type) => {
    const result = await mutate("/api/founder-signals/jobs", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ job_type }) });
    if (result) setMessage(`${humanize(job_type)} queued`);
  };
  const saveSettings = async (event) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const list = (name) => String(form.get(name) || "").split("\n").map((v) => v.trim()).filter(Boolean);
    await mutate("/api/founder-signals/settings", {
      method: "PUT",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        values: {
          target_companies: list("target_companies"),
          target_universities: list("target_universities"),
          target_laboratories: list("target_laboratories"),
          technical_categories: list("technical_categories"),
          minimum_alert_threshold: Number(form.get("minimum_alert_threshold")),
          collection_frequency_hours: Number(form.get("collection_frequency_hours")),
          maximum_people_per_run: Number(form.get("maximum_people_per_run")),
          automatic_monitoring_confidence: Number(form.get("automatic_monitoring_confidence")),
        },
      }),
    });
  };
  const identityDecision = (item, accepted) => mutate(`/api/founder-signals/candidates/${item.candidate_id}/identity`, {
    method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ username: item.username, accepted }),
  });
  const o = overview.data?.counts || {};
  return (
    <div className="ops-page">
      <PageHead
        eyebrow={EYEBROW}
        title="Talent monitor"
        description="Public, evidence-backed signals that strong technical people may be getting ready to start a company."
      />
      <div className="stat-grid">
        <Stat label="Talent universe" value={fmt(o.total || 0)} />
        <Stat label="Actively monitored" value={fmt(o.monitored || 0)} />
        <Stat label="Priority signals" value={fmt(o.priority || 0)} />
        <Stat label="Signals · 30 days" value={fmt(o.signals_30d || 0)} />
        <Stat label="Identity review" value={fmt(o.identity_review || 0)} />
      </div>
      <Tabs tabs={FOUNDER_VIEWS} value={view} onChange={setView} />
      <Notice tone="info">{message}</Notice>

      {(view === "priority" || view === "universe") && <>
        {view === "universe" && (
          <div className="grid-halves">
            <Panel title="Add a person">
              <form className="panel-body form-grid" onSubmit={addPerson}>
                <Field label="Full name"><input className="input" name="full_name" required /></Field>
                <Field label="Current employer"><input className="input" name="current_employer" /></Field>
                <Field label="Current title"><input className="input" name="current_title" /></Field>
                <Field label="School or lab"><input className="input" name="school" /></Field>
                <Field label="GitHub username" hint="optional"><input className="input" name="github_username" /></Field>
                <Field label="Categories" hint="comma separated"><input className="input" name="technical_categories" /></Field>
                <div className="form-actions full"><button className="button primary" type="submit">Add person</button></div>
              </form>
            </Panel>
            <Panel title="Import a talent universe" subtitle="CSV or Excel. Ambiguous matches go to Identity review.">
              <div className="panel-body">
                <Field label="File" hint="CSV or XLSX">
                  <input className="input" type="file" accept=".csv,.xlsx" onChange={upload} />
                </Field>
              </div>
            </Panel>
          </div>
        )}
        <Panel>
          <div className="filterbar">
            <Search size={16} aria-hidden="true" className="ops-muted-icon" />
            <input className="input search-input" type="search" value={query} onChange={(e) => setQuery(e.target.value)}
              placeholder="Search people, employers or GitHub" aria-label="Search people, employers or GitHub" />
            <label className="ops-inline-label">
              Minimum score
              <input className="input ops-num" type="number" min="0" max="100" value={minimumScore} onChange={(e) => setMinimumScore(Number(e.target.value))} />
            </label>
            <select className="select" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort by">
              <option value="priority">Highest priority</option>
              <option value="signal">Most recent signal</option>
              <option value="transition">Founder transition</option>
              <option value="talent">Talent quality</option>
              <option value="fit">Legacy thesis fit</option>
            </select>
            <span className="nav-spacer" />
            <a className="button small" href="/api/founder-signals/export"><Download size={14} aria-hidden="true" /> Export CSV</a>
          </div>
          {candidates.loading && !candidates.data ? <Loading /> : rows.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Person</th><th>Affiliation</th><th>Focus</th>
                    <th className="num">Transition</th><th className="num">Talent</th>
                    <th className="num" title="Fit against the built-in legacy thesis, not your mandates">Thesis fit</th>
                    <th className="num">Priority</th><th>Identity</th><th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.candidate_id} className="clickable" onClick={() => setSelected(row.candidate_id)}>
                      <td>
                        <button type="button" className="link-button" onClick={(e) => { e.stopPropagation(); setSelected(row.candidate_id); }}>
                          {row.full_name}
                        </button>
                        <div className="secondary-text">
                          {row.github_username ? `@${row.github_username}` : "GitHub unresolved"}
                          {row.synthetic && <> · <Badge tone="muted">Synthetic</Badge></>}
                        </div>
                      </td>
                      <td>{row.current_employer}<div className="secondary-text">{row.current_title}</div></td>
                      <td>{(row.technical_categories || []).slice(0, 2).join(" · ") || "—"}</td>
                      <td className="num">{row.founder_transition_score}</td>
                      <td className="num">{row.talent_score}</td>
                      <td className="num">{legacyFit(row)}</td>
                      <td className="num"><Score value={has(row.overall_priority_score) ? row.overall_priority_score : null} /></td>
                      <td><Badge tone={CONFIDENCE_TONE[row.confidence_level] || "muted"}>{row.identity_confidence}%</Badge></td>
                      <td>{humanize(row.analyst_status)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <Empty>No people match this view. Import a talent universe, or load synthetic examples in Settings.</Empty>}
        </Panel>
      </>}

      {view === "activity" && <>
        <WorkerStrip
          label="GitHub collection"
          state={overview.data?.github?.configured ? "ok" : "warn"}
          title={overview.data?.github?.configured ? "GitHub API connected" : "GitHub token required"}
          detail="GitHub tracks activity. OpenAlex and Semantic Scholar independently validate research pedigree."
        >
          <button type="button" className="button small" onClick={() => runJob("talent_discovery")}><Users size={14} aria-hidden="true" /> Discover talent</button>
          <button type="button" className="button small" onClick={() => runJob("pedigree_enrichment")}><Search size={14} aria-hidden="true" /> Enrich pedigree</button>
          <button type="button" className="button small" onClick={() => runJob("github_collection")}><RefreshCw size={14} aria-hidden="true" /> Collect now</button>
          <button type="button" className="button small" onClick={() => runJob("score_recalculation")}>Recalculate scores</button>
        </WorkerStrip>
        <Panel title="Collection jobs">
          {(jobs.data?.rows || []).length ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Job</th><th>Status</th><th>Started</th><th className="num">Succeeded</th><th className="num">Failed</th></tr></thead>
                <tbody>
                  {(jobs.data?.rows || []).map((job) => (
                    <tr key={job.job_id}>
                      <td className="primary-text">{humanize(job.job_type)}</td>
                      <td><Badge tone={statusTone(job.status)}>{humanize(job.status)}</Badge></td>
                      <td className="ops-nowrap">{localTime(job.started_at || job.created_at)}</td>
                      <td className="num">{job.succeeded}</td>
                      <td className="num">{job.failed}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : jobs.loading ? <Loading /> : <Empty>No collection jobs have run yet.</Empty>}
        </Panel>
      </>}

      {view === "identity" && ((identities.data?.rows || []).length ? (
        <div className="card-grid">
          {identities.data.rows.map((item) => (
            <article className="ops-deal" key={item.identity_id}>
              <div>
                <h3 className="ops-deal-name">{item.full_name}</h3>
                <div className="secondary-text">{item.current_title} · {item.current_employer}</div>
              </div>
              <div className="tag-row">
                <a className="tag brand" href={item.profile_url} target="_blank" rel="noreferrer">@{item.username}</a>
                <Badge tone="muted">{item.confidence_score}% confidence</Badge>
              </div>
              <ul className="ops-evidence">{item.evidence.map((value) => <li key={value}>{value}</li>)}</ul>
              {item.contradictions.map((value) => <p className="ops-bad-text" key={value}>{value}</p>)}
              <div className="ops-deal-foot">
                <button type="button" className="button small primary" onClick={() => identityDecision(item, true)}>Approve match</button>
                <button type="button" className="button small danger" onClick={() => identityDecision(item, false)}>Reject match</button>
              </div>
            </article>
          ))}
        </div>
      ) : (
        <div className="panel"><Empty>No ambiguous GitHub identities need review.</Empty></div>
      ))}

      {view === "settings" && settings.data && (
        <Panel
          title="Monitoring settings"
          subtitle="Who to watch, how often, and when a signal is strong enough to alert."
        >
          <form onSubmit={saveSettings}>
            <div className="panel-body form-grid">
              <Field label="Target companies" hint="one per line">
                <textarea className="textarea" name="target_companies" defaultValue={(settings.data.target_companies || []).join("\n")} />
              </Field>
              <Field label="Target universities" hint="one per line">
                <textarea className="textarea" name="target_universities" defaultValue={(settings.data.target_universities || []).join("\n")} />
              </Field>
              <Field label="Target laboratories" hint="one per line">
                <textarea className="textarea" name="target_laboratories" defaultValue={(settings.data.target_laboratories || []).join("\n")} />
              </Field>
              <Field label="Technical categories" hint="one per line">
                <textarea className="textarea" name="technical_categories" defaultValue={(settings.data.technical_categories || []).join("\n")} />
              </Field>
              <Field label="Minimum alert score">
                <input className="input" name="minimum_alert_threshold" type="number" min="0" max="100" defaultValue={settings.data.minimum_alert_threshold} />
              </Field>
              <Field label="Collection frequency" hint="hours">
                <input className="input" name="collection_frequency_hours" type="number" min="1" defaultValue={settings.data.collection_frequency_hours} />
              </Field>
              <Field label="People per run">
                <input className="input" name="maximum_people_per_run" type="number" min="1" max="5000" defaultValue={settings.data.maximum_people_per_run} />
              </Field>
              <Field label="Automatic identity threshold" hint="70–100">
                <input className="input" name="automatic_monitoring_confidence" type="number" min="70" max="100" defaultValue={settings.data.automatic_monitoring_confidence} />
              </Field>
              <div className="form-actions full"><button className="button primary" type="submit">Save settings</button></div>
            </div>
          </form>
          <div className="panel-foot">
            <span>GitHub API: {settings.data.github_api_configured ? "configured" : "not configured"} · the token is never displayed</span>
            <button type="button" className="button small" onClick={() => mutate("/api/founder-signals/seed-demo", { method: "POST" })}>Load synthetic demo data</button>
          </div>
        </Panel>
      )}
      {selected && <FounderProfile candidateId={selected} onClose={() => setSelected("")} onChanged={() => setTick((v) => v + 1)} />}
    </div>
  );
}

/* ------------------------------------------------------------------ funnel attrition */

// Intake vs screening throughput: a verdict and two numbers per window. A
// stat card, not a chart -- plotting it would add a scale and a legend to
// communicate one comparison.
function Throughput({ windows }) {
  if (!windows?.length) return null;
  return (
    <div className="stat-grid">
      {windows.map((w) => {
        const label = w.window_hours === 24 ? "Last 24 hours" : "Last 7 days";
        const state = w.stalled ? "stalled" : w.keeping_up ? "ok" : "behind";
        const verdict = w.stalled
          ? "Screening stopped"
          : w.keeping_up
            ? "Screening keeps up"
            : `${w.overload_ratio}× more arriving than screened`;
        return (
          <div key={w.window_hours} className={`stat ops-throughput ${state}`}>
            <div className="stat-label">{label}</div>
            <div className="ops-verdict">{verdict}</div>
            <dl className="kv">
              <dt>Arriving</dt><dd>{num(w.arrived)} <span className="secondary-text">({w.arrival_per_min}/min)</span></dd>
              <dt>Fetched</dt><dd>{num(w.fetched)} <span className="secondary-text">({w.fetch_per_min}/min)</span></dd>
            </dl>
          </div>
        );
      })}
    </div>
  );
}

// Each bar is full width and shows one stage's own split, rather than being
// scaled to the stage's share of the starting population. Measured against
// real data, proportional widths put the last four stages at ~1.2px -- the
// funnel discards 99.2% overall, so every stage past the third is invisible,
// and those are the ones worth reading. Cumulative attrition is carried as an
// explicit "% of top-line" number instead. Continued and removed are the two
// states a reader must tell apart, so they carry the colour (violet vs red,
// validated for colour-vision separation).
function StageBar({ stage }) {
  const part = (n) => (stage.entered > 0 ? (n / stage.entered) * 100 : 0);
  return (
    <div className="ops-stage-bar" role="img"
      aria-label={`${stage.label}: ${num(stage.dropped)} removed, ${num(stage.survived)} continued`}>
      {stage.survived > 0 && (
        <span className="ops-continued" style={{ flexGrow: part(stage.survived) }} title={`Continued: ${num(stage.survived)}`} />
      )}
      {stage.dropped > 0 && (
        <span className="ops-removed" style={{ flexGrow: part(stage.dropped) }}
          title={`Removed here: ${num(stage.dropped)} (${pct(stage.drop_rate)} of what reached this step)`} />
      )}
    </div>
  );
}

function FunnelTable({ funnel, openReasons = false }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Step</th>
            <th className="num">In</th>
            <th className="num">Out</th>
            <th className="num">Continued</th>
            <th className="num">Drop rate</th>
            {/* What this step shaved off the original population: a step
                removing 90% of a population already down to 0.1% of the top
                line is doing almost nothing to the funnel. */}
            <th className="num">% of top-line</th>
            <th>Split</th>
          </tr>
        </thead>
        <tbody>
          {funnel.stages.map((stage) => (
            <tr key={stage.key}>
              <td style={{ minWidth: 260 }}>
                <span className="primary-text">{stage.label}</span>
                {durationLabel(stage.median_screen_seconds) && (
                  <span className="ops-latency"
                    title="Median time one domain spent being fetched and scored at this step, timed per domain rather than divided out of a batch">
                    {durationLabel(stage.median_screen_seconds)} / domain
                  </span>
                )}
                {durationLabel(stage.median_seconds) && (
                  <span className="ops-latency quiet"
                    title="Median time from the certificate arriving to this verdict being written, including time waiting in the queue">
                    {durationLabel(stage.median_seconds)} end to end
                  </span>
                )}
                {stage.note && <div className="secondary-text">{stage.note}</div>}
                {stage.reasons?.length > 0 && (
                  <details className="ops-reasons" open={openReasons}>
                    <summary>{stage.reasons.length} {stage.reasons.length === 1 ? "check" : "checks"}</summary>
                    <ul>
                      {stage.reasons.map((reason) => (
                        <li key={reason.key}>
                          <span>{reason.label}</span>
                          <span className="ops-nowrap">
                            {num(reason.dropped)} · {pct(reason.share_of_stage)}
                            {durationLabel(reason.median_screen_seconds) && (
                              <span className="ops-latency quiet" title="Median time one domain spent being fetched and scored before this check answered">
                                {durationLabel(reason.median_screen_seconds)}/domain
                              </span>
                            )}
                            {durationLabel(reason.median_seconds) && (
                              <span className="ops-latency quiet" title="Median from the certificate arriving to this verdict, including queue wait">
                                {durationLabel(reason.median_seconds)}
                              </span>
                            )}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </td>
              <td className="num">{num(stage.entered)}</td>
              <td className="num">{num(stage.dropped)}</td>
              <td className="num">{num(stage.survived)}</td>
              <td className="num">{stage.entered > 0 ? pct(stage.drop_rate) : "—"}</td>
              <td className="num">{pct(stage.shave_of_top)}</td>
              <td style={{ minWidth: 180 }}><StageBar stage={stage} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FunnelPage() {
  const { data, error, loading } = useApi("/api/funnel");
  const head = (
    <PageHead
      eyebrow={EYEBROW}
      title="Funnel attrition"
      description="Where domains leave the pipeline in this pass. Every drop is a decision the pipeline recorded; checks within a phase are listed in the order the code runs them, and a domain stops at the first one that claims it."
    />
  );
  if (loading && !data) return <div className="ops-page">{head}<Loading /></div>;
  if (error) return <div className="ops-page">{head}<ErrorBox>Could not read the funnel: {error}</ErrorBox></div>;
  if (!data) return null;

  const funnel = data.funnel || { stages: [] };
  const sources = data.sources || {};
  const sourceLabels = { certstream: "CertStream", zone: "Zone files" };

  return (
    <div className="ops-page">
      {head}
      <div className="stat-grid">
        <Stat
          label="Domains found"
          value={num(funnel.entered)}
          note={Object.entries(sources).map(([key, count]) => `${sourceLabels[key] || key} ${num(count)}`).join(" · ")}
        />
        <Stat label="Candidates" value={num(data.candidates)} note="Reached the three buckets" />
        <Stat label="Kept by LLM review" value={num(data.kept)} tone="ok" />
      </div>
      <Throughput windows={data.throughput} />

      {data.counters_resyncing && (
        <Notice>
          Intake counters are resyncing after a restart, so the junk step reads zero until the next flush. This means “no data”, not “nothing was filtered”.
        </Notice>
      )}
      {!data.funnel_live && (
        <Notice>
          No intake counted for this run yet. Counters appear once the listener has processed a frame. This means “no data”, not zero.
        </Notice>
      )}

      <div className="ops-legend" aria-hidden="true">
        <span><i className="ops-continued" /> Continued</span>
        <span><i className="ops-removed" /> Removed at this step</span>
      </div>

      {data.intake && (
        <Panel
          title="Intake: refused on the name"
          subtitle={<>
            Counted in <strong>sightings</strong>: one per certificate a domain appears on, so a domain renewing five times counts five times.
            Resets when the listener restarts. Nothing here costs a request, and most of it reflects your extension choice rather than a filter finding something wrong.
          </>}
        >
          <FunnelTable funnel={data.intake} openReasons />
        </Panel>
      )}

      <Panel
        title="Screening: what happened to the domains kept"
        subtitle={<>
          Counted in <strong>domains</strong>, once each, from rows that carry a verdict. Phases follow <span className="code">route_company</span>’s
          own evaluation order. This chain does not continue the one above: the two count different things.
        </>}
        footer={funnel.note}
      >
        <FunnelTable funnel={funnel} openReasons />
      </Panel>

      {data.biggest_losses?.length > 0 && (
        <div className="ops-gap">
          <Notice tone="info">
            <strong>Removing the most:</strong>{" "}
            {data.biggest_losses.map((l) => `${l.label} (${num(l.dropped)}, ${pct(l.shave_of_top)} of the top line)`).join(" · ")}
          </Notice>
        </div>
      )}
    </div>
  );
}

export {
  AdminContext,
  useAdmin,
  api,
  useApi,
  HomePage,
  FounderSignalsPage,
  CertStreamPage,
  FunnelPage,
  FormDPage,
  SearchCorpusPage,
  HealthPage,
  ClaudeQueuePage,
  CompetitiveLandscapePage,
  ClaudeNotifier,
  GlobalWorkerControls,
  ErrorBox,
  Loading,
};
