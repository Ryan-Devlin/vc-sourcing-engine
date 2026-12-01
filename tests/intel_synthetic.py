"""Synthetic fixtures for intel tests. Every name, company and URL is fictional."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from intel import website


def days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()


HOME = """<html><head><title>Vexlor | Autonomous security agents for enterprise SOC teams</title>
<meta name="description" content="Vexlor builds proprietary AI agents for enterprise security operations teams.">
</head><body>
<nav><a href="/about">About</a><a href="/team">Team</a><a href="/careers">Careers</a><a href="/blog/2021/offsite">Offsite</a>
<a href="/privacy">Privacy</a><a href="https://external.example.org/team">Other site</a></nav>
<p>Trusted by Fortune 500 security teams. Our patented detection models run inside your SOC.
Book a demo. Pricing. Headquartered in San Francisco.</p></body></html>"""

TEAM = """<html><body>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization","name":"Vexlor",
 "founder":[{"@type":"Person","name":"Mara Quintel","jobTitle":"Co-founder & CTO",
 "sameAs":["https://uk.linkedin.com/in/mara-quintel-synthetic/?trk=public_profile"]}]}</script>
<h2>Founders</h2>
<div class="team-member"><h3>Tobias Wrenfield</h3><p class="role">Co-founder &amp; CEO</p>
<p>Tobias previously led detection engineering at a large cloud provider for many years.</p>
<a href="https://www.linkedin.com/in/tobias-wrenfield-synthetic">LinkedIn</a></div>
<div class="team-member"><h3>Ines Halvorsen</h3><p class="role">Founding Engineer</p></div>
<h2>Advisors</h2>
<div class="team-member"><h3>Rolf Ambergast</h3><p class="role">Former VP Engineering</p>
<a href="https://www.linkedin.com/in/rolf-ambergast-synthetic">in</a></div>
<footer><a href="https://www.linkedin.com/company/vexlor-synthetic">Vexlor on LinkedIn</a>
<a href="https://www.linkedin.com/sharing/share-offsite/?url=https://vexlor.example">Share</a>
<a href="https://www.linkedin.com/jobs/view/12345">Jobs</a>
<a href="https://www.linkedin.com/in/unrelated-person-synthetic">Someone</a></footer>
</body></html>"""

CAREERS = "<html><body><h1>Careers</h1><p>We are hiring detection engineers and researchers.</p></body></html>"

PAGES = {
    "https://vexlor.ai/": HOME,
    "https://vexlor.ai/team": TEAM,
    "https://vexlor.ai/careers": CAREERS,
    "https://vexlor.ai/about": "<html><body><h1>About</h1><p>Vexlor was founded to stop breaches.</p></body></html>",
}

TOBIAS_URL = "https://www.linkedin.com/in/tobias-wrenfield-synthetic"
MARA_URL = "https://www.linkedin.com/in/mara-quintel-synthetic"


def profiles() -> dict[str, dict]:
    return {
        TOBIAS_URL: {
            "full_name": "Tobias Wrenfield", "headline": "Co-founder & CEO at Vexlor", "location": "San Francisco, CA",
            "positions": [
                {"organization": "Vexlor", "title": "Co-founder & CEO", "start_date": days_ago(60), "is_current": True},
                {"organization": "Google", "title": "Staff Software Engineer", "start_date": "2015-02",
                 "end_date": days_ago(75)},
            ],
            "education": [{"institution": "Stanford University", "degree": "MS", "field_of_study": "Computer Science"}],
        },
        MARA_URL: {
            "full_name": "Mara Quintel", "headline": "CTO", "location": "Boston, MA",
            "positions": [
                {"organization": "Vexlor", "title": "Co-founder & CTO", "start_date": days_ago(60), "is_current": True},
                {"organization": "Northmoor Labs", "title": "Research Scientist", "start_date": "2017-09",
                 "end_date": days_ago(90)},
            ],
            "education": [{"institution": "Massachusetts Institute of Technology", "degree": "PhD",
                           "field_of_study": "Machine Learning"}],
            "publications": [{"title": "Adversarially robust intrusion detection", "year": "2023", "venue": "SynthConf"}],
        },
    }


class FakeFetcher:
    """In-memory fetcher; unknown URLs are 404s."""

    delay_seconds = 0

    def __init__(self, pages: dict[str, str] | None = None):
        self.pages = dict(PAGES if pages is None else pages)
        self.requested: list[str] = []

    def fetch(self, url: str) -> website.FetchResult:
        self.requested.append(url)
        text = self.pages.get(url)
        return website.FetchResult(url=url, final_url=url, status=200 if text else 404, text=text or "",
                                   content_type="text/html" if text else "")
