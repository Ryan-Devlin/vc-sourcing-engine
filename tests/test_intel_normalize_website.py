"""Normalisation, LinkedIn classification, website extraction and SSRF guards."""

from __future__ import annotations

import pytest

from intel import website
from intel.normalize import (
    classify_linkedin, looks_like_person_name, normalize_domain, normalize_person_name, normalize_url,
    slug_matches_name,
)
from intel_synthetic import HOME, TEAM


@pytest.mark.parametrize("raw,expected", [
    ("https://www.Vexlor.AI/team?utm_source=x", "vexlor.ai"),
    ("app.vexlor.ai", "vexlor.ai"),
    ("http://foo.com.ai/path", "foo.com.ai"),
    ("VEXLOR.ai.", "vexlor.ai"),
    ("", ""),
    ("not a domain", ""),
])
def test_domain_normalization(raw, expected):
    assert normalize_domain(raw) == expected


def test_url_normalization_strips_tracking_and_fragments():
    assert normalize_url("HTTPS://Vexlor.ai/About/?utm_campaign=a&fbclid=b&page=2#team") == "https://vexlor.ai/About?page=2"
    assert normalize_url("javascript:alert(1)") == ""
    assert normalize_url("https://vexlor.ai:443/") == "https://vexlor.ai/"


@pytest.mark.parametrize("raw,kind,canonical", [
    ("https://uk.linkedin.com/in/Mara-Quintel-Synthetic/?trk=public_profile", "person",
     "https://www.linkedin.com/in/mara-quintel-synthetic"),
    ("linkedin.com/in/tobias-wrenfield-synthetic/en", "person", "https://www.linkedin.com/in/tobias-wrenfield-synthetic"),
    ("https://www.linkedin.com/company/vexlor-synthetic/about/", "company", "https://www.linkedin.com/company/vexlor-synthetic"),
    ("https://www.linkedin.com/sharing/share-offsite/?url=x", "share", ""),
    ("https://www.linkedin.com/shareArticle?mini=true", "share", ""),
    ("https://www.linkedin.com/jobs/view/123", "job", "https://www.linkedin.com/jobs/view/123"),
    ("https://www.linkedin.com/posts/someone_activity-1", "post", "https://www.linkedin.com/posts/someone_activity-1"),
    ("https://www.linkedin.com/school/stanford/", "school", "https://www.linkedin.com/school/stanford"),
    ("https://example.org/in/someone", "not_linkedin", ""),
])
def test_linkedin_classification(raw, kind, canonical):
    link = classify_linkedin(raw)
    assert link.kind == kind
    assert link.canonical_url == canonical


def test_person_name_helpers():
    assert normalize_person_name("Dr. Mara Quintel, PhD") == "mara quintel"
    assert slug_matches_name("mara-quintel-123", "Mara Quintel")
    assert not slug_matches_name("mara-smith", "Mara Quintel")
    assert looks_like_person_name("Ines Halvorsen")
    assert looks_like_person_name("Ana de la Cruz")
    assert not looks_like_person_name("in Mara Quintel")
    assert not looks_like_person_name("Meet The Team")
    assert not looks_like_person_name("Contact us")


@pytest.mark.parametrize("title,section,role", [
    ("Co-founder & CEO", "", "co_founder"),
    ("Founder", "", "founder"),
    ("Chief Technology Officer", "", "cto"),
    ("VP Engineering", "", "executive"),
    ("Founding Engineer", "", "employee"),
    ("Former VP Engineering", "Advisors", "advisor"),
    # An advisor who founded a different company is this company's advisor.
    ("Founder of Acme", "Advisors", "advisor"),
    ("Board Member", "", "board_member"),
    ("", "Our Investors", "investor"),
    ("", "", "unknown"),
])
def test_role_classification(title, section, role):
    assert website.classify_role(title, section)[0] == role


def test_team_page_extraction_attaches_linkedin_only_structurally():
    page = website.extract_page(TEAM, "https://vexlor.ai/team")
    people = {p.full_name: p for p in page.people}
    assert set(people) == {"Tobias Wrenfield", "Mara Quintel", "Ines Halvorsen", "Rolf Ambergast"}
    assert people["Tobias Wrenfield"].role == "co_founder"
    assert people["Tobias Wrenfield"].linkedin_association == "structural"
    assert people["Mara Quintel"].linkedin_url == "https://www.linkedin.com/in/mara-quintel-synthetic"
    assert people["Mara Quintel"].linkedin_association == "jsonld"
    assert people["Rolf Ambergast"].role == "advisor"  # section context
    assert people["Ines Halvorsen"].linkedin_url == ""  # kept, without a guessed profile
    assert page.company_linkedin == "https://www.linkedin.com/company/vexlor-synthetic"
    # Unrelated profile on the page is never attached to anyone.
    assert page.orphan_profiles == ["https://www.linkedin.com/in/unrelated-person-synthetic"]
    assert all("unrelated" not in p.linkedin_url for p in page.people)


def test_slug_coincidence_is_only_a_candidate():
    html = ("<html><body><div class='team-member'><h3>Ines Halvorsen</h3><p class='role'>Engineer</p></div>"
            "<p>Follow <a href='https://www.linkedin.com/in/ines-halvorsen-99'>us</a></p></body></html>")
    page = website.extract_page(html, "https://vexlor.ai/team")
    ines = next(p for p in page.people if p.full_name == "Ines Halvorsen")
    assert ines.linkedin_url == ""
    assert ines.linkedin_association == "candidate_slug_match"
    assert ines.other_links == ["https://www.linkedin.com/in/ines-halvorsen-99"]


def test_page_selection_prefers_team_pages_and_stays_on_site():
    pages = website.select_pages("https://vexlor.ai/", HOME, ["https://vexlor.ai/founders", "https://other.example/team"])
    assert pages[0] in {"https://vexlor.ai/founders", "https://vexlor.ai/team"}
    assert "https://vexlor.ai/team" in pages and "https://vexlor.ai/careers" in pages
    assert all("external.example.org" not in p and "other.example" not in p for p in pages)
    assert "https://vexlor.ai/privacy" not in pages
    assert pages.index("https://vexlor.ai/team") < pages.index("https://vexlor.ai/blog/2021/offsite") \
        if "https://vexlor.ai/blog/2021/offsite" in pages else True


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://10.0.0.5/", "http://192.168.1.1/admin",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://0.0.0.0/", "ftp://vexlor.ai/",
    "file:///etc/passwd", "http://user:pw@vexlor.ai/", "http://vexlor.ai:8080/", "http://metadata.internal/",
    "http://printer.local/",
])
def test_ssrf_guard_rejects_internal_targets(url):
    with pytest.raises(website.UnsafeURLError):
        website.validate_url(url)


def test_ssrf_guard_rejects_hostnames_resolving_to_private_ips(monkeypatch):
    monkeypatch.setattr(website.socket, "getaddrinfo",
                        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port)), (2, 1, 6, "", ("10.1.2.3", port))])
    with pytest.raises(website.UnsafeURLError, match="non-public"):
        website.validate_url("https://rebinding.example/")


def test_safe_fetcher_refuses_redirect_into_private_network(monkeypatch):
    """A public page that redirects to an internal address is stopped at the hop."""
    calls = []

    def fake_validate(url):
        calls.append(url)
        if "169.254" in url:
            raise website.UnsafeURLError("non-public")
        return "public.example", 443, "93.184.216.34"

    class FakeResponse:
        status = 302
        def getheader(self, name, default=None):
            return "http://169.254.169.254/latest/meta-data/" if name == "Location" else default
        def read(self, n=-1):
            return b""

    class FakeConn:
        def __init__(self, *a, **k):
            pass
        def request(self, *a, **k):
            pass
        def getresponse(self):
            return FakeResponse()
        def close(self):
            pass

    monkeypatch.setattr(website, "validate_url", fake_validate)
    monkeypatch.setattr(website, "_PinnedHTTPSConnection", FakeConn)
    result = website.SafeFetcher().fetch("https://public.example/")
    assert result.error.startswith("unsafe_url")
    assert calls[-1].startswith("http://169.254.169.254")


def test_robots_policy_is_respected():
    class Robots:
        delay_seconds = 0
        def fetch(self, url):
            if url.endswith("/robots.txt"):
                return website.FetchResult(url, url, 200, "text/plain", "User-agent: *\nDisallow: /team\n")
            return website.FetchResult(url, url, 404)
    policy = website.RobotsPolicy(Robots())
    assert not policy.allowed("https://vexlor.ai/team")
    assert policy.allowed("https://vexlor.ai/about")


def test_safe_fetcher_checks_crawl_policy_before_requesting_redirect_target(monkeypatch):
    requests = []

    class Redirect:
        status = 302

        def getheader(self, name, default=None):
            return "https://vexlor.ai/private" if name == "Location" else default

        def read(self, size):
            return b""

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, headers):
            requests.append(path)

        def getresponse(self):
            return Redirect()

        def close(self):
            pass

    monkeypatch.setattr(website, "validate_url", lambda url: ("vexlor.ai", 443, "93.184.216.34"))
    monkeypatch.setattr(website, "_PinnedHTTPSConnection", Connection)
    result = website.SafeFetcher().fetch("https://vexlor.ai/", allowed=lambda url: not url.endswith("/private"))
    assert result.error == "robots_disallowed" and result.final_url == "https://vexlor.ai/private"
    assert requests == ["/"]


# Patterns from real startup sites: testimonials, investors and page furniture
# must never become a startup's founders.
REAL_WORLD_HOME = """<html><head><meta property="og:site_name" content="Floorplane"></head><body>
<h2>Loved by engineering teams</h2>
<div class="testimonial card"><h3>Guillermo Quintana</h3><p class="role">CEO</p><p>Vexmark</p>
<a href="https://www.linkedin.com/in/guillermo-quintana-synthetic">in</a></div>
<p>Floorplane was started by Avery Lindqvist, co-founder and CEO, after years in robotics.</p>
<p>"It changed how we ship," says Sahra Volkov, founder of Brightloom.</p>
<nav><a class="card" href="/blog"><span class="title">Engineering Blog</span><span class="role">CEO</span></a></nav>
</body></html>"""

REAL_WORLD_TEAM = """<html><body>
<h2>Our team</h2>
<div class="team-member"><h3>Avery Lindqvist</h3><p class="role">Co-founder &amp; CEO</p>
<a href="https://www.linkedin.com/in/avery-lindqvist-synthetic">LinkedIn</a></div>
<div class="team-member"><h3>Blake Osei</h3><p class="role">Co-founder &amp; CTO at Floorplane</p></div>
<div class="team-member"><h3>Corin Vale</h3><p class="role">CEO at Vexmark</p></div>
<h2>Backed by</h2>
<div class="team-member"><h3>Dana Ruiz</h3><p class="role">Founder of Gradient Labs</p></div>
<h2>What founders say</h2>
<div class="team-member"><h3>Emil Hart</h3><p class="role">Founder</p></div>
</body></html>"""


def test_homepage_testimonials_and_navigation_are_not_founders():
    page = website.extract_page(REAL_WORLD_HOME, "https://floorplane.ai/")
    assert {(p.full_name, p.role) for p in page.people} == {("Avery Lindqvist", "co_founder")}


def test_team_page_keeps_its_founders_and_drops_other_companies_people():
    page = website.extract_page(REAL_WORLD_TEAM, "https://floorplane.ai/team")
    roles = {p.full_name: p.role for p in page.people}
    assert roles == {"Avery Lindqvist": "co_founder", "Blake Osei": "co_founder", "Dana Ruiz": "investor"}


def test_blog_pages_contribute_no_people_from_cards_or_prose():
    html = REAL_WORLD_TEAM.replace("Our team", "Posts")
    assert website.extract_page(html, "https://floorplane.ai/blog/launch").people == []


def test_names_with_role_or_page_words_are_rejected():
    for text in ("Engineering Blog", "Founder Christian Bach", "Karri Saarinen Co-founder", "Authors Jane Doe",
                 "Angels Sidharth Kakkar", "Observability Spotlight Newsletter"):
        assert not looks_like_person_name(text), text
    assert looks_like_person_name("Karri Saarinen")
