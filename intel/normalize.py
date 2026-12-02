"""Deterministic normalisation: domains, URLs, LinkedIn links, person names.

Nothing here touches the network or a database. Every function is pure so the
same input always yields the same canonical key, which is what entity
resolution and idempotent ingestion depend on.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref",
    "ref_src", "ref_url", "trk", "trkinfo", "originalsubdomain", "lipi",
    "midtoken", "midsig", "trackingid", "src", "source", "_hsenc", "_hsmi",
    "hsctatracking", "si", "share", "original_referer",
}


def _strip_host(value: str) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        host = urlsplit(text).hostname or ""
    except ValueError:
        return ""
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return host


def normalize_host(value: str) -> str:
    """Full hostname, lowercased, IDNA-encoded, without ``www.``."""
    return _strip_host(value)


def normalize_domain(value: str) -> str:
    """Registrable domain (``app.acme.ai`` -> ``acme.ai``), or "" if invalid.

    Uses the same PSL-backed reduction as the CertStream intake
    (``certstream_filter.reduce_hostname``) so a domain is keyed identically
    whichever pipeline saw it first.
    """
    host = _strip_host(value)
    if not host or "." not in host:
        return ""
    try:
        from certstream_filter import reduce_hostname

        reduced = reduce_hostname(host)
    except Exception:  # pragma: no cover - fallback if module unavailable
        parts = host.split(".")
        reduced = ".".join(parts[-2:])
    return reduced or ""


def normalize_url(value: str) -> str:
    """Canonical URL: https preferred as given, no fragment, no tracking params."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("//"):
        text = "https:" + text
    if "://" not in text:
        # "javascript:", "mailto:", "data:" ... are schemes, not hosts. A bare
        # "host:port" is still accepted because a port starts with a digit.
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:(?!\d)", text):
            return ""
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return ""
    host = (parts.hostname or "").lower().strip(".")
    if not host:
        return ""
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    query = [
        (key, val)
        for key, val in parse_qsl(parts.query, keep_blank_values=False)
        if key.lower() not in TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, urlencode(query), ""))


@dataclass(frozen=True)
class LinkedInLink:
    kind: str  # person | company | school | showcase | job | share | post | group | other | not_linkedin
    canonical_url: str
    slug: str

    @property
    def is_person(self) -> bool:
        return self.kind == "person"


_LINKEDIN_HOST = re.compile(r"(^|\.)linkedin\.com$")
_SLUG = re.compile(r"^[A-Za-z0-9\-_%.]{2,100}$")


def classify_linkedin(value: str) -> LinkedInLink:
    """Classify and canonicalise a LinkedIn URL.

    Personal profiles become ``https://www.linkedin.com/in/<slug>``: locale
    subdomains (``uk.``), trailing locale segments (``/en``), query strings
    and tracking parameters are removed so two spellings of one profile
    resolve to one identifier. Share links, job links, posts and company
    pages are never treated as people.
    """
    text = str(value or "").strip()
    if not text:
        return LinkedInLink("not_linkedin", "", "")
    if "://" not in text:
        text = "https://" + text.lstrip("/")
    try:
        parts = urlsplit(text)
    except ValueError:
        return LinkedInLink("not_linkedin", "", "")
    host = (parts.hostname or "").lower()
    if host == "lnkd.in":
        return LinkedInLink("other", f"https://lnkd.in{parts.path}", "")
    if not _LINKEDIN_HOST.search(host):
        return LinkedInLink("not_linkedin", "", "")
    segments = [unquote(seg) for seg in parts.path.split("/") if seg]
    if not segments:
        return LinkedInLink("other", "https://www.linkedin.com/", "")
    head = segments[0].lower()
    base = "https://www.linkedin.com"

    def slug_at(index: int) -> str:
        if len(segments) <= index:
            return ""
        slug = segments[index].strip()
        return slug if _SLUG.match(slug) else ""

    if head in {"in", "pub"}:
        slug = slug_at(1)
        if not slug:
            return LinkedInLink("other", "", "")
        if head == "pub":
            # Legacy /pub/name/a/b/c profiles keep their full identifying path.
            tail = "/".join(segments[1:5])
            return LinkedInLink("person", f"{base}/pub/{tail}".lower(), slug.lower())
        return LinkedInLink("person", f"{base}/in/{slug.lower()}", slug.lower())
    if head == "company":
        slug = slug_at(1)
        return LinkedInLink("company", f"{base}/company/{slug.lower()}" if slug else "", slug.lower())
    if head == "school":
        slug = slug_at(1)
        return LinkedInLink("school", f"{base}/school/{slug.lower()}" if slug else "", slug.lower())
    if head == "showcase":
        slug = slug_at(1)
        return LinkedInLink("showcase", f"{base}/showcase/{slug.lower()}" if slug else "", slug.lower())
    if head == "jobs" or head == "job":
        return LinkedInLink("job", f"{base}/{'/'.join(segments)}", "")
    if head in {"sharing", "shareArticle".lower(), "share", "cws"} or "share" in head:
        return LinkedInLink("share", "", "")
    if head in {"posts", "feed", "pulse", "events"}:
        return LinkedInLink("post", f"{base}/{'/'.join(segments)}", "")
    if head == "groups":
        return LinkedInLink("group", f"{base}/{'/'.join(segments[:2])}", "")
    return LinkedInLink("other", "", "")


_HONORIFICS = {"dr", "prof", "professor", "mr", "mrs", "ms", "mx", "sir", "dame"}
_SUFFIXES = {"phd", "md", "mba", "jr", "sr", "ii", "iii", "iv", "esq", "cpa", "pe", "msc", "bsc", "ms", "ma", "ba", "bs"}


def strip_accents(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch)
    )


def normalize_person_name(value: str) -> str:
    """Comparable name key: lowercase, no accents, no honorifics/degrees."""
    text = strip_accents(str(value or "")).lower()
    text = re.sub(r"\(.*?\)", " ", text)
    text = re.sub(r"[^a-z\s\-']", " ", text)
    tokens = [token.strip("-'") for token in text.split()]
    tokens = [t for t in tokens if t and t not in _HONORIFICS and t not in _SUFFIXES]
    return " ".join(tokens)


def name_tokens(value: str) -> list[str]:
    return [t for t in re.split(r"[\s\-']+", normalize_person_name(value)) if t]


def slug_matches_name(slug: str, name: str) -> bool:
    """Whether a profile slug plausibly encodes this person's name.

    Requires both the first and last name tokens to appear in the slug. This
    is corroboration, never sufficient evidence on its own.
    """
    tokens = name_tokens(name)
    if len(tokens) < 2:
        return False
    compact = re.sub(r"[^a-z]", "", strip_accents(slug.lower()))
    return tokens[0] in compact and tokens[-1] in compact


def looks_like_person_name(value: str) -> bool:
    text = str(value or "").strip()
    if not (3 <= len(text) <= 60):
        return False
    if any(ch.isdigit() for ch in text) or "@" in text or "http" in text.lower():
        return False
    words = [w for w in re.split(r"\s+", text) if w]
    if not (2 <= len(words) <= 5):
        return False
    stop = {
        "the", "our", "team", "about", "us", "and", "of", "for", "with", "meet",
        "contact", "careers", "leadership", "founders", "company", "read", "more",
        "learn", "join", "board", "advisors", "investors", "view", "profile",
        # Role and page words: "Karri Saarinen Co-founder", "Founder Christian
        # Bach", "Engineering Blog", "Authors Jane Doe" are not names.
        "founder", "co-founder", "cofounder", "ceo", "cto", "coo", "cfo", "cmo", "cpo", "vp",
        "author", "authors", "angel", "angels", "blog", "newsletter", "podcast", "engineering",
        "spotlight", "docs", "pricing", "changelog", "customers", "testimonials",
    }
    if any(w.lower().strip(".,") in stop for w in words):
        return False
    particles = {"de", "da", "del", "della", "der", "di", "du", "la", "le", "van", "von", "bin", "al", "el", "y"}
    if not words[0][:1].isupper() or not words[-1][:1].isupper():
        return False
    return all(w[:1].isupper() or w.lower() in particles for w in words)
