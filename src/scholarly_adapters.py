import logging
from dataclasses import dataclass
from urllib.parse import quote

import requests

from src.email_discovery import DiscoveredUrl, normalize_candidate_url, source_priority
from src.utils import cache_get, cache_set, get_config, make_cache_key

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScholarlyUrl:
    url: str
    source_type: str
    title: str = ""


class CrossrefClient:
    def __init__(self, enabled=True, mailto="", timeout=15, user_agent="OpenAlexProfessorCRM/2.0 academic-contact-enrichment"):
        self.enabled = enabled
        self.mailto = mailto
        self.timeout = timeout
        self.user_agent = user_agent

    def urls_for_doi(self, doi):
        if not self.enabled or not doi:
            return []
        doi = normalize_doi(doi)
        key = make_cache_key("crossref:doi", {"doi": doi})
        cached = cache_get(key)
        if cached is None:
            cached = self._fetch(doi)
            cache_set(key, cached)
        message = (cached or {}).get("message") or {}
        urls = []
        for link in message.get("link") or []:
            url = normalize_candidate_url(link.get("URL") or link.get("url") or "")
            if url:
                urls.append(DiscoveredUrl(url, "public_paper_pdf" if url.lower().endswith(".pdf") else "publisher_page", message.get("title", [""])[0] if isinstance(message.get("title"), list) else "", source_priority("publisher_page")))
        resource_url = normalize_candidate_url((message.get("resource") or {}).get("primary", {}).get("URL") or "")
        if resource_url:
            urls.append(DiscoveredUrl(resource_url, "publisher_page", priority=source_priority("publisher_page")))
        return dedupe_urls(urls)

    def _fetch(self, doi):
        try:
            params = {"mailto": self.mailto} if self.mailto else {}
            response = requests.get(
                f"https://api.crossref.org/works/{quote(doi, safe='')}",
                params=params,
                headers={"User-Agent": self.user_agent},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            logger.debug("Crossref lookup failed for DOI %s: %s", doi, exc)
            return {}


class UnpaywallClient:
    def __init__(self, enabled=True, email="", timeout=15, user_agent="OpenAlexProfessorCRM/2.0 academic-contact-enrichment"):
        self.enabled = enabled
        self.email = email
        self.timeout = timeout
        self.user_agent = user_agent

    def urls_for_doi(self, doi):
        if not self.enabled or not self.email or not doi:
            return []
        doi = normalize_doi(doi)
        key = make_cache_key("unpaywall:doi", {"doi": doi})
        cached = cache_get(key)
        if cached is None:
            cached = self._fetch(doi)
            cache_set(key, cached)
        urls = []
        for loc in [cached.get("best_oa_location") or {}] + (cached.get("oa_locations") or []):
            for key_name in ("url_for_landing_page", "url", "url_for_pdf"):
                url = normalize_candidate_url(loc.get(key_name) or "")
                if not url:
                    continue
                source_type = "institutional_repository" if loc.get("host_type") == "repository" else "public_paper_pdf" if url.lower().endswith(".pdf") else "publisher_page"
                urls.append(DiscoveredUrl(url, source_type, cached.get("title") or "", source_priority(source_type)))
        return dedupe_urls(urls)

    def _fetch(self, doi):
        try:
            response = requests.get(
                f"https://api.unpaywall.org/v2/{quote(doi, safe='')}",
                params={"email": self.email},
                headers={"User-Agent": self.user_agent},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            logger.debug("Unpaywall lookup failed for DOI %s: %s", doi, exc)
            return {}


def normalize_doi(value):
    return str(value or "").replace("https://doi.org/", "").replace("http://doi.org/", "").replace("doi:", "").strip()


def dedupe_urls(urls):
    seen = set()
    deduped = []
    for item in urls:
        if item.url and item.url not in seen:
            seen.add(item.url)
            deduped.append(item)
    return deduped
