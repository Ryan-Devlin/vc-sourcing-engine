"""Website intelligence: safe fetching, team-page discovery, founder extraction.

Pipeline for one company:

1. ``SafeFetcher`` fetches the homepage (SSRF-guarded, IP-pinned, size- and
   time-bounded, robots.txt respected).
2. ``select_pages`` ranks internal links and sitemap entries toward
   about/team/founders/leadership/careers/press pages.
3. ``extract_people`` reads JSON-LD ``Person`` objects, team cards and
   LinkedIn links. A LinkedIn URL is attached to a person only when it is
   *structurally* associated with them (same card, or the person's JSON-LD
   ``sameAs``). A slug that merely resembles a name on the same page is kept
   as an unconfirmed candidate, never attached.
4. ``classify_role`` maps a title to a relationship type, preserving
   ``unknown`` when it cannot tell. Section context ("Advisors",
   "Investors") is honoured unless the title itself says founder.
5. ``deep_crawl_company`` persists snapshots, extractions, people and
   relationships, and records website domain events.

Everything is deterministic. Browser rendering is not bundled; pages that
look client-rendered are flagged ``needs_browser_render`` rather than guessed.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import random
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from . import entities, settings
from .classify import classify_text
from .normalize import (
    classify_linkedin, looks_like_person_name, normalize_domain, normalize_host, normalize_url,
    slug_matches_name,
)
from .util import age_days, content_hash, dumps, eastern_today, loads, new_id, stable_id, utc_now

USER_AGENT = os.getenv("INTEL_CRAWLER_USER_AGENT", "SourcingIntelligenceBot/1.0 (+venture research; respects robots.txt)")
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5


# ------------------------------------------------------------------ fetching

@dataclass
class FetchResult:
    url: str
    final_url: str = ""
    status: int = 0
    content_type: str = ""
    text: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and bool(self.text) and not self.error


class Fetcher(Protocol):
    delay_seconds: float

    def fetch(self, url: str) -> FetchResult: ...


class UnsafeURLError(ValueError):
    pass


_FETCHER_OVERRIDE: dict[str, Fetcher] = {}


def set_fetcher_override(fetcher: Fetcher | None) -> None:
    """Test/demo hook: crawls started by jobs use this fetcher."""
    _FETCHER_OVERRIDE.clear()
    if fetcher is not None:
        _FETCHER_OVERRIDE["fetcher"] = fetcher


def _public_addresses(host: str, port: int) -> list[str]:
    """Resolve ``host`` and require every address to be globally routable."""
    try:
        literal = ipaddress.ip_address(host)
        candidates = [str(literal)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeURLError(f"DNS resolution failed for {host}: {exc}") from exc
        candidates = list(dict.fromkeys(info[4][0] for info in infos))
    if not candidates:
        raise UnsafeURLError(f"No addresses for {host}")
    for address in candidates:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                or ip.is_link_local or ip.is_private or ip.is_unspecified):
            # One private answer is enough to refuse: a resolver returning a
            # mix is exactly how DNS-rebinding attacks are staged.
            raise UnsafeURLError(f"{host} resolves to non-public address {address}")
    return candidates


def validate_url(url: str) -> tuple[str, int, str]:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise UnsafeURLError(f"Scheme not allowed: {parts.scheme}")
    if parts.username or parts.password:
        raise UnsafeURLError("Credentials in URL are not allowed")
    host = (parts.hostname or "").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        raise UnsafeURLError(f"Host not allowed: {host}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in {80, 443}:
        raise UnsafeURLError(f"Port not allowed: {port}")
    addresses = _public_addresses(host, port)
    return host, port, addresses[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        # Certificate is still verified against the hostname via SNI.
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class SafeFetcher:
    """HTTP(S) GET that cannot be steered at internal networks.

    Every hop — the original URL and each redirect — is validated: scheme and
    port allow-list, no credentials, no local hostnames, and every resolved
    address must be public. The connection is then made to the validated IP
    (not re-resolved), so a DNS answer cannot change between check and use.
    """

    def __init__(self, *, timeout: float = 12.0, max_bytes: int = MAX_BYTES, delay_seconds: float = 1.0,
                 extra_content_types: tuple[str, ...] = (), https_only: bool = False):
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.delay_seconds = delay_seconds
        self.extra_content_types = extra_content_types
        self.https_only = https_only

    def fetch(self, url: str, *, allowed: Callable[[str], bool] | None = None) -> FetchResult:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            try:
                if self.https_only and urlsplit(current).scheme != "https":
                    raise UnsafeURLError("Discovery feeds require HTTPS")
                host, port, ip = validate_url(current)
            except UnsafeURLError as exc:
                return FetchResult(url=url, final_url=current, error=f"unsafe_url: {exc}")
            if allowed is not None and not allowed(current):
                return FetchResult(url=url, final_url=current, error="robots_disallowed")
            parts = urlsplit(current)
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            conn_cls = _PinnedHTTPSConnection if parts.scheme == "https" else _PinnedHTTPConnection
            conn = conn_cls(host, port, ip, self.timeout)
            try:
                conn.request("GET", path, headers={
                    "Host": host if port in (80, 443) else f"{host}:{port}",
                    "User-Agent": USER_AGENT,
                    "Accept": ",".join((*self.extra_content_types,
                                       "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.5")),
                    "Accept-Encoding": "identity",
                })
                response = conn.getresponse()
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location") or ""
                    response.read(0)
                    if not location:
                        return FetchResult(url=url, final_url=current, status=response.status, error="redirect_without_location")
                    current = urljoin(current, location)
                    continue
                content_type = (response.getheader("Content-Type") or "").lower()
                body = response.read(self.max_bytes + 1)
                if len(body) > self.max_bytes:
                    return FetchResult(url=url, final_url=current, status=response.status, content_type=content_type, error="too_large")
                if not (any(kind in content_type for kind in ("html", "xml", "text/plain"))
                        or content_type.split(";", 1)[0].strip() in self.extra_content_types):
                    return FetchResult(url=url, final_url=current, status=response.status, content_type=content_type, error="non_html")
                charset = "utf-8"
                match = re.search(r"charset=([\w\-]+)", content_type)
                if match:
                    charset = match.group(1)
                try:
                    text = body.decode(charset, errors="replace")
                except LookupError:
                    text = body.decode("utf-8", errors="replace")
                return FetchResult(url=url, final_url=current, status=response.status, content_type=content_type, text=text)
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                return FetchResult(url=url, final_url=current, error=f"{type(exc).__name__}: {exc}"[:300])
            finally:
                conn.close()
        return FetchResult(url=url, final_url=current, error="too_many_redirects")


class RobotsPolicy:
    def __init__(self, fetcher: Fetcher, enabled: bool = True):
        self.fetcher = fetcher
        self.enabled = enabled
        self._cache: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        if not self.enabled:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._cache:
            result = self.fetcher.fetch(f"{origin}/robots.txt")
            if result.status == 200 and result.text:
                parser = RobotFileParser()
                parser.parse(result.text.splitlines())
                self._cache[origin] = parser
            else:
                self._cache[origin] = None  # no robots.txt: allowed
        parser = self._cache[origin]
        return True if parser is None else parser.can_fetch(USER_AGENT, url)


# ------------------------------------------------------------ page selection

PAGE_KINDS: list[tuple[str, tuple[str, ...], int]] = [
    ("founders", ("founder", "founders", "founding-team"), 100),
    ("team", ("team", "our-team", "people", "who-we-are", "meet-the-team", "the-team"), 95),
    ("leadership", ("leadership", "management", "executives", "board"), 90),
    ("about", ("about", "about-us", "company", "our-story", "story", "mission"), 80),
    ("careers", ("careers", "jobs", "join", "join-us", "hiring", "work-with-us"), 60),
    ("press", ("press", "news", "newsroom", "media", "announcements"), 50),
    ("research", ("research", "papers", "publications", "science", "technology"), 45),
    ("blog", ("blog", "insights", "posts"), 30),
    ("contact", ("contact", "contact-us"), 25),
]


def page_kind(url: str) -> str:
    path = urlsplit(url).path.lower().strip("/")
    if not path:
        return "home"
    segments = re.split(r"[/_.]", path)
    for kind, keywords, _ in PAGE_KINDS:
        if any(seg in keywords for seg in segments) or any(path.startswith(k) for k in keywords):
            return kind
    return "other"


def _kind_rank(kind: str) -> int:
    for name, _, rank in PAGE_KINDS:
        if name == kind:
            return rank
    return 0


def internal_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """(absolute URL, anchor text) for same-site links."""
    soup = BeautifulSoup(html, "html.parser")
    site = normalize_domain(base_url)
    found: list[tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        absolute = normalize_url(urljoin(base_url, href))
        if not absolute or normalize_domain(absolute) != site:
            continue
        found.append((absolute, " ".join(anchor.get_text(" ").split())[:80]))
    return list(dict.fromkeys(found))


def sitemap_urls(xml: str, site: str, limit: int = 300) -> list[str]:
    urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml or "", flags=re.IGNORECASE)
    result = []
    for url in urls[:5000]:
        clean = normalize_url(url)
        if clean and normalize_domain(clean) == site:
            result.append(clean)
        if len(result) >= limit:
            break
    return result


def select_pages(home_url: str, home_html: str, sitemap: list[str] | None = None, *, max_pages: int = 8) -> list[str]:
    candidates: dict[str, int] = {}
    for url, text in internal_links(home_html, home_url):
        kind = page_kind(url)
        text_kind = page_kind("https://x/" + re.sub(r"\s+", "-", text.lower()))
        rank = max(_kind_rank(kind), _kind_rank(text_kind))
        if rank:
            candidates[url] = max(candidates.get(url, 0), rank)
    site = normalize_domain(home_url)
    for url in sitemap or []:
        if normalize_domain(url) != site:
            continue  # sitemaps can list other hosts; never crawl off-site
        rank = _kind_rank(page_kind(url))
        if rank:
            candidates[url] = max(candidates.get(url, 0), rank - 5)
    # Shallow paths first within a rank: /team beats /blog/2021/team-offsite.
    ordered = sorted(candidates.items(), key=lambda item: (-item[1], urlsplit(item[0]).path.count("/"), item[0]))
    home = normalize_url(home_url)
    return [url for url, _ in ordered if url != home][: max(0, max_pages - 1)]


# ----------------------------------------------------------------- extraction

ROLE_PATTERNS: list[tuple[str, str, float]] = [
    ("co_founder", r"\bco[\s\-]?founder\b|\bcofounder\b|\bfounding (?:partner|member)\b", 0.92),
    ("founder", r"\bfounder\b", 0.9),
    ("ceo", r"\bchief executive\b|\bceo\b", 0.85),
    ("cto", r"\bchief technology\b|\bcto\b", 0.85),
    ("board_member", r"\bboard (?:member|director)\b|\bchair(?:man|woman|person)?\b|\bboard of directors\b", 0.75),
    ("advisor", r"\badvis[oe]r\b|\badvisory\b", 0.8),
    ("investor", r"\binvestor\b|\bangel\b|\bgeneral partner\b|\bventure partner\b", 0.7),
    ("executive", r"\bchief [a-z]+ officer\b|\bc[a-z]{1,2}o\b|\bpresident\b|\bvp\b|\bvice president\b|\bhead of\b|\bdirector\b|\bgeneral manager\b|\bmanaging director\b", 0.7),
    ("employee", r"\bengineer\b|\bscientist\b|\bdesigner\b|\bdeveloper\b|\bmanager\b|\banalyst\b|\bresearcher\b|\bassociate\b|\blead\b|\bspecialist\b|\bintern\b|\barchitect\b|\brecruiter\b", 0.6),
]
SECTION_ROLES = {
    "advisor": r"\badvis[oe]rs?\b|\badvisory board\b",
    "investor": r"\binvestors?\b|\bbacked by\b",
    "board_member": r"\bboard of directors\b|\bour board\b",
}


# Pages where a startup lists its own people. Elsewhere (the homepage, blog,
# customer stories, press) names next to "CEO" are mostly someone else's:
# testimonials, investors, authors.
LEADERSHIP_PAGE_KINDS = {"founders", "team", "leadership", "about"}
_LEADER_ROLES = {"founder", "co_founder", "ceo", "cto", "executive", "board_member"}
# Sections that list other companies' people.
_EXTERNAL_SECTION = re.compile(
    r"\btestimonials?\b|\bwhat (?:people|our (?:customers|clients|users)|they|founders|teams) (?:are )?say"
    r"|\bloved by\b|\btrusted by\b|\bcustomers?\b|\bclients?\b|\bcase stud|\bwall of love\b|\breviews?\b"
    r"|\bin the (?:news|press)\b|\bpress\b|\bpartners\b|\bcommunity\b|\bspeakers?\b",
    re.I,
)
# "CEO at Vercel", "Founder of Gumroad", "CTO @ Acme", "CEO, Figma".
_AFFILIATION = re.compile(
    r"(?:\bat\b|@|\bof\b|,|\|)\s*([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,3})")
_ROLE_WORD = re.compile(r"^(?:co-?founder|founder|ceo|cto|coo|cfo|cmo|cpo|chief|president|head|vp|vice|director|"
                        r"lead|principal|senior|staff|managing|general|board|chair|partner|the|our|and)\b", re.I)


def site_keys(url: str, *names: str) -> set[str]:
    """Normalised names this site goes by: its domain stem plus any given names."""
    host = urlsplit(url if "//" in url else f"https://{url}").hostname or ""
    parts = [p for p in host.lower().split(".") if p and p != "www"]
    keys = {parts[-2]} if len(parts) >= 2 else set(parts)
    for name in names:
        key = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
        if len(key) >= 3:
            keys.add(key)
    return {k for k in keys if len(k) >= 2}


def external_affiliation(text: str, keys: set[str]) -> str:
    """The other organisation a role belongs to ("CEO at Vercel" -> "Vercel"), or ""."""
    if not keys:
        return ""
    for match in _AFFILIATION.finditer(str(text or "")):
        org = match.group(1).strip(" .,-")
        if not org or _ROLE_WORD.match(org):
            continue
        org_key = re.sub(r"[^a-z0-9]", "", org.lower())
        if len(org_key) < 2:
            continue
        if any(key in org_key or (len(org_key) >= 3 and org_key in key) for key in keys):
            return ""
        return org
    return ""


def classify_role(title: str, section: str = "", keys: set[str] | None = None) -> tuple[str, float]:
    """Relationship type and confidence from a title (and section heading).

    Combined titles take the strongest founder/executive reading:
    "Co-founder & CEO" is a co-founder. Unknown stays unknown. Under an
    advisors or investors heading the section decides: "Founder of Acme" there
    is an advisor who founded a different company. A leadership title tied to
    another organisation ("CEO at Vercel") is ``external``, not this
    company's leader.
    """
    text = " ".join(str(title or "").lower().split())
    section_role = _section_role(section)
    if section_role in {"advisor", "investor"}:
        return section_role, 0.65
    for role, pattern, confidence in ROLE_PATTERNS:
        if text and re.search(pattern, text):
            if role in _LEADER_ROLES and keys and external_affiliation(title, keys):
                return "external", 0.3
            if role in {"co_founder", "founder"}:
                return role, confidence
            if section_role and role in {"executive", "employee"}:
                return section_role, 0.65
            return role, confidence
    if section_role:
        return section_role, 0.6
    return "unknown", 0.2


def _section_role(section: str) -> str:
    text = str(section or "").lower()
    for role, pattern in SECTION_ROLES.items():
        if re.search(pattern, text):
            return role
    return ""


@dataclass
class ExtractedPerson:
    full_name: str
    title: str = ""
    role: str = "unknown"
    role_confidence: float = 0.2
    linkedin_url: str = ""
    linkedin_association: str = ""  # structural | jsonld | candidate_slug_match | ""
    bio: str = ""
    source_url: str = ""
    method: str = ""
    evidence: str = ""
    confidence: float = 0.5
    other_links: list[str] = field(default_factory=list)


@dataclass
class PageExtraction:
    url: str
    kind: str
    title: str = ""
    description: str = ""
    text: str = ""
    jsonld: list[dict] = field(default_factory=list)
    og: dict[str, str] = field(default_factory=dict)
    people: list[ExtractedPerson] = field(default_factory=list)
    company_linkedin: str = ""
    orphan_profiles: list[str] = field(default_factory=list)
    needs_render: bool = False


def _jsonld_blocks(soup: BeautifulSoup) -> list[dict]:
    blocks: list[dict] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                blocks.append(item)
                if isinstance(item.get("@graph"), list):
                    stack.extend(item["@graph"])
            elif isinstance(item, list):
                stack.extend(item)
    return blocks[:50]


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _types(item: dict) -> set[str]:
    return {str(t).lower() for t in _as_list(item.get("@type"))}


def _people_from_jsonld(blocks: list[dict], url: str, keys: set[str] | None = None) -> list[ExtractedPerson]:
    people: list[ExtractedPerson] = []

    def add(person: dict, implied_role: str = "") -> None:
        name = " ".join(str(person.get("name", "")).split())
        if not looks_like_person_name(name):
            return
        title = str(person.get("jobTitle", "") or implied_role)
        role, conf = classify_role(title, keys=keys)
        if implied_role == "founder" and role not in {"founder", "co_founder"}:
            role, conf = "founder", 0.9
        linkedin = ""
        for same in _as_list(person.get("sameAs")) + _as_list(person.get("url")):
            link = classify_linkedin(str(same))
            if link.is_person:
                linkedin = link.canonical_url
                break
        people.append(ExtractedPerson(
            full_name=name, title=title, role=role, role_confidence=conf, linkedin_url=linkedin,
            linkedin_association="jsonld" if linkedin else "", bio=str(person.get("description", ""))[:600],
            source_url=url, method="jsonld", evidence=f"JSON-LD Person: {name}", confidence=0.85,
        ))

    for block in blocks:
        types = _types(block)
        if "person" in types:
            add(block)
        if types & {"organization", "corporation", "localbusiness", "softwareapplication"}:
            org = " ".join(str(block.get("name") or "").split())
            if keys and org and external_affiliation(f"at {org}", keys):
                continue  # structured data about a different organisation
            for founder in _as_list(block.get("founder")) + _as_list(block.get("founders")):
                if isinstance(founder, dict):
                    add(founder, implied_role="founder")
            for employee in _as_list(block.get("employee")) + _as_list(block.get("employees")):
                if isinstance(employee, dict):
                    add(employee)
    return people


_NAME_CLASS = re.compile(r"name|title|heading", re.I)
_ROLE_CLASS = re.compile(r"role|position|job|title|subtitle|designation", re.I)
_CARD_CLASS = re.compile(r"team|member|person|people|founder|leader|staff|bio|profile|card|exec", re.I)


def _nearest_heading(node) -> str:
    for previous in node.find_all_previous(["h1", "h2", "h3"], limit=1):
        return " ".join(previous.get_text(" ").split())[:120]
    return ""


def _card_for(node, max_depth: int = 5):
    """Smallest ancestor that looks like one person's card."""
    current = node
    name_only = None
    for _ in range(max_depth):
        current = current.parent
        if current is None or current.name in {"body", "html", "main"}:
            break
        text = " ".join(current.get_text(" ").split())
        if 3 <= len(text) <= 700:
            linkedin_count = sum(
                1 for a in current.find_all("a", href=True) if classify_linkedin(a["href"]).is_person
            )
            if linkedin_count > 1:
                # Climbed into a container holding several people: stop.
                break
            name = _person_name_in(current)
            if name and text != name:
                return current
            if name and name_only is None:
                name_only = current
    return name_only


def _person_name_in(card) -> str:
    candidates = []
    for tag in card.find_all(["h2", "h3", "h4", "h5", "h6", "strong", "b", "p", "span", "div", "a"], limit=40):
        if tag.name == "a" and not classify_linkedin(tag.get("href", "")).is_person:
            continue
        if tag.find(["h2", "h3", "h4", "h5", "div", "p"]) and tag.name in {"div", "p"}:
            continue
        text = " ".join(tag.get_text(" ").split())
        if looks_like_person_name(text):
            weight = 4 if tag.name == "a" else 3 if tag.name.startswith("h") else 2 if _NAME_CLASS.search(" ".join(tag.get("class", []))) else 1
            candidates.append((weight, text))
    if not candidates:
        img = card.find("img", alt=True)
        if img and looks_like_person_name(img["alt"]):
            return " ".join(img["alt"].split())
        return ""
    return max(candidates, key=lambda c: c[0])[1]


def _title_in(card, name: str) -> str:
    for tag in card.find_all(True, class_=_ROLE_CLASS):
        text = " ".join(tag.get_text(" ").split())
        if text and text != name and len(text) <= 120:
            return text
    texts = [t for t in (" ".join(s.split()) for s in card.stripped_strings) if t and t != name]
    for text in texts[:4]:
        if len(text) <= 100 and classify_role(text)[0] != "unknown":
            return text
    return texts[0][:100] if texts and len(texts[0]) <= 60 else ""


def _bio_in(card, name: str, title: str) -> str:
    texts = [t for t in (" ".join(s.split()) for s in card.stripped_strings) if t not in {name, title}]
    long = [t for t in texts if len(t) > 60]
    return long[0][:600] if long else ""


def _people_from_cards(soup: BeautifulSoup, url: str,
                       keys: set[str] | None = None) -> tuple[list[ExtractedPerson], list[str]]:
    people: dict[str, ExtractedPerson] = {}
    linked_profiles: set[str] = set()
    all_profiles: list[str] = []
    for anchor in soup.find_all("a", href=True):
        link = classify_linkedin(anchor["href"])
        if not link.is_person:
            continue
        all_profiles.append(link.canonical_url)
        card = _card_for(anchor)
        if card is None:
            continue
        name = _person_name_in(card)
        if not name:
            continue
        title = _title_in(card, name)
        section = _nearest_heading(card)
        if _EXTERNAL_SECTION.search(section) and not _section_role(section):
            continue  # a testimonial or customer quote, with its LinkedIn link
        role, conf = classify_role(title, section, keys)
        key = name.lower()
        people[key] = ExtractedPerson(
            full_name=name, title=title, role=role, role_confidence=conf, linkedin_url=link.canonical_url,
            linkedin_association="structural", bio=_bio_in(card, name, title), source_url=url,
            method="team_card_linkedin", evidence=" ".join(card.get_text(" ").split())[:300], confidence=0.8,
        )
        linked_profiles.add(link.canonical_url)
    # Cards without a LinkedIn link: still people, kept for later resolution.
    for card in soup.find_all(True, class_=_CARD_CLASS):
        text = " ".join(card.get_text(" ").split())
        if not (5 <= len(text) <= 500):
            continue
        name = _person_name_in(card)
        if not name or name.lower() in people:
            continue
        title = _title_in(card, name)
        if not title:
            continue
        section = _nearest_heading(card)
        if _EXTERNAL_SECTION.search(section) and not _section_role(section):
            continue
        role, conf = classify_role(title, section, keys)
        people[name.lower()] = ExtractedPerson(
            full_name=name, title=title, role=role, role_confidence=conf, bio=_bio_in(card, name, title),
            source_url=url, method="team_card", evidence=text[:300], confidence=0.65,
        )
    orphans = [p for p in dict.fromkeys(all_profiles) if p not in linked_profiles]
    return list(people.values()), orphans


# Case-sensitive for the name (capitalised words only), case-insensitive for
# the title. A global IGNORECASE let "[A-Z]" match link text such as "in" and
# produced people named "in Priya Raman".
# The name and title must read as a sentence ("Jane Doe, co-founder" or
# "Jane Doe is our founder"): page text is flattened, so "Jane Doe Founder"
# is usually two adjacent card fields, often from a testimonial.
_INLINE_FOUNDER = re.compile(
    r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z'\-]+){1,3})(?:,\s+|\s+(?i:is)\s+)(?i:our\s+|the\s+)?"
    r"((?i:(?:co-?founder|founder)(?:\s+(?:and|&)\s+(?:ceo|cto|chief [a-z]+ officer))?|ceo(?:\s+and\s+co-?founder)?))\b",
)


def _people_from_prose(text: str, url: str, keys: set[str] | None = None) -> list[ExtractedPerson]:
    """'Jane Doe, co-founder and CEO' style mentions in about-page prose.

    "Jane Doe, founder of Gumroad" -- a quote from another company's founder --
    is skipped.
    """
    people = []
    for match in _INLINE_FOUNDER.finditer(text[:20000]):
        name, title = match.group(1).strip(), match.group(2).strip()
        if not looks_like_person_name(name):
            continue
        if keys and external_affiliation(text[match.start(2):match.end() + 60], keys):
            continue
        role, conf = classify_role(title)
        start = max(0, match.start() - 60)
        people.append(ExtractedPerson(
            full_name=name, title=title, role=role, role_confidence=conf * 0.9, source_url=url,
            method="prose", evidence=text[start:match.end() + 60], confidence=0.55,
        ))
    return people


def looks_client_rendered(soup: BeautifulSoup, text: str) -> bool:
    scripts = len(soup.find_all("script"))
    root = soup.find(id=re.compile(r"^(root|app|__next|__nuxt)$"))
    return len(text.split()) < 40 and (scripts >= 3 or root is not None)


def extract_page(html: str, url: str) -> PageExtraction:
    soup = BeautifulSoup(html or "", "html.parser")
    jsonld = _jsonld_blocks(soup)
    og = {}
    for meta in soup.find_all("meta"):
        prop = (meta.get("property") or meta.get("name") or "").lower()
        if prop.startswith(("og:", "twitter:")) or prop in {"description", "author"}:
            og[prop] = (meta.get("content") or "")[:500]
    title = " ".join((soup.title.get_text(" ") if soup.title else "").split())[:300]
    company_linkedin = ""
    for anchor in soup.find_all("a", href=True):
        link = classify_linkedin(anchor["href"])
        if link.kind == "company" and link.canonical_url:
            company_linkedin = link.canonical_url
            break
    keys = site_keys(url, og.get("og:site_name", ""))
    kind = page_kind(url)
    card_people, orphans = _people_from_cards(soup, url, keys)
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ").split())

    def belongs(person: ExtractedPerson) -> bool:
        # Leadership pages list the startup's own people. The site's own
        # structured data is trusted anywhere. On the homepage only a plain
        # "Jane Doe, co-founder" sentence counts -- its cards are testimonials.
        if person.role == "external":
            return False
        if kind in LEADERSHIP_PAGE_KINDS or person.method == "jsonld":
            return True
        return kind == "home" and person.method == "prose" and person.role in {"founder", "co_founder"}

    people: dict[str, ExtractedPerson] = {}
    found = [*_people_from_prose(text, url, keys), *card_people, *_people_from_jsonld(jsonld, url, keys)]
    for person in (p for p in found if belongs(p)):
        key = person.full_name.lower()
        existing = people.get(key)
        if existing is None or person.confidence > existing.confidence:
            if existing and existing.linkedin_url and not person.linkedin_url:
                person.linkedin_url, person.linkedin_association = existing.linkedin_url, existing.linkedin_association
            if existing and not person.title:
                person.title, person.role, person.role_confidence = existing.title, existing.role, existing.role_confidence
            people[key] = person
        elif person.linkedin_url and not existing.linkedin_url:
            existing.linkedin_url, existing.linkedin_association = person.linkedin_url, person.linkedin_association
    # Orphan profile links: record a slug/name coincidence as a *candidate*
    # only. It is never attached to the person's identity automatically.
    for profile in orphans:
        slug = classify_linkedin(profile).slug
        matches = [p for p in people.values() if not p.linkedin_url and slug_matches_name(slug, p.full_name)]
        if len(matches) == 1:
            matches[0].other_links.append(profile)
            matches[0].linkedin_association = "candidate_slug_match"
    return PageExtraction(
        url=url, kind=page_kind(url), title=title,
        description=og.get("og:description") or og.get("description", ""), text=text[:20000], jsonld=jsonld,
        og=og, people=list(people.values()), company_linkedin=company_linkedin, orphan_profiles=orphans,
        needs_render=looks_client_rendered(BeautifulSoup(html or "", "html.parser"), text),
    )


# ---------------------------------------------------------------- persistence

SNAPSHOTS_PER_URL = 2  # current + previous, enough to detect a meaningful change
_USEFUL_JSONLD = {"person", "organization", "corporation", "localbusiness", "softwareapplication", "product", "website"}


def store_snapshot(conn, *, company_id: str, domain: str, page: "PageExtraction", status: int, crawl_id: str) -> None:
    """Store a page snapshot compactly and keep only the last two per URL.

    Unchanged pages are not re-stored (content hash). JSON-LD is kept only
    for entity types we read; full page text is never stored (a 2 KB excerpt
    is enough for evidence and change detection)."""
    digest = content_hash(page.text)
    jsonld = [b for b in page.jsonld if _types(b) & _USEFUL_JSONLD][:10]
    og = {k: v for k, v in page.og.items() if k in {"og:title", "og:description", "og:site_name", "description"}}
    cursor = conn.execute(
        "INSERT INTO website_snapshots(snapshot_id,company_id,domain,url,page_kind,http_status,content_hash,title,"
        "description,text_excerpt,jsonld_json,og_json,crawl_id,fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(url,content_hash) DO UPDATE SET fetched_at=excluded.fetched_at, crawl_id=excluded.crawl_id",
        (stable_id("ws", page.url, digest), company_id, domain, page.url, page.kind, status, digest, page.title[:300],
         page.description[:600], page.text[:2000], dumps(jsonld)[:8000] if jsonld else "[]", dumps(og), crawl_id, utc_now()),
    )
    older = conn.execute(
        "SELECT snapshot_id FROM website_snapshots WHERE url=? ORDER BY fetched_at DESC", (page.url,)
    ).fetchall()[SNAPSHOTS_PER_URL:]
    for row in older:
        conn.execute("DELETE FROM website_snapshots WHERE snapshot_id=?", (row["snapshot_id"],))


def _fresh_crawler_evidence(domain: str, max_age_hours: float):
    from filter import load_crawler_fetches

    cached = load_crawler_fetches([domain]).get(domain)
    if not cached or cached.error or not cached.text or normalize_domain(cached.url) != domain:
        return None
    age = age_days(cached.crawled_at)
    if age is not None and age * 24 <= max_age_hours and 200 <= (cached.status or 0) < 300:
        return cached
    return None


def deep_crawl_company(conn, company_id: str, *, fetcher: Fetcher | None = None, reason: str = "threshold",
                       priority: float = 0.0, max_pages: int | None = None,
                       release_before_fetch: bool = False) -> dict[str, Any]:
    """Crawl one company and persist its evidence in a single write phase.

    Queue handlers can end their read transaction before network I/O. Direct
    callers retain control over any transaction they already have open.
    """
    config = settings.get(conn, "deep_crawl")
    company = entities.get_company(conn, company_id)
    if not company:
        raise ValueError("Company not found")
    if company["status"] != "active":
        return {"status": "skipped", "reason": "inactive_company"}
    domain = company["primary_domain"]
    if not domain:
        return {"status": "skipped", "reason": "no_domain"}
    fetcher = fetcher or _FETCHER_OVERRIDE.get("fetcher") or SafeFetcher(delay_seconds=float(config["delay_seconds"]))
    robots = RobotsPolicy(fetcher, enabled=bool(config["respect_robots"]))
    max_pages = int(max_pages or config["max_pages"])
    crawl_id = new_id("crawl")
    started = utc_now()
    if release_before_fetch:
        conn.commit()
    home_url = f"https://{domain}/"
    sitemap_cache: dict[str, list[str]] = {}
    attempted: dict[str, tuple[PageExtraction, int] | None] = {}
    nested_team_pages: dict[str, list[str]] = {}
    team_kinds = {"founders", "team", "leadership", "about"}

    def fetch_public(url):
        if isinstance(fetcher, SafeFetcher):
            return fetcher.fetch(url, allowed=robots.allowed if robots.enabled else None)
        if not robots.allowed(url):
            return FetchResult(url=url, final_url=url, error="robots_disallowed")
        return fetcher.fetch(url)

    def read_sitemap(url):
        host = normalize_host(url)
        if host not in sitemap_cache:
            response = fetch_public(f"https://{host}/sitemap.xml")
            sitemap_cache[host] = sitemap_urls(response.text, normalize_domain(url)) if response.ok else []
        return sitemap_cache[host]

    def read_page(url):
        if url not in attempted:
            attempted[url] = None
            result = fetch_public(url)
            delay = getattr(fetcher, "delay_seconds", 0)
            if delay and result.error != "robots_disallowed":
                time.sleep(float(delay))
            if result.ok:
                page_url = result.final_url or url
                page = extract_page(result.text, page_url)
                attempted[url] = (page, result.status)
                if page.kind in team_kinds and normalize_domain(page_url) == normalize_domain(url):
                    nested_team_pages[url] = [
                        child for child in select_pages(page_url, result.text, max_pages=max_pages)
                        if page_kind(child) in team_kinds
                    ]
        return attempted[url]

    def followups(candidates, *, probed=""):
        """Prefer team links from fetched pages within the original request budget."""
        pending = [(url, True) for url in candidates if url != probed]
        pending[:0] = [(url, False) for url in nested_team_pages.get(probed, ())]
        seen = {probed, normalize_url(home_url)}
        if home and home.final_url:
            seen.add(normalize_url(home.final_url))
        while pending:
            url, expand = pending.pop(0)
            if url in seen or (url not in attempted and len(attempted) >= max_pages - 1):
                continue
            seen.add(url)
            page = read_page(url)
            if page:
                yield page
                if expand:
                    pending[:0] = [(child, False) for child in nested_team_pages.get(url, ())]

    home = None
    failure = ""
    final_domain = ""
    pages: list[tuple[PageExtraction, int]] = []
    cache_age = float(config["source_cache_max_age_hours"])
    cached = (_fresh_crawler_evidence(domain, cache_age)
              if reason != "manual" and max_pages > 1 and cache_age > 0 else None)
    if cached:
        # The legacy cache holds derived text, so use the sitemap to find an
        # authoritative team page. A slim or empty team page leaves the full
        # homepage path available, including links that the sitemap omitted.
        candidates = select_pages(home_url, "", read_sitemap(home_url), max_pages=max_pages)
        team = next((url for url in candidates if page_kind(url) in team_kinds), "")
        probe = read_page(team) if team else None
        if probe and any(p.role in {"founder", "co_founder", "ceo", "cto"} and p.linkedin_url
                         and p.linkedin_association in {"structural", "jsonld"} for p in probe[0].people):
            pages.append(probe)
            pages.extend(followups(candidates, probed=team))
        else:
            cached = None

    if not cached:
        home = fetch_public(home_url)
        if not home.ok and home.error != "robots_disallowed":
            home = fetch_public(f"https://www.{domain}/")
        if not home.ok:
            failure = home.error or f"http_{home.status}"
        else:
            final_url = home.final_url or home_url
            final_domain = normalize_domain(final_url)
            home_page = extract_page(home.text, final_url)
            home_page.kind = "home"
            pages.append((home_page, home.status))
            if max_pages > 1:
                candidates = select_pages(final_url, home.text, read_sitemap(final_url), max_pages=max_pages)
                pages.extend(followups(candidates))

    # The conditional insert also opens SQLite's write phase. On Postgres
    # lock the company against a concurrent domain change or merge until
    # all collected evidence has been applied.
    from .db import is_postgres

    lock = " FOR UPDATE" if is_postgres(conn) else ""
    stored = conn.execute(
        "INSERT INTO website_crawls(crawl_id,company_id,domain,reason,priority,status,started_at,created_at) "
        "SELECT ?,company_id,primary_domain,?,?,?,?,? FROM companies "
        f"WHERE company_id=? AND status='active' AND primary_domain=?{lock}",
        (crawl_id, reason, float(priority), "running", started, started, company_id, domain),
    )
    if not stored.rowcount:
        return {"status": "skipped", "reason": "company_changed_during_fetch"}
    if failure:
        conn.execute("UPDATE website_crawls SET status='failed', error=?, finished_at=? WHERE crawl_id=?",
                     (failure[:300], utc_now(), crawl_id))
        return {"crawl_id": crawl_id, "status": "failed", "error": failure}
    if final_domain and final_domain != domain:
        conn.execute("UPDATE domains SET redirects_to=?, updated_at=? WHERE domain=?", (final_domain, utc_now(), domain))
        entities.ensure_domain(conn, final_domain, company_id=company_id)

    extractions = [page for page, _ in pages]
    fetched = len(extractions)
    previous_home = conn.execute(
        "SELECT content_hash FROM website_snapshots WHERE company_id=? AND page_kind='home' ORDER BY fetched_at DESC LIMIT 1",
        (company_id,),
    ).fetchone()
    for page, http_status in pages:
        store_snapshot(conn, company_id=company_id, domain=domain, page=page, status=http_status, crawl_id=crawl_id)

    people_found = 0
    linkedin_found = 0
    linked_people: list[str] = []
    for page in extractions:
        for person in page.people:
            if person.role == "unknown" and not person.linkedin_url and not person.bio:
                # A bare name with no role, link or bio is usually page text
                # ("Live Usage", a product name), and is not worth a record.
                continue
            people_found += 1
            identifiers = {}
            if person.linkedin_url and person.linkedin_association in {"structural", "jsonld"}:
                identifiers["linkedin"] = person.linkedin_url
                linkedin_found += 1
            person_id, _ = entities.upsert_person(
                conn, full_name=person.full_name, identifiers=identifiers, company_id=company_id,
                fields={"biography": person.bio}, actor="website_crawler",
            )
            entities.link_person_company(
                conn, company_id=company_id, person_id=person_id, relationship_type=person.role,
                title=person.title, source_url=person.source_url,
                confidence=round(person.role_confidence * person.confidence, 3), verification="extracted",
                evidence=[{"source_url": person.source_url, "method": person.method, "excerpt": person.evidence[:300],
                           "crawl_id": crawl_id}],
            )
            # One row per (company, person, page): a re-crawl refreshes it
            # rather than appending an identical copy.
            now = utc_now()
            conn.execute(
                "INSERT INTO person_extractions(extraction_id,crawl_id,company_id,person_id,full_name,title,role,"
                "role_confidence,linkedin_url,linkedin_kind,linkedin_association,bio,source_url,evidence,method,"
                "confidence,extracted_at,first_extracted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(extraction_id) DO UPDATE SET crawl_id=excluded.crawl_id, title=excluded.title, "
                "role=excluded.role, role_confidence=excluded.role_confidence, linkedin_url=excluded.linkedin_url, "
                "linkedin_kind=excluded.linkedin_kind, linkedin_association=excluded.linkedin_association, "
                "bio=excluded.bio, evidence=excluded.evidence, method=excluded.method, confidence=excluded.confidence, "
                "extracted_at=excluded.extracted_at",
                (stable_id("px", company_id, person_id, person.source_url), crawl_id, company_id, person_id,
                 person.full_name, person.title, person.role, person.role_confidence,
                 person.linkedin_url or (person.other_links[0] if person.other_links else ""),
                 "person" if (person.linkedin_url or person.other_links) else "", person.linkedin_association,
                 person.bio[:600], person.source_url, person.evidence[:400], person.method, person.confidence, now, now),
            )
            linked_people.append(person_id)

    # Company facts from the crawl: fill gaps only.
    combined_text = " ".join([cached.text[:15000] if cached else "", *(p.text for p in extractions)])[:30000]
    fields = classify_text(combined_text).as_fields()
    home_page = extractions[0] if home else None
    description = cached.description if cached else home_page.description
    if description:
        fields["description"] = description
    page_kinds = sorted({p.kind for p in extractions})
    fields.setdefault("facts", {})
    fields["facts"].update({"website_page_kinds": page_kinds, "website_last_crawl_id": crawl_id,
                            "needs_browser_render": any(p.needs_render for p in extractions),
                            "careers_page": "careers" in page_kinds})
    company_linkedin = next((p.company_linkedin for p in extractions if p.company_linkedin), "")
    entities.update_company_fields(conn, company_id, fields)
    if home_page:
        # The crawl's own home snapshot supersedes the excerpt copied in from
        # the screening bridge; keep one copy, not two.
        row = conn.execute("SELECT facts_json FROM companies WHERE company_id=?", (company_id,)).fetchone()
        facts = loads(row["facts_json"], {}) if row else {}
        if facts.pop("homepage_excerpt", None) is not None:
            conn.execute("UPDATE companies SET facts_json=? WHERE company_id=?", (dumps(facts), company_id))
    if company_linkedin:
        conn.execute(
            "INSERT INTO company_identifiers(scheme,value,company_id,source,created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(scheme,value) DO NOTHING",
            ("linkedin_company", company_linkedin, company_id, "website", utc_now()),
        )
    now = utc_now()
    entities.record_domain_event(conn, domain, "website_live", now, source_provider="website_crawler")
    if len(combined_text.split()) >= 150:
        entities.record_domain_event(conn, domain, "website_substantive", now, source_provider="website_crawler")
    if home_page and previous_home and previous_home["content_hash"] != content_hash(home_page.text):
        entities.record_domain_event(conn, domain, "website_meaningful_update", now, source_provider="website_crawler",
                                     evidence={"crawl_id": crawl_id})
    status = "needs_browser_render" if home_page and home_page.needs_render and not people_found else "succeeded"
    conn.execute(
        "UPDATE website_crawls SET status=?, pages_fetched=?, people_found=?, linkedin_found=?, finished_at=? WHERE crawl_id=?",
        (status, fetched, people_found, linkedin_found, utc_now(), crawl_id),
    )
    conn.execute("UPDATE companies SET last_enriched_at=? WHERE company_id=?", (utc_now(), company_id))
    return {
        "crawl_id": crawl_id, "status": status, "pages_fetched": fetched, "people_found": people_found,
        "linkedin_found": linkedin_found, "person_ids": list(dict.fromkeys(linked_people)), "page_kinds": page_kinds,
        "homepage_reused": bool(cached),
    }


# --------------------------------------------------------------- prioritising

_LATEST_CRAWL = (
    "LEFT JOIN website_crawls last ON last.crawl_id=("
    "SELECT w.crawl_id FROM website_crawls w WHERE w.company_id=c.company_id "
    "ORDER BY w.created_at DESC, w.crawl_id LIMIT 1) "
)
_CURRENT_MANDATE = (
    "FROM mandate_evaluations me JOIN mandates m ON m.mandate_id=me.mandate_id "
    "JOIN mandate_versions v ON v.mandate_id=m.mandate_id AND v.version=m.current_version "
    "WHERE me.entity_type='company' AND me.entity_id=c.company_id AND me.is_latest=1 "
    "AND m.active=1 AND m.archived=0 AND me.mandate_version_id=v.mandate_version_id"
)


def _crawl_inputs(conn, candidates_sql, params):
    return conn.execute(
        f"WITH candidates AS ({candidates_sql}) SELECT c.*, "
        f"(SELECT MAX(me.thesis_fit) {_CURRENT_MANDATE} AND me.eligibility<>'ineligible') AS max_fit, "
        f"(SELECT COUNT(*) {_CURRENT_MANDATE} "
        "AND me.eligibility IN ('eligible','needs_more_information')) AS mandate_matches, "
        "EXISTS (SELECT 1 FROM company_people cp WHERE cp.company_id=c.company_id) AS has_team, "
        "(SELECT COUNT(*) FROM collection_items ci WHERE ci.entity_type='company' AND ci.entity_id=c.company_id) + "
        "(SELECT COUNT(*) FROM investor_evaluations e WHERE e.entity_type='company' AND e.entity_id=c.company_id "
        "AND e.verdict IN ('strong_opportunity','worth_outreach','needs_research','monitor')) AS investor_interest "
        "FROM candidates c ORDER BY c.created_at DESC, c.company_id",
        params,
    ).fetchall()


def _calculate_crawl_priority(company, inputs, config):
    weights = config["weights"]
    facts = company.get("facts") or loads(company.get("facts_json"), {})
    legacy = (facts.get("legacy_screening") or {}).get("fit_score")
    if inputs["max_fit"] is not None:
        relevance = float(inputs["max_fit"]) / 100.0
    elif legacy is not None:
        relevance = float(legacy) / 100.0
    else:
        relevance = 0.5  # unknown relevance is neutral, not low
    age = age_days(company.get("first_observed_at") or company.get("created_at"))
    freshness = 0.5 ** ((age or 0) / 30.0)
    components = {
        "relevance": round(relevance, 3),
        "freshness": round(freshness, 3),
        "data_gap": round(1.0 - float(company.get("data_completeness") or 0), 3),
        "founder_gap": 0.3 if inputs["has_team"] else 1.0,
        "investor_interest": min(1.0, inputs["investor_interest"] / 3.0),
        "mandate_matches": min(1.0, inputs["mandate_matches"] / 2.0),
    }
    score = sum(float(weights.get(k, 0)) * v for k, v in components.items())
    blocked_reason = ""
    if inputs["crawl_status"]:
        since = age_days(inputs["crawl_finished_at"] or inputs["crawl_created_at"])
        if inputs["crawl_status"] in {"running", "queued"}:
            blocked_reason = "crawl_in_progress"
        elif since is not None and since < float(config["refresh_days"]):
            blocked_reason = "recently_crawled"
    return {"priority": round(score, 4), "components": components, "blocked_reason": blocked_reason}


def crawl_priority(conn, company: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Configurable deep-crawl priority with its component breakdown."""
    config = config or settings.get(conn, "deep_crawl")
    [inputs] = _crawl_inputs(
        conn, "SELECT c.company_id, '' AS created_at, last.status AS crawl_status, last.finished_at AS crawl_finished_at, "
        f"last.created_at AS crawl_created_at FROM (SELECT CAST(? AS TEXT) AS company_id) c {_LATEST_CRAWL}",
        (company["company_id"],),
    )
    return _calculate_crawl_priority(company, inputs, config)


def select_crawl_candidates(conn, *, limit: int = 50, seed: str | None = None) -> list[dict[str, Any]]:
    """Threshold queue plus a small, random exploration queue.

    Exploration picks below-threshold companies at random so that
    companies with thin websites (and therefore low priority) still get
    looked at, and the training data is not purely what the ranker already
    liked.
    """
    config = settings.get(conn, "deep_crawl")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=float(config["refresh_days"]))).isoformat().replace("+00:00", "Z")
    rows = _crawl_inputs(
        conn, "SELECT c.company_id, c.primary_domain, c.facts_json, c.created_at, c.first_observed_at, "
        "c.data_completeness, last.status AS crawl_status, last.finished_at AS crawl_finished_at, "
        f"last.created_at AS crawl_created_at FROM companies c {_LATEST_CRAWL}"
        "WHERE c.status='active' AND c.primary_domain<>'' AND (last.crawl_id IS NULL OR "
        "(last.status NOT IN ('running','queued') AND COALESCE(NULLIF(last.finished_at,''),last.created_at)<?)) "
        "ORDER BY c.created_at DESC, c.company_id LIMIT ?",
        (cutoff, max(limit * 20, 200)),
    )
    above: list[dict[str, Any]] = []
    below: list[dict[str, Any]] = []
    for row in rows:
        company = dict(row)
        prio = _calculate_crawl_priority(company, row, config)
        if prio["blocked_reason"]:
            continue
        item = {"company_id": company["company_id"], "domain": company["primary_domain"], **prio}
        (above if prio["priority"] >= float(config["min_priority"]) else below).append(item)
    above.sort(key=lambda item: -item["priority"])
    explore_n = int(round(limit * float(config["exploration_rate"])))
    chosen = [dict(item, reason="threshold") for item in above[: max(0, limit - explore_n)]]
    rng = random.Random(seed or eastern_today())
    rng.shuffle(below)
    chosen += [dict(item, reason="exploration") for item in below[:explore_n]]
    return chosen
