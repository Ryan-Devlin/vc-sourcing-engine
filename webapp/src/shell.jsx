// App shell: header (brand, global search, menus), section navigation,
// routing, authentication and branding. Pages live in intel.jsx (investor
// workflows) and legacy.jsx (pipeline and operations).
import React, { useEffect, useMemo, useRef, useState } from "react";
import { Building2, ChevronDown, LogIn, LogOut, Search, Settings2, Target, UserRound } from "lucide-react";
import { applyBranding, DEFAULT_BRANDING, monogram } from "./brand";
import { Avatar, Empty, Field, Loading, Modal, Notice, PageHead, Score, useAction } from "./ui";
import * as intel from "./intel";
import * as legacy from "./legacy";

const { call, setWorkspace, currentWorkspace } = intel;

/* ------------------------------------------------------------------ routes */

// The investor workflow: four tabs.
const PRIMARY = [
  ["", "This week"],
  ["prospects", "Review queue"],
  ["companies", "Companies & founders"],
  ["collections", "Tracked"],
];
// Sections that share one tab bar; a group opens on its first tab. Admin
// groups are the three entries in the More menu.
const GROUPS = [
  { id: "companies", tabs: [["companies", "Companies"], ["founders", "Founders"]] },
  { id: "collections", tabs: [["collections", "Collections"], ["outreach", "Outreach"], ["alerts", "Watched founders"]] },
  { id: "operations", label: "Operations", admin: true,
    tabs: [["operations", "Overview"], ["sources", "Sources & jobs"], ["signals", "Signals"], ["health", "System health"],
      ["retention", "Data retention"]] },
  { id: "analytics", label: "Analytics", admin: true, tabs: [["analytics", "Sourcing"], ["funnel", "Pipeline funnel"]] },
  { id: "screening", label: "Pipeline monitors", admin: true,
    tabs: [["screening", "Screening"], ["certstream", "CertStream"], ["intake", "Domain intake"], ["crawler", "Domain crawler"],
      ["formd", "SEC Form D"], ["talent", "Talent monitor"], ["claude", "LLM review queue"], ["landscape", "Competitive landscape"]] },
];
const groupOf = (section) => GROUPS.find((g) => g.tabs.some(([id]) => id === section));
// Old hashes keep working.
const ALIASES = { home: "screening", csv: "intake", domains: "crawler", intel: "", overview: "", research: "sources", feed: "",
  tracked: "collections", monitors: "screening" };
const INTEL_ROUTES = new Set(["", "prospects", "companies", "founders", "signals", "mandates", "outreach", "collections",
  "alerts", "analytics", "sources", "settings", "search"]);
// Signals sits with Operations for admins but stays readable by members.
const OPERATIONS_ROUTES = new Set(GROUPS.filter((g) => g.admin).flatMap((g) => g.tabs.map(([id]) => id)).filter((id) => id !== "signals"));
const PIPELINE_ROUTES = new Set(["certstream", "health"]);

function parseRoute(hash) {
  let path = decodeURIComponent(String(hash || "").replace(/^#\/?/, ""));
  if (path.startsWith("intel/")) path = path.slice(6).replace(/^review\//, "prospects/").replace(/^research\b/, "sources").replace(/^overview\b/, "");
  const parts = path.split("/").filter((p) => p !== "");
  const head = parts[0] ?? "";
  const section = head in ALIASES ? ALIASES[head] : head;
  return { section, parts: [section, ...parts.slice(1)] };
}

function useRoute() {
  const [route, setRoute] = useState(() => parseRoute(location.hash));
  useEffect(() => {
    const onHash = () => {
      setRoute(parseRoute(location.hash));
      window.scrollTo({ top: 0 });
    };
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);
  return route;
}

export const navigate = (path) => { location.hash = path ? `#${path}` : "#"; };

/* ------------------------------------------------------------------ hooks */

function useJson(path, deps = []) {
  const [state, set] = useState({ data: null, loading: true, error: "" });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return undefined;
    let live = true;
    set((s) => ({ ...s, loading: true }));
    call(path)
      .then((data) => live && set({ data, loading: false, error: "" }))
      .catch((e) => live && set({ data: null, loading: false, error: e.message }));
    return () => { live = false; };
  }, [path, tick, ...deps]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

function useOutsideClose(open, setOpen) {
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const close = (e) => { if (!ref.current?.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  return ref;
}

/* ------------------------------------------------------------------ header */

function Brand({ branding }) {
  return (
    <a href="#" className="site-logo" aria-label={`${branding.product_name} home`}>
      {branding.logo_url
        ? <img src={branding.logo_url} alt={branding.firm_name || branding.product_name} />
        : <><span className="brand-mark" aria-hidden="true">{monogram(branding)}</span>
          {branding.firm_name && <span className="brand-name">{branding.firm_name}</span>}</>}
      <span className="site-logo-product">{branding.product_name}</span>
    </a>
  );
}

function GlobalSearch({ enabled }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [hits, setHits] = useState({ companies: [], people: [] });
  const ref = useOutsideClose(open, setOpen);
  useEffect(() => {
    const text = q.trim();
    if (!enabled || text.length < 2) { setHits({ companies: [], people: [] }); return undefined; }
    let live = true;
    const t = setTimeout(async () => {
      const body = (sort) => ({ filters: { field: "text", cmp: "contains", value: text }, sort, limit: 5 });
      try {
        const [c, p] = await Promise.all([
          call("/api/intel/companies/search", { method: "POST", body: body("quality") }),
          call("/api/intel/people/search", { method: "POST", body: body("quality") }),
        ]);
        if (live) { setHits({ companies: c.rows || [], people: p.rows || [] }); setOpen(true); }
      } catch { /* search is best-effort */ }
    }, 220);
    return () => { live = false; clearTimeout(t); };
  }, [q, enabled]);
  const submit = (e) => {
    e.preventDefault();
    if (q.trim()) { navigate(`search/${encodeURIComponent(q.trim())}`); setOpen(false); }
  };
  // Hits are real links (keyboard-reachable); this only closes the menu.
  const pick = () => { setOpen(false); setQ(""); };
  const any = hits.companies.length + hits.people.length > 0;
  return (
    <form className="site-search" role="search" onSubmit={submit} ref={ref}>
      <Search size={17} aria-hidden="true" />
      <input value={q} onChange={(e) => setQ(e.target.value)} onFocus={() => any && setOpen(true)}
        placeholder={enabled ? "Search companies and founders…" : "Sign in to search"} aria-label="Search" autoComplete="off" disabled={!enabled} />
      {open && any && (
        <div className="search-results">
          {hits.companies.length > 0 && <div className="menu-label">Companies</div>}
          {hits.companies.map((c) => (
            <a className="search-hit" key={c.company_id} href={`#companies/${c.company_id}`} onClick={() => pick()}>
              <Avatar name={c.name} kind="company" size="small" />
              <span><strong>{c.name}</strong><span>{c.primary_domain}</span></span>
            </a>
          ))}
          {hits.people.length > 0 && <div className="menu-label">Founders & people</div>}
          {hits.people.map((p) => (
            <a className="search-hit" key={p.person_id} href={`#founders/${p.person_id}`} onClick={() => pick()}>
              <Avatar name={p.full_name} size="small" />
              <span><strong>{p.full_name}</strong><span>{p.headline || p.company?.name || ""}</span></span>
            </a>
          ))}
          <button type="submit" className="link-button" style={{ padding: "8px 10px" }}>See all results for “{q.trim()}”</button>
        </div>
      )}
    </form>
  );
}

function MoreMenu({ section }) {
  const [open, setOpen] = useState(false);
  const ref = useOutsideClose(open, setOpen);
  const current = groupOf(section)?.id;
  const admin = GROUPS.filter((g) => g.admin);
  return (
    <div className="menu" ref={ref}>
      <button type="button" className={`button${admin.some((g) => g.id === current) ? " outline" : ""}`} aria-expanded={open} aria-haspopup="menu" onClick={() => setOpen((v) => !v)}>
        More <ChevronDown size={15} />
      </button>
      {open && (
        <div className="menu-panel" role="menu">
          {admin.map((g) => (
            <a key={g.id} href={`#${g.tabs[0][0]}`} role="menuitem" className={current === g.id ? "active" : ""} onClick={() => setOpen(false)}>{g.label}</a>
          ))}
        </div>
      )}
    </div>
  );
}

function GroupTabs({ group, section }) {
  return (
    <nav className="tabs" aria-label={group.label || "Views"}>
      {group.tabs.map(([id, text]) => (
        <a key={id} href={`#${id}`} className={`tab${id === section ? " active" : ""}`} aria-current={id === section ? "page" : undefined}>{text}</a>
      ))}
    </nav>
  );
}

function UserMenu({ session, admin, onAdminLogin, onChanged }) {
  const [open, setOpen] = useState(false);
  const ref = useOutsideClose(open, setOpen);
  const member = session?.member;
  const workspaces = useJson(member?.system_admin ? "/api/intel/workspaces" : null, [member?.member_id]);
  if (!session?.authenticated) {
    return (
      <button type="button" className="button primary" onClick={() => navigate("signin")}>
        <LogIn size={15} /> Sign in
      </button>
    );
  }
  const signOut = async () => {
    if (member.via === "member") await call("/api/intel/session", { method: "DELETE" });
    else await call("/api/auth/logout", { method: "POST" });
    setWorkspace("");
    setOpen(false);
    onChanged();
  };
  const switchTo = (slug) => { setWorkspace(slug); setOpen(false); onChanged(); };
  const rows = member.system_admin ? (workspaces.data?.rows || []).filter(Boolean) : [];
  return (
    <div className="menu" ref={ref}>
      <button type="button" className="user-chip" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {member.display_name || member.handle}
        <Avatar name={member.display_name || member.handle} size="small" />
      </button>
      {open && (
        <div className="menu-panel" role="menu">
          <div className="menu-note">
            <strong style={{ color: "var(--ink)" }}>{session.workspace?.name}</strong><br />
            {member.role}{member.via === "admin" ? " · admin login" : ""}
          </div>
          {rows.length > 1 && <><div className="menu-divider" /><div className="menu-label">Switch workspace</div>
            {rows.map((w) => (
              <button key={w.workspace_id} type="button" onClick={() => switchTo(w.slug)} className={w.slug === (currentWorkspace() || session.workspace?.slug) ? "active" : ""}>
                <Building2 size={15} /> {w.name}
              </button>
            ))}</>}
          <div className="menu-divider" />
          <a href="#mandates" onClick={() => setOpen(false)}><Target size={15} /> Investment mandates</a>
          <a href="#settings" onClick={() => setOpen(false)}><Settings2 size={15} /> Workspace settings</a>
          {!admin && member.via === "member" && <button type="button" onClick={() => { setOpen(false); onAdminLogin(); }}><UserRound size={15} /> System admin login</button>}
          <button type="button" onClick={signOut}><LogOut size={15} /> Sign out</button>
        </div>
      )}
    </div>
  );
}

function ApiStatus() {
  const health = useJson("/api/healthz");
  const ok = !health.loading && !health.error;
  return (
    <span className={`status-pill ${health.loading ? "" : ok ? "ok" : "warn"}`} title="Connection to the API">
      <span className="status-dot" />{health.loading ? "Connecting" : ok ? "Live" : "Offline"}
    </span>
  );
}

/* ------------------------------------------------------------------ auth */

function AdminLoginModal({ onClose, onDone }) {
  const [password, setPassword] = useState("");
  const action = useAction();
  const submit = (e) => {
    e.preventDefault();
    action.run(() => call("/api/auth/login", { method: "POST", body: { password } })).then((r) => r && onDone());
  };
  return (
    <Modal title="System admin login" onClose={onClose}>
      <form onSubmit={submit} style={{ display: "grid", gap: 14 }}>
        <p className="lede" style={{ fontSize: 14 }}>The platform admin password. It opens the default workspace as its owner and enables pipeline controls.</p>
        <Field label="Password"><input className="input" type="password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} required /></Field>
        {action.feedback}
        <div className="form-actions"><button type="button" className="button" onClick={onClose}>Cancel</button><button className="button primary" disabled={action.busy}>Log in</button></div>
      </form>
    </Modal>
  );
}

function SignInPage({ branding, onSignedIn, onAdminLogin }) {
  const [values, setValues] = useState({ workspace: "", handle: "", passcode: "" });
  const action = useAction();
  const submit = (e) => {
    e.preventDefault();
    action.run(() => call("/api/intel/session", { method: "POST", body: { ...values, workspace: values.workspace || "default" } }))
      .then((r) => { if (r) { onSignedIn(); if (parseRoute(location.hash).section === "signin") navigate(""); } });
  };
  const set = (key) => (e) => setValues({ ...values, [key]: e.target.value });
  return (
    <div className="signin">
      <div className="signin-intro">
        <div className="page-eyebrow">{branding.firm_name || "Welcome"}</div>
        <h1>{branding.product_name}</h1>
        <p className="lede">Discover, evaluate and track companies and founders against your firm’s own investment mandates. Sign in to your workspace to continue.</p>
      </div>
      <section className="panel">
        <div className="panel-head"><div><div className="panel-title">Sign in to your workspace</div><div className="panel-subtitle">Ask a workspace owner for a handle and passcode.</div></div></div>
        <form className="panel-body" onSubmit={submit} style={{ display: "grid", gap: 14 }}>
          <Field label="Workspace" hint="slug"><input className="input" value={values.workspace} onChange={set("workspace")} placeholder="default" /></Field>
          <Field label="Handle"><input className="input" value={values.handle} onChange={set("handle")} required autoComplete="username" /></Field>
          <Field label="Passcode"><input className="input" type="password" value={values.passcode} onChange={set("passcode")} required autoComplete="current-password" /></Field>
          {action.feedback}
          <div className="form-actions" style={{ justifyContent: "space-between" }}>
            <button type="button" className="link-button muted" onClick={onAdminLogin}>System admin login</button>
            <button className="button primary" disabled={action.busy}>Sign in</button>
          </div>
        </form>
      </section>
    </div>
  );
}

/* ------------------------------------------------------------------ search page */

function SearchResults({ q }) {
  const body = (sort) => ({ filters: { field: "text", cmp: "contains", value: q }, sort, limit: 50 });
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setData(null);
    Promise.all([
      call("/api/intel/companies/search", { method: "POST", body: body("quality") }),
      call("/api/intel/people/search", { method: "POST", body: body("quality") }),
    ]).then(([c, p]) => live && setData({ companies: c, people: p })).catch((e) => live && setError(e.message));
    return () => { live = false; };
  }, [q]);
  return (
    <>
      <PageHead eyebrow="Search" title={`“${q}”`} description={data ? `${data.companies.total} companies and ${data.people.total} people match.` : "Searching…"} />
      <Notice tone="error">{error}</Notice>
      {!data ? <Loading /> : (
        <>
          <h2 className="section-title">Companies</h2>
          {data.companies.rows.length ? <div className="result-list">{data.companies.rows.map((c) => (
            <a className="result-row" key={c.company_id} href={`#companies/${c.company_id}`}>
              <Avatar name={c.name} kind="company" />
              <div><strong>{c.name}</strong><div className="secondary-text">{[c.primary_domain, c.hq_country, ...(c.sectors || []).slice(0, 2)].filter(Boolean).join(" · ")}</div></div>
              <Score value={c.quality_score} state={c.quality_state} />
            </a>))}</div> : <Empty>No companies match.</Empty>}
          <h2 className="section-title">Founders & people</h2>
          {data.people.rows.length ? <div className="result-list">{data.people.rows.map((p) => (
            <a className="result-row" key={p.person_id} href={`#founders/${p.person_id}`}>
              <Avatar name={p.full_name} />
              <div><strong>{p.full_name}</strong><div className="secondary-text">{[p.headline, p.company?.name, p.location].filter(Boolean).join(" · ")}</div></div>
              <Score value={p.quality_score} state={p.quality_state} />
            </a>))}</div> : <Empty>No people match.</Empty>}
        </>
      )}
    </>
  );
}

/* ------------------------------------------------------------------ errors */

class ErrorBoundary extends React.Component {
  constructor(props) { super(props); this.state = { error: "" }; }
  static getDerivedStateFromError(error) { return { error: error?.message || "This page could not load." }; }
  componentDidUpdate(prev) { if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: "" }); }
  render() {
    if (this.state.error) {
      return <Notice tone="error"><strong>This page hit an error.</strong> {this.state.error} <button type="button" className="link-button" onClick={() => location.reload()}>Reload</button></Notice>;
    }
    return this.props.children;
  }
}

/* ------------------------------------------------------------------ app */

export default function App() {
  const route = useRoute();
  const [admin, setAdmin] = useState(false);
  const [adminModal, setAdminModal] = useState(false);
  const [tick, setTick] = useState(0);
  const refresh = () => setTick((t) => t + 1);
  const session = useJson("/api/intel/session", [tick, admin]);
  const publicBranding = useJson(`/api/intel/branding${currentWorkspace() ? `?workspace=${encodeURIComponent(currentWorkspace())}` : ""}`, [tick]);
  const branding = useMemo(
    () => ({ ...DEFAULT_BRANDING, ...(publicBranding.data?.branding || {}), ...(session.data?.branding || {}) }),
    [publicBranding.data, session.data],
  );
  useEffect(() => { applyBranding(branding); }, [branding]);
  useEffect(() => {
    call("/api/auth/status").then((r) => setAdmin(Boolean(r?.admin))).catch(() => {});
  }, [tick]);

  const authed = Boolean(session.data?.authenticated);
  const member = session.data?.member;
  const workspace = session.data?.workspace;
  const { section, parts } = route;
  const canSeeOperations = admin || Boolean(member?.system_admin);
  const operationsPage = OPERATIONS_ROUTES.has(section);
  // Detail pages (a company, a founder) have no tab bar.
  const group = parts[1] ? null : groupOf(section);
  const primary = groupOf(section)?.id ?? section;
  const requestLogin = () => setAdminModal(true);

  let page;
  if (section === "signin") {
    page = <SignInPage branding={branding} onSignedIn={refresh} onAdminLogin={requestLogin} />;
  } else if ((INTEL_ROUTES.has(section) || operationsPage) && !authed) {
    page = session.loading && !session.data ? <Loading /> : <SignInPage branding={branding} onSignedIn={refresh} onAdminLogin={requestLogin} />;
  } else if (operationsPage && !canSeeOperations) {
    page = (
      <Empty title="Operations access">
        <p>Analytics, sources and the pipeline pages are for system administrators.</p>
        <a className="link-button" href="#">Back to weekly deal flow</a>
      </Empty>
    );
  } else {
    const [, a, b] = parts;
    page = {
      "": () => <intel.WeeklyDealFlow />,
      prospects: () => (a && b ? <intel.ReviewView entityType={a} entityId={b} /> : <intel.Prospects />),
      companies: () => (a ? <intel.CompanyDetail id={a} member={member} /> : <intel.Companies />),
      founders: () => (a ? <intel.PersonDetail id={a} member={member} /> : <intel.Founders />),
      signals: () => <intel.SignalsFeed />,
      mandates: () => (a ? <intel.MandateEditor id={a} member={member} /> : <intel.MandateList member={member} />),
      outreach: () => <intel.OutreachList />,
      collections: () => <intel.Collections />,
      alerts: () => <intel.FounderAlerts />,
      operations: () => <intel.Overview />,
      analytics: () => <intel.Analytics />,
      retention: () => <intel.Retention />,
      sources: () => <intel.Research member={member} />,
      settings: () => <intel.Settings member={member} workspace={workspace} onChanged={refresh} />,
      search: () => <SearchResults q={a || ""} />,
      screening: () => <legacy.HomePage />,
      talent: () => <legacy.FounderSignalsPage />,
      certstream: () => <legacy.CertStreamPage />,
      funnel: () => <legacy.FunnelPage />,
      intake: () => <legacy.SearchCorpusPage kind="ai" />,
      crawler: () => <legacy.SearchCorpusPage kind="zone" />,
      formd: () => <legacy.FormDPage />,
      claude: () => <legacy.ClaudeQueuePage />,
      landscape: () => <legacy.CompetitiveLandscapePage />,
      health: () => <legacy.HealthPage />,
    }[section]?.() ?? <Empty title="Page not found"><a className="link-button" href="#">Back to weekly deal flow</a></Empty>;
  }

  return (
    <legacy.AdminContext.Provider value={{ admin, requestLogin }}>
      {/* Mounted on every page: it only polls for admins, and a page change must not reset what it has seen. */}
      <legacy.ClaudeNotifier />
      <header className="site-header">
        <div className="site-header-inner">
          <Brand branding={branding} />
          <GlobalSearch enabled={authed} />
          <div className="site-header-actions">
            {canSeeOperations && operationsPage && <ApiStatus />}
            {canSeeOperations && <MoreMenu section={section} />}
            <UserMenu session={session.data} admin={admin} onAdminLogin={requestLogin} onChanged={refresh} />
          </div>
        </div>
      </header>
      <nav className="top-nav" aria-label="Sections">
        <div className="top-nav-inner">
          {PRIMARY.map(([id, text]) => (
            <a key={id || "overview"} href={`#${id}`} className={`nav-pill${primary === id ? " active" : ""}`} aria-current={primary === id ? "page" : undefined}>{text}</a>
          ))}
          {workspace?.settings?.blind_review && <><span className="nav-spacer" /><span className="badge warn" title="Scores stay hidden in reviews until you submit">Blind review on</span></>}
        </div>
      </nav>
      <main className="content">
        {group && (!group.admin || canSeeOperations) && <GroupTabs group={group} section={section} />}
        {canSeeOperations && PIPELINE_ROUTES.has(section) && <legacy.GlobalWorkerControls />}
        <ErrorBoundary resetKey={location.hash}>{page}</ErrorBoundary>
      </main>
      {adminModal && <AdminLoginModal onClose={() => setAdminModal(false)} onDone={() => { setAdminModal(false); setAdmin(true); refresh(); }} />}
    </legacy.AdminContext.Provider>
  );
}
