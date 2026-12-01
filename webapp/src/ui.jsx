// Shared presentation primitives. Every page uses these so the app reads as
// one product. Styles live in theme.css.
import React, { useEffect, useState } from "react";
import { X } from "lucide-react";

export const fmtDate = (value) => {
  if (!value) return "—";
  const d = new Date(String(value).length === 10 ? `${value}T00:00:00Z` : value);
  return Number.isNaN(d.getTime()) ? String(value).slice(0, 10) : d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
};
export const fmtNum = (value, digits = 0) =>
  value === null || value === undefined || value === "" ? "—" : Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });
export const pct = (value) => (value === null || value === undefined ? "—" : `${Math.round(Number(value) * 100)}%`);
export const humanize = (value) => {
  const text = String(value || "").replaceAll("_", " ").trim();
  return text ? text[0].toUpperCase() + text.slice(1) : "";
};
export const money = (value) => (value ? `$${Number(value).toLocaleString()}` : "—");
export function relativeDate(value) {
  if (!value) return "";
  const days = Math.round((Date.now() - new Date(value).getTime()) / 86400000);
  if (Number.isNaN(days)) return "";
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 30) return `${days}d ago`;
  if (days < 365) return `${Math.round(days / 30)}mo ago`;
  return `${(days / 365).toFixed(1)}y ago`;
}
export function initials(name) {
  const words = String(name || "?").replace(/[^\p{L}\s]/gu, " ").split(/\s+/).filter(Boolean);
  return ((words[0]?.[0] || "?") + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase();
}

export function PageHead({ eyebrow, title, description, actions, crumbs }) {
  return (
    <>
      {crumbs && <div className="crumbs">{crumbs}</div>}
      <div className="page-head">
        <div>
          {eyebrow && <div className="page-eyebrow">{eyebrow}</div>}
          <h1>{title}</h1>
          {description && <p className="lede">{description}</p>}
        </div>
        {actions && <div className="actions">{actions}</div>}
      </div>
    </>
  );
}

/** tone: ok | warn | bad. `hint` becomes the tooltip. */
export function Stat({ label, value, note, tone, hint }) {
  return (
    <div className={`stat${tone ? ` tone-${tone}` : ""}`} title={hint || undefined}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value ?? "—"}</div>
      {note && <div className="stat-note">{note}</div>}
    </div>
  );
}

export function Panel({ title, subtitle, actions, children, footer, className = "", id }) {
  return (
    <section className={`panel ${className}`} id={id}>
      {(title || actions) && (
        <div className="panel-head">
          <div>
            {title && <div className="panel-title">{title}</div>}
            {subtitle && <div className="panel-subtitle">{subtitle}</div>}
          </div>
          {actions && <div className="actions">{actions}</div>}
        </div>
      )}
      {children}
      {footer && <div className="panel-foot">{footer}</div>}
    </section>
  );
}

/** tone: "" (accent) | ok | warn | bad | muted | violet | solid */
export function Badge({ children, tone = "", title }) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>;
}

const STATE_TEXT = { provisional: "provisional", insufficient_data: "insufficient data", not_scored: "not scored" };

/** A 0–100 score with its coverage state. Never shows a bare number for
 *  insufficient data: low coverage means "not yet known", not "weak". */
export function Score({ value, state, title, big = false }) {
  if (value === null || value === undefined) {
    return (
      <span className="score insufficient" title={title}>
        <span className={big ? "score-big" : "score-value"}>—</span>
        <span className="score-state">{STATE_TEXT[state] || "not scored"}</span>
      </span>
    );
  }
  const n = Number(value);
  const band = state === "insufficient_data" ? "insufficient" : n >= 65 ? "high" : n >= 40 ? "mid" : "low";
  return (
    <span className={`score ${band}`} title={title}>
      <span className={big ? "score-big" : "score-value"}>{Math.round(n)}</span>
      {state && state !== "scored" && <span className={`score-state ${state}`}>{STATE_TEXT[state] || humanize(state)}</span>}
    </span>
  );
}

export function ScoreBar({ value }) {
  const n = Math.max(0, Math.min(100, Number(value) || 0));
  return <div className="score-bar"><span style={{ width: `${n}%` }} /></div>;
}

export function Eligibility({ value }) {
  if (!value) return <span className="secondary-text">Not evaluated</span>;
  const tone = value === "eligible" ? "ok" : value === "ineligible" ? "muted" : "warn";
  return <Badge tone={tone}>{humanize(value)}</Badge>;
}

const ROLE_TONE = { founder: "founder", co_founder: "founder", ceo: "executive", cto: "executive", executive: "executive",
  advisor: "advisor", board_member: "advisor", investor: "investor", employee: "team", unknown: "team" };
export function RoleTag({ role }) {
  if (!role) return null;
  return <span className={`role-tag ${ROLE_TONE[role] || "team"}`}>{humanize(role === "co_founder" ? "co-founder" : role)}</span>;
}

export function Avatar({ name, kind = "person", size = "", src }) {
  return (
    <span className={`avatar ${kind === "company" ? "company" : ""} ${size}`} aria-hidden="true">
      {src ? <img src={src} alt="" /> : initials(name)}
    </span>
  );
}

export function Empty({ title, children }) {
  return <div className="empty">{title && <strong>{title}</strong>}{children}</div>;
}

export function Loading({ lines = 3 }) {
  return (
    <div className="loading-block" aria-busy="true" aria-label="Loading">
      {Array.from({ length: lines }, (_, i) => <div className="skeleton" key={i} />)}
    </div>
  );
}

/** tone: "" (warning) | info | ok | error */
export function Notice({ tone = "", children }) {
  if (!children) return null;
  return <div className={`notice ${tone}`} role={tone === "error" ? "alert" : undefined}>{children}</div>;
}

export function Tabs({ tabs, value, onChange, className = "", ariaLabel }) {
  return (
    <div className={`tabs ${className}`.trim()} role="tablist" aria-label={ariaLabel}>
      {tabs.map(([id, text, count]) => (
        <button key={id} type="button" role="tab" aria-selected={value === id} className={`tab${value === id ? " active" : ""}`} onClick={() => onChange(id)}>
          {text}{count !== undefined && count !== null && <span className="tab-count">{count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Segmented({ options, value, onChange }) {
  return (
    <div className="segmented">
      {options.map(([id, text, Icon]) => (
        <button key={id} type="button" className={value === id ? "active" : ""} onClick={() => onChange(id)} aria-pressed={value === id}>
          {Icon && <Icon size={14} />}{text}
        </button>
      ))}
    </div>
  );
}

export function Field({ label, hint, children, full = false }) {
  return (
    <label className={`field${full ? " full" : ""}`}>
      <span>{label}{hint && <span className="hint"> · {hint}</span>}</span>
      {children}
    </label>
  );
}

export function KV({ rows }) {
  return (
    <dl className="kv">
      {rows.filter(Boolean).map(([k, v]) => (
        <React.Fragment key={k}><dt>{k}</dt><dd>{v === null || v === undefined || v === "" ? "—" : v}</dd></React.Fragment>
      ))}
    </dl>
  );
}

export function Modal({ title, onClose, children, footer, wide = false, className = "" }) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose?.();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className={`modal${wide ? " wide" : ""} ${className}`.trim()} role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : undefined} onMouseDown={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button type="button" className="button ghost icon" onClick={onClose} aria-label="Close"><X size={18} /></button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>
  );
}

export function Toast({ children, onDone, ms = 3200 }) {
  useEffect(() => {
    if (!children) return undefined;
    const t = setTimeout(() => onDone?.(), ms);
    return () => clearTimeout(t);
  }, [children]);
  return children ? <div className="toast" role="status">{children}</div> : null;
}

export function Pager({ offset, limit, total, onChange, loading }) {
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil((total || 0) / limit));
  return (
    <div className="pager">
      <span>{total ? `${fmtNum(offset + 1)}–${fmtNum(Math.min(offset + limit, total))} of ${fmtNum(total)}` : loading ? "Loading…" : "No results"}</span>
      <div className="group">
        <button type="button" className="button small" disabled={page <= 1 || loading} onClick={() => onChange(Math.max(0, offset - limit))}>Previous</button>
        <button type="button" className="button small" disabled={page >= pages || loading} onClick={() => onChange(offset + limit)}>Next</button>
      </div>
    </div>
  );
}

/** Wrap an async action with busy state and success/error feedback. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const run = async (fn, success = "") => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await fn();
      if (success) setMessage(typeof success === "function" ? success(result) : success);
      return result;
    } catch (e) {
      setError(e?.message || String(e));
      return null;
    } finally {
      setBusy(false);
    }
  };
  const feedback = (
    <>
      {message && <Notice tone="ok">{message}</Notice>}
      {error && <Notice tone="error">{error}</Notice>}
    </>
  );
  return { busy, run, feedback, setMessage, setError };
}

export function download(name, data, type = "application/json") {
  const blob = new Blob([typeof data === "string" ? data : JSON.stringify(data, null, 2)], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
