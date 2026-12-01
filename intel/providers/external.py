"""Extension points for providers that need credentials or licences.

These are registered so they appear in the provider list with an honest
"unavailable" reason. None of them fetches anything until it is configured
*and* implemented against an authorised API — the platform never activates
an integration whose credentials or terms are not in place.

To implement one, replace ``fetch`` with a call to the licensed API and map
each record to ``Observation`` (see docs/intel/PROVIDERS.md).
"""

from __future__ import annotations

from ..discovery import Observation, env_ready, register_provider


class _CredentialedProvider:
    name = ""
    description = ""
    required_env: tuple[str, ...] = ()
    implemented = False

    def available(self) -> tuple[bool, str]:
        ok, reason = env_ready(self.required_env)
        if not ok:
            return False, reason
        if not self.implemented:
            return False, "credentials present, but the adapter is not implemented for this licence yet"
        return True, ""

    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]:
        raise NotImplementedError(f"{self.name} adapter not implemented")


class CrunchbaseProvider(_CredentialedProvider):
    name = "crunchbase"
    description = "Licensed company and funding data (Crunchbase Enterprise API or equivalent)."
    required_env = ("CRUNCHBASE_API_KEY",)


class AcceleratorDirectoryProvider(_CredentialedProvider):
    name = "accelerator_directories"
    description = "Accelerator and incubator cohort directories (configure approved source URLs)."
    required_env = ("INTEL_ACCELERATOR_SOURCES",)


class UniversityDirectoryProvider(_CredentialedProvider):
    name = "university_directories"
    description = "University venture and spinout directories (configure approved source URLs)."
    required_env = ("INTEL_UNIVERSITY_SOURCES",)


class ResearchDatabaseProvider(_CredentialedProvider):
    name = "research_databases"
    description = "Research commercialisation signals (OpenAlex / ORCID / patents) for known people."
    required_env = ("INTEL_RESEARCH_PROVIDER",)


for _cls in (CrunchbaseProvider, AcceleratorDirectoryProvider, UniversityDirectoryProvider, ResearchDatabaseProvider):
    register_provider(_cls.name, _cls)
