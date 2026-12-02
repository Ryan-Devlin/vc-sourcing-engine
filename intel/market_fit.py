"""Founder-market fit: does a founder's past work match what the company builds?

Both sides are read through one deterministic taxonomy of expertise areas,
technical ("computer vision & 3D") and market ("manufacturing"). A founder
who worked on vision models at a research lab and now builds 3D models of
factory floors shares the computer-vision area with the company; that overlap,
with the phrase that matched on each side, is the evidence.

Two guards keep the comparison honest:

- **Founder side = past experience only.** Team-page bios usually describe
  the current startup ("Jane leads Acme's 3D platform"), which would make
  every founder look like a perfect fit. Bio sentences that name the company,
  or that carry no marker of prior experience, are ignored, as are jobs at
  the company itself and the founder's title there.
- **Company side = what it says it does.** Description and home, about and
  research pages only; team, careers, press and blog pages are excluded
  because they carry founder bios, job ads and unrelated posts.

No match on either side means the fit is unknown, which earns nothing and is
not held against the company. "No fit" is only recorded when both the
founder's expertise and the company's focus are known and do not overlap.
"""

from __future__ import annotations

import re
from typing import Any

from .util import loads

TAXONOMY_VERSION = "market-fit/v1"

# area -> (label, kind, patterns). Patterns are deliberately specific: a broad
# area such as "software" would match nearly every founder and every startup.
AREAS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "vision_3d": ("Computer vision & 3D", "technical", (
        r"computer vision", r"vision (?:models?|transformers?|systems?|research|language models?)", r"visual perception",
        r"image (?:recognition|segmentation|generation|models?|understanding)", r"video (?:understanding|models?|generation)",
        r"object detection", r"perception (?:systems?|stack|models?|team)", r"3d (?:reconstruction|vision|models?|mapping|scenes?|"
        r"scanning|perception|world|environments?|spatial)", r"world models?", r"point clouds?", r"lidar", r"\bslam\b",
        r"neural radiance|\bnerfs?\b", r"gaussian splatting", r"depth estimation", r"scene (?:understanding|reconstruction)",
        r"digital twins?", r"spatial (?:ai|computing|intelligence)", r"photogrammetry", r"multi-view geometry")),
    "language_ai": ("Language models & NLP", "technical", (
        r"natural language processing", r"\bnlp\b", r"large language models?", r"\bllms?\b", r"language models?",
        r"speech recognition", r"machine translation", r"conversational ai", r"retrieval[- ]augmented")),
    "ml_systems": ("ML infrastructure", "technical", (
        r"ml (?:infrastructure|platform|systems)", r"machine learning (?:infrastructure|platform|systems)", r"\bmlops\b",
        r"model (?:serving|training|inference)", r"inference (?:engine|optimi[sz]ation|infrastructure|stack)",
        r"distributed training", r"gpu (?:clusters?|kernels?|cloud|infrastructure)", r"\bcuda\b", r"\btpus?\b")),
    "reinforcement_learning": ("Reinforcement learning", "technical", (
        r"reinforcement learning", r"multi-agent (?:systems|learning)", r"policy optimi[sz]ation")),
    "robotics": ("Robotics & autonomy", "technical", (
        r"robot(?:s|ic|ics)\b", r"motion planning", r"robotic manipulation", r"autonomous (?:vehicles?|driving|systems?|drones?|navigation)",
        r"self[- ]driving", r"\bdrones?\b", r"\buavs?\b", r"humanoids?", r"embodied (?:ai|intelligence)")),
    "security": ("Security", "technical", (
        r"cyber ?security", r"security (?:engineer(?:ing)?|research(?:er)?|team|operations)", r"threat (?:detection|intelligence)",
        r"malware", r"penetration test", r"red team", r"vulnerabilit(?:y|ies)", r"cryptograph(?:y|ic)", r"zero[- ]trust",
        r"application security|\bappsec\b", r"identity (?:and access|security)")),
    "data_systems": ("Data & distributed systems", "technical", (
        r"distributed systems", r"database (?:systems|engine|internals)", r"data (?:infrastructure|pipelines?|platform|warehouse|engineering)",
        r"stream processing", r"storage systems", r"query (?:engine|optimi[sz]er)")),
    "developer_tools": ("Developer tools", "technical", (
        r"developer (?:tools|tooling|experience|productivity|platform)", r"\bcompilers?\b", r"programming languages?",
        r"ci/cd", r"\bdevtools\b")),
    "semiconductors": ("Chips & hardware", "technical", (
        r"semiconductors?", r"chip (?:design|architecture)", r"\basics?\b", r"\bfpgas?\b", r"\bvlsi\b", r"photonic",
        r"silicon (?:design|engineering|photonics)", r"rf (?:engineering|design)", r"hardware engineer")),
    "quantum": ("Quantum", "technical", (r"\bquantum (?:comput|hardware|algorithm|sensing|error|information|devices?)",)),
    "biology": ("Biology & drug discovery", "technical", (
        r"biotech", r"drug discovery", r"protein (?:design|engineering|folding|structure)", r"genomic", r"computational biology",
        r"bioinformatics", r"synthetic biology", r"cell (?:therapy|biology)", r"molecular biology", r"therapeutics")),
    "materials_chemistry": ("Materials & chemistry", "technical", (
        r"materials science", r"chemical engineering", r"\bchemistry\b", r"polymers?", r"catalys(?:is|ts?)", r"metallurgy")),
    "energy": ("Energy & batteries", "technical", (
        r"batter(?:y|ies)", r"energy storage", r"\bsolar\b", r"power (?:grid|systems|electronics)", r"\bgrid\b", r"\bfusion\b",
        r"nuclear", r"hydrogen", r"electrification", r"ev charging")),
    "aerospace": ("Aerospace & space", "technical", (
        r"aerospace", r"satellites?", r"spacecraft", r"\brockets?\b", r"avionics", r"launch vehicles?", r"orbital")),
    "manufacturing": ("Manufacturing & industrial", "market", (
        r"manufactur(?:ing|ers?)", r"factor(?:y|ies)", r"factory floors?", r"industrial (?:automation|robotics|iot|operations)",
        r"assembly lines?", r"production lines?", r"\bcnc\b", r"machining", r"shop floors?")),
    "logistics": ("Logistics & supply chain", "market", (
        r"supply chains?", r"logistics", r"freight", r"warehous(?:e|es|ing)", r"fulfil?lment centers?")),
    "healthcare": ("Healthcare", "market", (
        r"health ?care", r"clinical", r"hospitals?", r"patients?", r"medical (?:devices?|imaging|records)", r"radiology",
        r"physicians?")),
    "finance": ("Finance", "market", (
        r"fintech", r"payments? (?:infrastructure|platform|processing)", r"banking", r"quantitative (?:finance|trading|research)",
        r"\btrading\b", r"hedge funds?", r"lending", r"insurance", r"underwriting", r"capital markets")),
    "defense": ("Defense & national security", "market", (
        r"defen[cs]e (?:tech|industry|systems|department)|department of defen[cs]e|\bdod\b", r"national security", r"military",
        r"intelligence community")),
    "construction": ("Construction & built environment", "market", (
        r"construction (?:sites?|industry|projects?|tech)", r"general contractors?", r"real estate", r"built environment")),
    "agriculture": ("Agriculture", "market", (r"agricultur(?:e|al)", r"\bfarm(?:s|ing|ers)?\b", r"\bcrops?\b", r"\bagtech\b")),
    "legal": ("Legal", "market", (r"law firms?", r"\blawyers?\b", r"litigation", r"contract (?:review|management)", r"legal (?:tech|teams?|industry)")),
    "education": ("Education", "market", (r"\bedtech\b", r"k-12", r"teachers?", r"classrooms?")),
    "commerce": ("Retail & commerce", "market", (r"e-?commerce", r"\bretail(?:ers)?\b", r"merchants?", r"consumer goods")),
    "climate": ("Climate", "market", (
        r"climate (?:tech|change|risk)", r"carbon (?:capture|removal|accounting|emissions)", r"decarboni[sz]", r"emissions")),
}
_COMPILED = {area: re.compile("|".join(f"(?:{p})" for p in patterns), re.I) for area, (_, _, patterns) in AREAS.items()}

# A bio sentence counts as background only when it speaks about the past.
_PAST = re.compile(
    r"\b(?:previously|formerly|former|prior to|before (?:founding|starting|joining|that|this)|earlier|spent|was|were|"
    r"worked|served|held|alum(?:nus|na|ni)?|ph\.?d|doctorate|master'?s|graduated|studied|received|earned|"
    r"years (?:at|of|in))\b|\bex-",
    re.I,
)
_SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n+")
_SUFFIXES = re.compile(r"\b(?:inc|llc|ltd|corp|co|labs?|technologies|technology|ai|hq)\b\.?", re.I)

# Confidence in a founder-side phrase by where it came from.
SOURCE_CONFIDENCE = {"employment_verified": 0.9, "employment": 0.85, "publication": 0.85, "bio": 0.75,
                     "headline": 0.7, "education": 0.65}


def match_areas(text: str) -> dict[str, str]:
    """``{area: matched phrase}`` for every area the text mentions."""
    found = {}
    for area, pattern in _COMPILED.items():
        hit = pattern.search(text or "")
        if hit:
            found[area] = hit.group(0)[:80]
    return found


def _company_names(company: dict[str, Any]) -> list[re.Pattern]:
    names = set()
    name = _SUFFIXES.sub(" ", str(company.get("name") or "")).strip(" .,-")
    if len(name) >= 3:
        names.add(name.lower())
    stem = str(company.get("primary_domain") or "").split(".")[0].lower()
    if len(stem) >= 4:
        names.add(stem)
    return [re.compile(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", re.I) for n in names]


def _mentions(text: str, names: list[re.Pattern]) -> bool:
    return any(p.search(text or "") for p in names)


def company_focus(conn, company: dict[str, Any]) -> dict[str, str]:
    facts = loads(company.get("facts_json"), {}) if "facts_json" in company else company.get("facts", {})
    pages = [r["text_excerpt"] for r in conn.execute(
        "SELECT text_excerpt FROM website_snapshots WHERE company_id=? AND page_kind IN ('home','about','research','other') "
        "ORDER BY snapshot_id", (company["company_id"],))]
    return match_areas(" ".join([company.get("description") or "", facts.get("homepage_excerpt", ""), *pages]))


def founder_background(conn, person_id: str, company: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{area: {phrase, source, confidence}}`` from the founder's past work only."""
    names = _company_names(company)
    person = conn.execute("SELECT headline, biography FROM people WHERE person_id=?", (person_id,)).fetchone()
    pieces: list[tuple[str, str]] = []
    for row in conn.execute(
        "SELECT organization, title, description, verification FROM employment_history WHERE person_id=? "
        "ORDER BY employment_id", (person_id,)):
        if _mentions(row["organization"], names):
            continue  # their role at this company says nothing about prior expertise
        source = "employment_verified" if row["verification"] == "verified" else "employment"
        pieces.append((source, " ".join([row["organization"], row["title"], row["description"] or ""])))
    for row in conn.execute("SELECT degree, field_of_study FROM education_history WHERE person_id=? ORDER BY education_id",
                            (person_id,)):
        pieces.append(("education", f"{row['degree']} {row['field_of_study']}"))
    for row in conn.execute("SELECT title, venue FROM publications WHERE person_id=? ORDER BY publication_id", (person_id,)):
        pieces.append(("publication", f"{row['title']} {row['venue']}"))
    if person:
        if person["headline"] and not _mentions(person["headline"], names):
            pieces.append(("headline", person["headline"]))
        for sentence in _SENTENCES.split(person["biography"] or ""):
            if sentence and _PAST.search(sentence) and not _mentions(sentence, names):
                pieces.append(("bio", sentence))
    areas: dict[str, dict[str, Any]] = {}
    for source, text in pieces:
        confidence = SOURCE_CONFIDENCE[source]
        for area, phrase in match_areas(text).items():
            if confidence > areas.get(area, {}).get("confidence", 0):
                areas[area] = {"phrase": phrase, "source": source.replace("_verified", ""), "confidence": confidence}
    return areas


def build(conn, company: dict[str, Any], team: list[dict[str, Any]]) -> dict[str, Any]:
    """The compact, replayable input a scoring run stores."""
    members = []
    for member in team:
        areas = founder_background(conn, member["person_id"], company)
        if areas:
            members.append({"person_id": member["person_id"], "full_name": member.get("full_name", ""),
                            "relationship_type": member.get("relationship_type", ""), "areas": areas})
    return {"taxonomy": TAXONOMY_VERSION, "company_areas": company_focus(conn, company), "members": members}


def best_fit(market_fit: dict[str, Any]) -> dict[str, Any] | None:
    """The founder whose past work best matches the company, or None.

    Strength: 0.8 for a shared technical area, 0.6 for a shared market area,
    +0.2 when the overlap spans both kinds and +0.1 per further shared area,
    capped at 1. Confidence is the best source behind the founder's phrases.
    """
    company_areas = market_fit.get("company_areas") or {}
    best = None
    for member in market_fit.get("members") or []:
        shared = [a for a in member["areas"] if a in company_areas]
        if not shared:
            continue
        kinds = {AREAS[a][1] for a in shared if a in AREAS}
        strength = 0.8 if "technical" in kinds else 0.6
        strength += (0.2 if len(kinds) == 2 else 0.0) + 0.1 * max(0, len(shared) - len(kinds))
        strength = min(1.0, strength)
        confidence = max(member["areas"][a]["confidence"] for a in shared)
        candidate = {"member": member, "shared": shared, "strength": round(strength, 4), "confidence": confidence}
        if best is None or strength * confidence > best["strength"] * best["confidence"]:
            best = candidate
    return best


def explain(fit: dict[str, Any], company_areas: dict[str, str]) -> str:
    member = fit["member"]
    parts = [f"{AREAS[a][0]} (founder: “{member['areas'][a]['phrase']}” via {member['areas'][a]['source']}; "
             f"company: “{company_areas[a]}”)" for a in fit["shared"] if a in AREAS]
    return f"{member.get('full_name') or 'Founder'}: " + "; ".join(parts)
