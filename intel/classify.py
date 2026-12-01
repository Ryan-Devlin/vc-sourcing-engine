"""Deterministic, thesis-agnostic company classification from website text.

These are *universal facts with evidence*, not investment opinions: which
sectors a company describes itself as operating in, who it sells to, how it
makes money, and how mature the product looks. A healthcare fund and an AI
fund read the same output differently through their own mandates.

Every label carries the phrase that triggered it so a reviewer can check it.
Keyword rules are intentionally conservative; an LLM classifier can be layered
on top through ``intel.llm`` without changing this contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SECTOR_RULES: dict[str, tuple[str, ...]] = {
    "enterprise_ai": (r"\bai (?:agents?|copilots?|assistants?) for (?:enterprises?|teams|businesses)",
                      r"\benterprise ai\b", r"\bgenerative ai\b.{0,40}\b(?:enterprise|workflow|business)",
                      r"\bllm[- ]powered\b", r"\bai[- ]native\b.{0,40}\bplatform", r"\bagentic\b"),
    "ai_infrastructure": (r"\b(?:inference|training|fine[- ]tuning|model serving|vector database|gpu cloud|mlops|llmops|evals?)\b",
                          r"\bai infrastructure\b", r"\bfoundation models?\b"),
    "cybersecurity": (r"\bcyber ?security\b", r"\bthreat (?:detection|intelligence)\b", r"\bzero[- ]trust\b",
                      r"\b(?:siem|soc|edr|xdr|appsec|devsecops)\b", r"\bvulnerabilit(?:y|ies)\b", r"\bidentity security\b",
                      r"\bsecurity (?:teams|operations|analysts|engineers)\b"),
    "data_infrastructure": (r"\bdata (?:pipelines?|warehouse|lakehouse|infrastructure|platform|observability)\b", r"\betl\b", r"\bstreaming data\b"),
    "developer_tools": (r"\bdevelopers?\b.{0,30}\b(?:sdk|api|cli|tooling)\b", r"\bdevtools?\b", r"\bci/cd\b", r"\bcode review\b"),
    "physical_ai": (r"\brobot(?:s|ics)?\b", r"\bautonomous (?:vehicles?|systems?|drones?)\b", r"\bembodied\b", r"\bcomputer vision\b.{0,40}\b(?:factory|warehouse|manufactur)"),
    "fintech": (r"\bpayments?\b", r"\blending\b", r"\bbanking\b", r"\bfintech\b", r"\baccounts payable\b", r"\btreasury\b"),
    "insurtech": (r"\binsur(?:ance|tech)\b", r"\bunderwriting\b", r"\bclaims\b"),
    "healthcare": (r"\bhealth ?care\b", r"\bclinical\b", r"\bpatients?\b", r"\bhospitals?\b", r"\bmedical\b"),
    "biotech": (r"\bbiotech\b", r"\bdrug discovery\b", r"\bprotein\b", r"\bgenomic", r"\btherapeutics?\b"),
    "climate": (r"\bclimate\b", r"\bcarbon\b", r"\bdecarboni", r"\brenewable\b", r"\bbattery\b", r"\bgrid\b"),
    "legal": (r"\blegal\b", r"\blaw firms?\b", r"\bcontracts?\b.{0,20}\breview\b"),
    "hr_tech": (r"\brecruit(?:ing|ment)\b", r"\bhiring\b.{0,20}\bplatform\b", r"\bpayroll\b", r"\bhr\b"),
    "marketing_sales": (r"\bmarketing\b", r"\bsales (?:teams?|engagement|intelligence)\b", r"\bcrm\b", r"\blead gen"),
    "ecommerce_retail": (r"\be-?commerce\b", r"\bretail(?:ers)?\b", r"\bshopify\b", r"\bmerchants?\b"),
    "supply_chain": (r"\bsupply chain\b", r"\blogistics\b", r"\bfreight\b", r"\bwarehous"),
    "industrial": (r"\bmanufactur", r"\bindustrial\b", r"\bfactor(?:y|ies)\b"),
    "defense_govtech": (r"\bdefen[cs]e\b", r"\bnational security\b", r"\bgovernment agencies\b", r"\bpublic sector\b"),
    "edtech": (r"\bstudents?\b", r"\bteachers?\b", r"\blearning platform\b", r"\bedtech\b"),
    "real_estate": (r"\breal estate\b", r"\bproperty management\b", r"\bproptech\b"),
    "media_entertainment": (r"\bcreators?\b", r"\bstreaming\b", r"\bgames?\b", r"\bmusic\b"),
    "semiconductors_hardware": (r"\bsemiconductors?\b", r"\bchips?\b", r"\basic\b", r"\bfpga\b", r"\bphotonic"),
    "quantum": (r"\bquantum\b",),
}
CUSTOMER_RULES: dict[str, tuple[str, ...]] = {
    "enterprise": (r"\benterprises?\b", r"\bfortune 500\b", r"\blarge organi[sz]ations\b", r"\bsoc ?2\b"),
    "smb": (r"\bsmall businesses\b", r"\bsmbs?\b", r"\bstartups and small\b"),
    "developers": (r"\bdevelopers?\b", r"\bengineering teams\b", r"\bapi\b"),
    "consumers": (r"\bdownload (?:the|our) app\b", r"\bapp store\b", r"\bfor (?:you|your family)\b", r"\bconsumers?\b"),
    "government": (r"\bgovernment\b", r"\bpublic sector\b", r"\bagencies\b"),
    "healthcare_providers": (r"\bhospitals?\b", r"\bclinics?\b", r"\bproviders\b.{0,20}\bhealth"),
}
BUSINESS_MODEL_RULES: dict[str, tuple[str, ...]] = {
    "b2b_saas": (r"\bplatform\b", r"\bsaas\b", r"\bsoftware\b", r"\bdashboard\b", r"\bintegrat(?:es|ions?)\b"),
    "api_usage": (r"\bapi\b.{0,30}\b(?:pricing|calls|tokens|usage)\b", r"\bpay as you go\b"),
    "marketplace": (r"\bmarketplace\b", r"\bconnects? (?:buyers|sellers)\b"),
    "hardware": (r"\bhardware\b", r"\bdevices?\b", r"\bsensors?\b"),
    "services": (r"\bagency\b", r"\bconsult(?:ing|ancy)\b", r"\bwe build (?:custom|bespoke)\b", r"\bdevelopment services\b"),
    "consumer_subscription": (r"\bpremium plan\b", r"\bfree trial\b.{0,30}\bapp\b"),
}
MATURITY_RULES: dict[str, tuple[str, ...]] = {
    "pre_launch": (r"\bcoming soon\b", r"\bjoin (?:the|our) waitlist\b", r"\bstealth\b", r"\blaunching soon\b"),
    "beta": (r"\bbeta\b", r"\bearly access\b", r"\bdesign partners?\b", r"\bpilot\b"),
    "launched": (r"\bpricing\b", r"\bget started\b", r"\bsign up\b", r"\bstart (?:your )?free trial\b", r"\bbook a demo\b"),
    "commercial_traction": (r"\bcustomers? (?:include|like)\b", r"\btrusted by\b", r"\bcase stud(?:y|ies)\b"),
}
COUNTRY_HINTS: dict[str, tuple[str, ...]] = {
    "US": (r"\b(?:san francisco|new york|nyc|boston|cambridge, ma|seattle|austin|palo alto|menlo park|mountain view|los angeles|chicago|denver|atlanta|miami)\b",
           r"\b(?:delaware|california|texas|massachusetts) (?:corporation|c-corp)\b", r"\bunited states\b", r"\b, (?:ca|ny|ma|tx|wa) \d{5}\b"),
    "GB": (r"\blondon\b", r"\bunited kingdom\b", r"\bmanchester\b", r"\b(?:ltd|limited)\b.{0,40}\bengland\b"),
    "CA": (r"\btoronto\b", r"\bvancouver\b", r"\bmontreal\b", r"\bcanada\b"),
    "DE": (r"\bberlin\b", r"\bmunich\b", r"\bgermany\b", r"\bgmbh\b"),
    "FR": (r"\bparis\b", r"\bfrance\b"),
    "IN": (r"\bbangalore\b", r"\bbengaluru\b", r"\bmumbai\b", r"\bindia\b", r"\bpvt\.? ltd\b"),
    "IL": (r"\btel aviv\b", r"\bisrael\b"),
    "SG": (r"\bsingapore\b",),
}


@dataclass
class Classification:
    sectors: list[str] = field(default_factory=list)
    customer_types: list[str] = field(default_factory=list)
    business_model: str = ""
    product_maturity: str = ""
    hq_country: str = ""
    evidence: dict[str, str] = field(default_factory=dict)

    def as_fields(self) -> dict:
        fields: dict = {
            "sectors": self.sectors,
            "customer_types": self.customer_types,
            "facts": {"classification_evidence": self.evidence, "classifier": "intel-keyword-v1"},
        }
        if self.sectors:
            fields["sector"] = self.sectors[0]
        if self.business_model:
            fields["business_model"] = self.business_model
        if self.product_maturity:
            fields["product_maturity"] = self.product_maturity
        if self.hq_country:
            fields["hq_country"] = self.hq_country
        return fields


def _hits(text: str, rules: dict[str, tuple[str, ...]]) -> dict[str, tuple[int, str]]:
    found: dict[str, tuple[int, str]] = {}
    for label, patterns in rules.items():
        count = 0
        first = ""
        for pattern in patterns:
            for match in re.finditer(pattern, text):
                count += 1
                if not first:
                    start = max(0, match.start() - 40)
                    first = text[start:match.end() + 40].strip()
        if count:
            found[label] = (count, first)
    return found


def classify_text(text: str) -> Classification:
    lowered = " ".join(str(text or "").lower().split())[:30000]
    result = Classification()
    if not lowered:
        return result
    sectors = _hits(lowered, SECTOR_RULES)
    ranked = sorted(sectors.items(), key=lambda item: -item[1][0])
    result.sectors = [label for label, (count, _) in ranked if count >= 1][:4]
    for label in result.sectors:
        result.evidence[f"sector:{label}"] = sectors[label][1]
    customers = _hits(lowered, CUSTOMER_RULES)
    result.customer_types = [label for label, _ in sorted(customers.items(), key=lambda i: -i[1][0])][:3]
    for label in result.customer_types:
        result.evidence[f"customer:{label}"] = customers[label][1]
    models = _hits(lowered, BUSINESS_MODEL_RULES)
    if models:
        best = max(models.items(), key=lambda i: i[1][0])
        result.business_model = best[0]
        result.evidence["business_model"] = best[1][1]
    maturity = _hits(lowered, MATURITY_RULES)
    for level in ("commercial_traction", "launched", "beta", "pre_launch"):
        if level in maturity:
            result.product_maturity = level
            result.evidence["product_maturity"] = maturity[level][1]
            break
    countries = _hits(lowered, COUNTRY_HINTS)
    if len(countries) == 1:
        # Only a single unambiguous country hint counts; a page that mentions
        # London and New York says nothing reliable about headquarters.
        code, (count, excerpt) = next(iter(countries.items()))
        result.hq_country = code
        result.evidence["hq_country"] = excerpt
    return result


def clean_company_name(title: str, domain: str) -> str:
    """Best-effort brand name from a page title, falling back to the domain."""
    label = domain.split(".")[0] if domain else ""
    text = " ".join(str(title or "").split())
    if not text:
        return label.capitalize() if label else ""
    parts = [p.strip() for p in re.split(r"\s+[|\-–—:·•]\s+", text) if p.strip()]
    if not parts:
        return label.capitalize()
    for part in parts:
        if label and label.replace("-", "") in part.lower().replace(" ", "").replace("-", ""):
            return part[:120]
    shortest = min(parts, key=len)
    return (shortest if len(shortest) <= 40 else parts[0])[:120]
