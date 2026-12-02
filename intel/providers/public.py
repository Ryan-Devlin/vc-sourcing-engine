"""Small, bounded discovery pulls from public APIs and approved rosters."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..classify import classify_text
from ..discovery import Observation, PersonRef, register_provider
from ..normalize import classify_linkedin, normalize_domain, normalize_url
from ..util import as_bool, content_hash, dumps, eastern_today, loads, utc_now
from ..website import RobotsPolicy, SafeFetcher

HN_API = "https://hacker-news.firebaseio.com/v0"
CROSSREF_API = "https://api.crossref.org/works"
PLATFORM_DOMAINS = frozenset({
    "ycombinator.com", "github.com", "gitlab.com", "codeberg.org", "linkedin.com", "x.com", "twitter.com",
    "youtube.com", "youtu.be", "reddit.com", "substack.com", "medium.com", "notion.so", "producthunt.com",
    "doi.org", "arxiv.org", "huggingface.co", "npmjs.com", "pypi.org", "archive.org",
})
_ORCID = re.compile(r"(?:https://orcid\.org/)?(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.I)
_DOI = re.compile(r"10\.\d{4,9}/\S+", re.I)


def _text(value, limit=300):
    return " ".join(str(value or "").split())[:limit]


def _read_json(fetcher, url):
    result = fetcher.fetch(url)
    if result.status != 200 or result.error:
        raise RuntimeError(f"Discovery feed returned HTTP {result.status or 'unavailable'}")
    return json.loads(result.text)


def _company_url(value):
    url = normalize_url(_text(value, 1000))
    domain = normalize_domain(url)
    if not domain or domain in PLATFORM_DOMAINS:
        return "", ""
    return url, domain


def _day(value):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        return ""


def _company_fields(description):
    sectors = classify_text(description).sectors
    return {"description": description, **({"sectors": sectors, "sector": sectors[0]} if sectors else {})}


class ShowHNProvider:
    name = "show_hn"
    description = "Public Show HN product and project launches with an external website."
    required_env = ()
    interval_hours = 6
    batch_limit = 24

    def __init__(self, fetcher=None):
        self.fetcher = fetcher or SafeFetcher(timeout=5, max_bytes=96_000,
                                              extra_content_types=("application/json",), https_only=True)

    def available(self):
        enabled = as_bool(os.getenv("INTEL_SHOW_HN_ENABLED", "true"))
        return enabled, "" if enabled else "INTEL_SHOW_HN_ENABLED is false"

    def fetch(self, watermark, limit):
        cap = max(1, min(limit, self.batch_limit))
        after = int(watermark or 0)
        feed = _read_json(self.fetcher, f"{HN_API}/showstories.json")
        ids = sorted({item for item in feed if type(item) is int and item > after})
        ids = ids[:cap] if after else ids[-cap:]
        observations = []
        if not ids:
            return [], watermark
        with ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
            stories = list(pool.map(lambda item: _read_json(self.fetcher, f"{HN_API}/item/{item}.json"), ids))
        for story_id, story in zip(ids, stories):
            if not isinstance(story, dict) or story.get("deleted") or story.get("dead"):
                continue
            title = _text(story.get("title"))
            url, domain = _company_url(story.get("url"))
            match = re.match(r"Show HN:\s+(.+)", title, re.I)
            if not match or not domain:
                continue
            description = match[1]
            posted = story.get("time")
            event_at = (datetime.fromtimestamp(posted, timezone.utc).isoformat().replace("+00:00", "Z")
                        if type(posted) is int and 0 < posted < 4_102_444_800 else "")
            observations.append(Observation(
                provider=self.name, external_id=str(story_id), domain=domain,
                original_url=f"https://news.ycombinator.com/item?id={story_id}",
                event_type="public_product_demo", event_at=event_at, confidence=0.5,
                company_fields=_company_fields(description),
                payload={"title": title, "submitted_url": url},
            ))
        return observations, str(ids[-1]) if ids else watermark


class CrossrefProvider:
    name = "crossref_research"
    description = "Recent paper metadata and authenticated ORCID author identities from configured technical topics."
    required_env = ("INTEL_CROSSREF_TOPICS",)
    interval_hours = 24
    batch_limit = 24

    def __init__(self, fetcher=None):
        self.fetcher = fetcher or SafeFetcher(timeout=12, max_bytes=750_000,
                                              extra_content_types=("application/json",), https_only=True)

    @property
    def topics(self):
        return list(dict.fromkeys(_text(item, 120) for item in os.getenv("INTEL_CROSSREF_TOPICS", "").split(";")
                                  if _text(item)))[:14]

    def available(self):
        return bool(self.topics), "" if self.topics else "Set INTEL_CROSSREF_TOPICS to technical research topics"

    def fetch(self, watermark, limit):
        topics = self.topics
        cap = max(1, min(limit, self.batch_limit))
        cursor = int(watermark or 0) % len(topics)
        today = date.fromisoformat(eastern_today())
        cutoff = (today - timedelta(days=120)).isoformat()
        indexed_since = (today - timedelta(days=14)).isoformat()
        params = {
            "query.bibliographic": topics[cursor], "rows": cap, "sort": "score",
            "filter": f"has-authenticated-orcid:1,from-pub-date:{cutoff},from-index-date:{indexed_since}",
            "select": "DOI,title,author,published,container-title",
        }
        contact = os.getenv("INTEL_CROSSREF_MAILTO", "").strip()
        if contact:
            params["mailto"] = contact
        result = _read_json(self.fetcher, f"{CROSSREF_API}?{urlencode(params)}")
        observations = {}
        for work in result["message"]["items"][:cap]:
            title = _text(next(iter(work.get("title") or []), ""))
            doi = _text(work.get("DOI")).lower()
            if not title or not _DOI.fullmatch(doi):
                continue
            url = "https://doi.org/" + quote(doi, safe="/")
            parts = (work.get("published", {}).get("date-parts") or [[]])[0]
            year = str(parts[0]) if parts and isinstance(parts[0], int) else ""
            event_at = _day("-".join(f"{part:02d}" for part in parts[:3])) if (
                len(parts) >= 3 and all(isinstance(part, int) for part in parts[:3])
            ) else ""
            venue = _text(next(iter(work.get("container-title") or []), ""), 160)
            authors_kept = 0
            for author in (work.get("author") or [])[:30]:
                match = _ORCID.fullmatch(_text(author.get("ORCID")))
                name = _text(f"{author.get('given') or ''} {author.get('family') or ''}", 160)
                if not match or author.get("authenticated-orcid") is not True or not name or not author.get("family"):
                    continue
                orcid = match[1].upper()
                key = f"{doi}:{orcid}"
                observations[key] = Observation(
                    provider=self.name, external_id=key, original_url=url, create_company=False, subject_type="person",
                    event_type="research_publication", event_at=event_at, confidence=0.85,
                    payload={"title": title, "doi": doi, "year": year}, people=[PersonRef(
                        full_name=name, identifiers={"orcid": orcid},
                        publications=[{"title": title, "doi": doi, "url": url, "year": year, "venue": venue}],
                    )],
                )
                if len(observations) >= cap:
                    return list(observations.values()), str((cursor + 1) % len(topics))
                authors_kept += 1
                if authors_kept == 2:
                    break
        return list(observations.values()), str((cursor + 1) % len(topics))


class ApprovedRosterProvider:
    """Read a single approved CSV publication, with a per-file resume offset."""

    interval_hours = 24
    batch_limit = 100

    def __init__(self, fetcher=None):
        self.fetcher = fetcher or SafeFetcher(timeout=10, max_bytes=1_500_000,
                                              extra_content_types=("text/csv", "application/csv"), https_only=True)

    @property
    def url(self):
        return os.getenv(self.required_env[0], "").strip()

    def available(self):
        try:
            url = urlsplit(self.url)
            https_port = url.port in (None, 443)
        except ValueError:
            return False, f"Invalid URL in {self.required_env[0]}"
        ok = url.scheme == "https" and https_port and bool(url.hostname) and not (url.username or url.password)
        return ok, "" if ok else f"Configure an approved HTTPS CSV in {self.required_env[0]}"

    def fetch(self, watermark, limit):
        if not RobotsPolicy(self.fetcher).allowed(self.url):
            raise RuntimeError("Roster feed is disallowed by robots.txt")
        response = self.fetcher.fetch(self.url)
        if not response.ok or urlsplit(response.final_url or self.url).scheme != "https":
            raise RuntimeError(f"Roster download unavailable (HTTP {response.status})")
        fingerprint = content_hash(response.text)
        checkpoint = loads(watermark, {})
        offset = int(checkpoint.get("offset", 0)) if checkpoint.get("hash") == fingerprint else 0
        if checkpoint.get("hash") == fingerprint and checkpoint.get("finished"):
            return [], watermark
        reader = csv.DictReader(io.StringIO(response.text.lstrip("\ufeff")))
        if not {"startup_id", "source_url"} <= set(reader.fieldnames or []):
            raise ValueError("Roster CSV must include startup_id and source_url")
        observations = []
        scanned = offset
        cap = max(1, min(limit, self.batch_limit))
        for scanned, row in enumerate(reader, 1):
            if scanned <= offset:
                continue
            if scanned > offset + cap:
                return observations, dumps({"hash": fingerprint, "offset": scanned - 1})
            observations.extend(self._observations(row))
        return observations, dumps({"hash": fingerprint, "offset": scanned, "finished": True})

    def _observations(self, row):
        record_id = _text(row.get("startup_id"), 100)
        source_url = normalize_url(_text(row.get("source_url"), 1000))
        if not record_id or not source_url.startswith("https://"):
            return []
        _, domain = _company_url(row.get("company_url"))
        name = _text(row.get("company_name"), 160)
        description = _text(row.get("description"))
        announced = _day(row.get("announced_on"))
        phase = _text(row.get("launch_status"), 30).lower()
        if phase not in {"stealth", "pre_launch", "beta", "launched"}:
            phase = ""
        items = []
        if domain:
            fields = _company_fields(description)
            if phase:
                fields["product_maturity"] = "pre_launch" if phase == "stealth" else phase
            items.append(Observation(
                provider=self.name,
                external_id=f"co:{record_id}:{content_hash([domain, name, description, phase, announced, source_url])[:16]}",
                domain=domain, original_url=source_url, event_type="roster_listing", event_at=announced,
                company_name=name, company_fields=fields, confidence=0.75, payload={"launch_status": phase},
            ))
        founder = _text(row.get("founder_name"), 160)
        ids = {}
        linkedin = classify_linkedin(_text(row.get("founder_linkedin"), 600))
        orcid = _ORCID.fullmatch(_text(row.get("founder_orcid")))
        if linkedin.is_person:
            ids["linkedin"] = linkedin.canonical_url
        if orcid:
            ids["orcid"] = orcid[1].upper()
        if founder and (ids or domain):
            items.append(Observation(
                provider=self.name,
                external_id=f"person:{record_id}:{content_hash([founder, ids, domain, phase, announced, source_url])[:16]}",
                domain=domain, original_url=source_url, create_company=False, subject_type="person",
                event_type="declared_stealth" if phase == "stealth" else "founder_roster_listing",
                event_at=announced, confidence=0.75, payload={"launch_status": phase}, people=[PersonRef(
                    full_name=founder, identifiers=ids, relationship_type="founder", title="Founder",
                    confidence=0.75, evidence="Founder identified in the published roster",
                )],
            ))
        return items


class AcceleratorRosterProvider(ApprovedRosterProvider):
    name = "accelerator_directories"
    description = "Accelerator and incubator company and founder rosters from an approved public CSV."
    required_env = ("INTEL_ACCELERATOR_SOURCES",)


class UniversityRosterProvider(ApprovedRosterProvider):
    name = "university_directories"
    description = "University spinout company and founder rosters from an approved public CSV."
    required_env = ("INTEL_UNIVERSITY_SOURCES",)


MIT_DELTA_V = {
    "url": "https://entrepreneurship.mit.edu/accelerator/2026-delta-v/",
    "card": ".fusion-text:has(> h1)", "name": "h1", "website": "a[href]", "description": "h3",
}
NYU_SUMMER_LAUNCHPAD = {
    "url": "https://entrepreneur.nyu.edu/blog/2026/06/03/meet-the-2026-nyu-summer-launchpad-cohort/",
    "card": ".article-content > h2 ~ hr + p:has(> a[href]:first-child):has(> span)",
    "name": ":scope > a[href]:first-child",
    "website": ":scope > a[href]:first-child",
    "description": ":scope",
}


class UniversityPageProvider(ApprovedRosterProvider):
    """Read venture cards on explicitly configured university publications."""

    name = "university_venture_pages"
    description = "Student venture domains and explicitly listed founders from official university cohort pages."
    required_env = ()
    interval_hours = 168
    batch_limit = 32
    enabled_env = "INTEL_UNIVERSITY_PAGES_ENABLED"
    required_selectors = ("card", "name", "website")
    optional_selectors = ("description", "founder")
    empty_error = "University page yielded no venture cards with explicit company websites"

    def __init__(self, fetcher=None):
        self.fetcher = fetcher or SafeFetcher(timeout=10, max_bytes=600_000, https_only=True)

    @staticmethod
    def _configs():
        selected = loads(os.getenv("INTEL_UNIVERSITY_VENTURE_PAGES"), [MIT_DELTA_V, NYU_SUMMER_LAUNCHPAD])
        return selected[:4] if isinstance(selected, list) else []

    @staticmethod
    def _university_host(url):
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            if parts.scheme == "https" and parts.port in (None, 443) and not (parts.username or parts.password):
                return host if host.endswith(".edu") else ""
        except ValueError:
            pass
        return ""

    def available(self):
        if not as_bool(os.getenv(self.enabled_env, "true")):
            return False, f"{self.enabled_env} is false"
        configs = self._configs()
        valid = bool(configs) and all(
            isinstance(cfg, dict) and isinstance(cfg.get("url"), str) and self._university_host(cfg["url"])
            and all(isinstance(cfg.get(key), str) and 0 < len(cfg[key]) <= 160 for key in self.required_selectors)
            and all(isinstance(cfg.get(key, ""), str) and len(cfg.get(key, "")) <= 160
                    for key in self.optional_selectors)
            for cfg in configs
        )
        return bool(valid), "" if valid else "Use official HTTPS .edu pages and explicit card selectors"

    def fetch(self, watermark, limit):
        configs = self._configs()
        state = loads(watermark, {}) if watermark.startswith("{") else {}
        # Match the scheduler's UTC window so a failed page cannot hold up the next school.
        hour = int(datetime.now(timezone.utc).timestamp()) // 3600
        cfg = configs[(hour // self.interval_hours) % len(configs)]
        url = cfg["url"]
        if not RobotsPolicy(self.fetcher).allowed(url):
            raise RuntimeError("University page is disallowed by robots.txt")
        response = self.fetcher.fetch(url)
        page_url = response.final_url or url
        if not response.ok or self._university_host(page_url) != self._university_host(url):
            raise RuntimeError(f"University page unavailable (HTTP {response.status})")
        cards = BeautifulSoup(response.text, "html.parser").select(cfg["card"], limit=100)
        fingerprint = content_hash([cfg, page_url, [str(card) for card in cards]])
        pages = state.get("pages", {})
        previous = pages.get(url, {})
        offset = int(previous.get("offset", 0)) if previous.get("hash") == fingerprint else 0
        if previous.get("hash") == fingerprint and previous.get("finished"):
            return [], watermark
        cap = max(1, min(limit, self.batch_limit))
        items = self._card_observations(cfg, cards[offset:offset + cap], page_url)
        next_offset = offset + cap
        if not items and not offset and next_offset >= len(cards):
            raise ValueError(self.empty_error)
        pages = {src["url"]: pages[src["url"]] for src in configs if src["url"] in pages}
        pages[url] = {"hash": fingerprint, "offset": next_offset, "finished": next_offset >= len(cards)}
        return items, dumps({"pages": pages})

    def _card_observations(self, cfg, cards, page_url):
        seen = set()
        items = []
        for card in cards:
            heading = card.select_one(cfg["name"])
            heading_text = heading.get_text(" ", strip=True) if heading else ""
            name = _text(heading_text, 160).rstrip(":").rstrip()
            if not name:
                continue
            sites = {}
            for link in card.select(cfg["website"], limit=12):
                href = link.get("href", "")
                if not href:
                    continue
                resolved, domain = _company_url(urljoin(page_url, href))
                if domain and not domain.endswith(".edu") and not urlsplit(resolved).path.lower().endswith(".pdf"):
                    sites[domain] = resolved
            if len(sites) != 1:
                continue
            domain, website_url = sites.popitem()
            if domain in seen:
                continue
            seen.add(domain)
            description_selector = cfg.get("description")
            summary = ""
            if description_selector == ":scope":
                summary = card.get_text(" ", strip=True).removeprefix(heading_text).lstrip(" :")
            elif description_selector:
                description = card.select_one(description_selector)
                if description:
                    summary = description.get_text(" ", strip=True)
            row = {"startup_id": content_hash([cfg["url"], domain])[:24], "source_url": page_url,
                   "company_url": website_url, "company_name": name, "description": summary}
            items.extend(self._observations(row))
            if cfg.get("founder"):
                for founder in card.select(cfg["founder"], limit=4):
                    link = founder if founder.name == "a" else founder.select_one("a[href]")
                    founder_items = self._observations({
                        **row, "founder_name": founder.get_text(" ", strip=True),
                        "founder_linkedin": link.get("href", "") if link else "",
                    })
                    items.extend(obs for obs in founder_items if obs.subject_type == "person")
        return items


class AcademicLabProvider(UniversityPageProvider):
    """Discover researchers from official lab rosters that publish profile links."""

    name = "academic_lab_people"
    description = "Researchers with personal LinkedIn links explicitly listed in official university lab rosters."
    enabled_env = "INTEL_ACADEMIC_LABS_ENABLED"
    required_selectors = ("card", "name", "linkedin")
    optional_selectors = ("title",)
    empty_error = "Academic lab page yielded no named people with explicit LinkedIn links"

    @staticmethod
    def _configs():
        default = [{
            "url": "https://www.prg.cs.umd.edu/",
            "card": ".col-md-2:has(.team-member)", "name": "h5", "linkedin": ".desk a[href]",
        }]
        selected = loads(os.getenv("INTEL_ACADEMIC_LAB_PAGES"), default)
        return selected[:4] if isinstance(selected, list) else []

    def _card_observations(self, cfg, cards, page_url):
        items = {}
        for card in cards:
            heading = card.select_one(cfg["name"])
            name = _text(heading.get_text(" ", strip=True), 160) if heading else ""
            if not name:
                continue
            links = {link.canonical_url for anchor in card.select(cfg["linkedin"], limit=12)
                     if (link := classify_linkedin(anchor.get("href", ""))).is_person}
            if len(links) != 1:
                continue
            linkedin = links.pop()
            label = card.select_one(cfg["title"]) if cfg.get("title") else None
            role = _text(label.get_text(" ", strip=True), 120) if label and not label.select_one("a") else ""
            key = content_hash([cfg["url"], linkedin, name, role])[:32]
            items[key] = Observation(
                provider=self.name, external_id=key, original_url=page_url, create_company=False,
                subject_type="person", event_type="academic_lab_member", confidence=0.8,
                people=[PersonRef(full_name=name, identifiers={"linkedin": linkedin}, fields={"headline": role})],
                payload={"lab_role": role},
            )
        return list(items.values())


for _provider in (ShowHNProvider, CrossrefProvider, AcceleratorRosterProvider, UniversityRosterProvider,
                  UniversityPageProvider, AcademicLabProvider):
    register_provider(_provider.name, _provider)
