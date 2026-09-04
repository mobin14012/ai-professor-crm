import logging
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urlparse

import requests

from src.email_verifier import domain_matches_institution
from src.utils import cache_get, cache_set, get_config, make_cache_key

logger = logging.getLogger(__name__)

KNOWN_INSTITUTION_DOMAINS = {
    "massachusetts institute of technology": ["mit.edu", "csail.mit.edu"],
    "mit": ["mit.edu", "csail.mit.edu"],
    "stanford university": ["stanford.edu", "cs.stanford.edu"],
    "university of cambridge": ["cam.ac.uk", "admin.cam.ac.uk"],
    "university of toronto": ["utoronto.ca", "cs.toronto.edu"],
    "eth zurich": ["ethz.ch", "inf.ethz.ch"],
    "university of oxford": ["ox.ac.uk", "eng.ox.ac.uk"],
}


@dataclass
class InstitutionIdentity:
    institution_ror_id: str = ""
    institution_official_name: str = ""
    institution_alternative_names: list[str] = field(default_factory=list)
    institution_homepage_url: str = ""
    institution_official_domains: list[str] = field(default_factory=list)
    institution_country: str = ""
    institution_resolution_confidence: int = 0

    def to_output_fields(self):
        return {
            "institution_ror_id": self.institution_ror_id,
            "institution_official_name": self.institution_official_name,
            "institution_alternative_names": "; ".join(self.institution_alternative_names),
            "institution_homepage_url": self.institution_homepage_url,
            "institution_official_domains": "; ".join(self.institution_official_domains),
            "institution_country": self.institution_country,
            "institution_resolution_confidence": self.institution_resolution_confidence,
        }


class InstitutionResolver:
    def __init__(self, enabled=True, timeout=15, user_agent="OpenAlexProfessorCRM/2.0 academic-contact-enrichment"):
        self.enabled = enabled
        self.timeout = timeout
        self.user_agent = user_agent

    def resolve(self, profile, row=None):
        row = row or {}
        names = [
            getattr(profile, "current_affiliation", ""),
            getattr(profile, "university_name", ""),
            row.get("institution_official_name") or "",
            row.get("university_name") or "",
        ]
        name = next((item.strip() for item in names if str(item or "").strip()), "")
        domains = []
        for value in list(getattr(profile, "source_urls", {}).values()) + [row.get("institution_homepage_url") or ""]:
            domains.extend(domains_from_url_field(value))
        domains.extend(known_domains_for_name(name))

        identity = InstitutionIdentity(
            institution_official_name=name,
            institution_alternative_names=[] if not name else [name],
            institution_homepage_url=row.get("institution_homepage_url") or "",
            institution_official_domains=dedupe_domains(domains),
            institution_country=row.get("country") or getattr(profile, "country", ""),
            institution_resolution_confidence=55 if domains else 35 if name else 0,
        )
        if not self.enabled or not name:
            return identity

        cached = cache_get(make_cache_key("ror:institution", {"name": name}))
        if cached is None:
            cached = self._query_ror(name)
            cache_set(make_cache_key("ror:institution", {"name": name}), cached)
        if not cached:
            return identity

        parsed = self._parse_ror_item(cached, name)
        if parsed.institution_official_name and _token_overlap(name, parsed.institution_official_name) < 0.35:
            return identity
        merged_domains = dedupe_domains(identity.institution_official_domains + parsed.institution_official_domains)
        confidence = max(identity.institution_resolution_confidence, parsed.institution_resolution_confidence)
        if parsed.institution_official_name and _token_overlap(name, parsed.institution_official_name) >= 0.45:
            confidence = max(confidence, 85 if merged_domains else 75)
        return InstitutionIdentity(
            institution_ror_id=parsed.institution_ror_id or identity.institution_ror_id,
            institution_official_name=parsed.institution_official_name or identity.institution_official_name,
            institution_alternative_names=list(dict.fromkeys(identity.institution_alternative_names + parsed.institution_alternative_names)),
            institution_homepage_url=parsed.institution_homepage_url or identity.institution_homepage_url,
            institution_official_domains=merged_domains,
            institution_country=parsed.institution_country or identity.institution_country,
            institution_resolution_confidence=confidence,
        )

    def _query_ror(self, name):
        try:
            response = requests.get(
                "https://api.ror.org/organizations",
                params={"query": name},
                headers={"User-Agent": self.user_agent},
                timeout=self.timeout,
            )
            response.raise_for_status()
            data = response.json()
            items = data.get("items") or []
            return items[0] if items else None
        except Exception as exc:
            logger.debug("ROR lookup failed for institution '%s': %s", name, exc)
            return None

    def _parse_ror_item(self, item, query_name):
        item = item or {}
        names = item.get("names") or []
        official_name = item.get("name") or ""
        aliases = []
        for entry in names:
            if isinstance(entry, dict):
                value = entry.get("value") or ""
                if entry.get("types") and "ror_display" in entry.get("types"):
                    official_name = value or official_name
                if value:
                    aliases.append(value)
            elif isinstance(entry, str):
                aliases.append(entry)
        aliases.extend(item.get("aliases") or [])
        aliases.extend(item.get("acronyms") or [])

        links = []
        for link in item.get("links") or []:
            if isinstance(link, dict):
                links.append(link.get("value") or link.get("url") or "")
            else:
                links.append(str(link))
        domains = item.get("domains") or []
        for link in links:
            domains.extend(domains_from_url_field(link))
        homepage = links[0] if links else ""
        country = ""
        locations = item.get("locations") or []
        if locations:
            country = ((locations[0].get("geonames_details") or {}).get("country_name") or locations[0].get("country") or "")
        if not country and item.get("country"):
            country = item.get("country", {}).get("country_name") if isinstance(item.get("country"), dict) else str(item.get("country"))
        confidence = 70
        if official_name and _token_overlap(query_name, official_name) >= 0.55:
            confidence = 90
        return InstitutionIdentity(
            institution_ror_id=item.get("id") or "",
            institution_official_name=official_name or query_name,
            institution_alternative_names=list(dict.fromkeys([alias for alias in aliases if alias])),
            institution_homepage_url=homepage,
            institution_official_domains=dedupe_domains(domains),
            institution_country=country,
            institution_resolution_confidence=confidence,
        )


def known_domains_for_name(name):
    normalized = normalize_name(name)
    domains = []
    for key, values in KNOWN_INSTITUTION_DOMAINS.items():
        if key in normalized or normalized in key:
            domains.extend(values)
    return domains


def normalize_name(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def domains_from_url_field(value):
    domains = []
    for raw in re.split(r"[;,\s]+", str(value or "")):
        parsed = urlparse(raw.strip())
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            domains.append(parsed.hostname.lower().strip("."))
    return domains


def dedupe_domains(domains):
    clean = []
    seen = set()
    for domain in domains:
        domain = str(domain or "").lower().strip(".")
        if not domain or domain in seen:
            continue
        seen.add(domain)
        clean.append(domain)
    return clean


def is_official_institution_domain(domain, institution_identity):
    domain = str(domain or "").lower().strip(".")
    if not domain:
        return False
    for official in institution_identity.institution_official_domains:
        official = official.lower().strip(".")
        if domain == official or domain.endswith("." + official) or official.endswith("." + domain):
            return True
    return domain_matches_institution(domain, institution_identity.institution_official_name)


def _token_overlap(left, right):
    left_tokens = set(re.findall(r"[a-z0-9]+", normalize_name(left))) - {"university", "college", "the", "of", "and"}
    right_tokens = set(re.findall(r"[a-z0-9]+", normalize_name(right))) - {"university", "college", "the", "of", "and"}
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / max(len(left_tokens | right_tokens), 1)
