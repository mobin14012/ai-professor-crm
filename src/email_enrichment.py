import base64
import datetime
import hashlib
import json
import logging
import re
import socket
import threading
import time
from dataclasses import asdict, dataclass, field
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.email_extractor import (
    ExtractedEmail,
    extract_emails_from_html,
    extract_emails_from_pdf,
    extract_emails_from_text,
    extract_emails_from_vcard,
)
from src.email_verifier import (
    clean_email_address,
    domain_matches_institution,
    email_domain,
    mask_email,
    validate_email_address,
)
from src.researcher_identity import (
    build_researcher_profile,
    candidate_to_evidence_record,
    confidence_label,
    domain_from_url,
    infer_professional_email,
    score_email_candidate,
)
from src.search_providers import get_search_provider
from src.institution_resolver import InstitutionResolver, is_official_institution_domain
from src.email_discovery import (
    DiscoveredUrl,
    build_email_search_queries,
    classify_source_url,
    extract_relevant_links,
    extract_sitemap_urls,
    normalize_candidate_url,
    source_priority,
)
from src.scholarly_adapters import CrossrefClient, UnpaywallClient, normalize_doi
from src.utils import CACHE_DIR, ensure_cache_dir, get_config, make_cache_key, now_iso

logger = logging.getLogger(__name__)

EMAIL_OUTPUT_FIELDS = [
    "email_status",
    "email_confidence",
    "email_source_url",
    "email_source_type",
    "email_source_title",
    "email_found_at",
    "email_domain",
    "email_domain_matches_institution",
    "email_identity_evidence",
    "email_lookup_notes",
    "email_candidates_json",
    "inferred_email",
    "inferred_email_pattern",
    "primary_email",
    "all_public_emails",
    "accepted_email_count",
    "accepted_emails_json",
]

URL_COLUMNS = (
    "profile_url",
    "faculty_url",
    "homepage_url",
    "email_source_url",
    "personal_website",
    "website",
    "url",
)

TEXT_MIME_TYPES = (
    "text/html",
    "text/plain",
    "application/xhtml+xml",
    "application/json",
    "application/ld+json",
    "text/xml",
    "application/xml",
    "text/vcard",
    "text/x-vcard",
)

VCARD_MIME_TYPES = ("text/vcard", "text/x-vcard", "text/directory")

PDF_MIME_TYPES = ("application/pdf", "application/x-pdf")

DISALLOWED_EMAIL_SOURCE_DOMAINS = {
    "adapt.io",
    "apollo.io",
    "beenverified.com",
    "contactout.com",
    "email-format.com",
    "hunter.io",
    "lead411.com",
    "leadiq.com",
    "lusha.com",
    "peoplefinders.com",
    "rocketreach.co",
    "salesql.com",
    "signalhire.com",
    "skymem.info",
    "whitepages.com",
    "zoominfo.com",
}

DISALLOWED_EMAIL_SOURCE_KEYWORDS = (
    "email-list",
    "emailfinder",
    "email-finder",
    "lead-database",
    "people-search",
)


class FetchBlocked(Exception):
    pass


@dataclass(frozen=True)
class CandidateUrl:
    url: str
    source_type: str
    title: str = ""
    priority: int = 0
    depth: int = 0
    parent_url: str = ""
    provider: str = ""


@dataclass
class FetchedPage:
    url: str
    final_url: str
    content_type: str
    text: str = ""
    content: bytes = b""
    from_cache: bool = False
    is_pdf: bool = False
    last_modified: str = ""


@dataclass
class EmailEnrichmentConfig:
    enabled: bool = False
    search_provider: str = "none"
    search_api_key: str = ""
    fallback_providers: list[str] = field(default_factory=list)
    max_queries_per_researcher: int = 10
    max_pages_per_researcher: int = 25
    request_delay_seconds: float = 2.0
    request_timeout_seconds: float = 20.0
    max_retries: int = 4
    allow_personal_domains: bool = False
    fetch_pdfs: bool = True
    cache_ttl_days: int = 30
    user_agent: str = "OpenAlexProfessorCRM/2.0 academic-contact-enrichment"
    min_confidence: int = 80
    refresh_cache: bool = False
    force_email_recheck: bool = False
    infer_email_patterns: bool = False
    validate_dns: bool = False
    respect_robots: bool = True
    max_content_bytes: int = 2_000_000
    max_pdf_bytes: int = 15_000_000
    redirect_limit: int = 5
    global_concurrency: int = 5
    link_traversal_enabled: bool = True
    max_link_depth: int = 2
    max_links_per_page: int = 10
    stay_on_trusted_domains: bool = True
    second_pass_enabled: bool = True
    second_pass_max_queries: int = 5
    second_pass_max_pages: int = 10
    allow_researcher_controlled_sites: bool = True
    ror_enabled: bool = True
    crossref_enabled: bool = True
    crossref_mailto: str = ""
    unpaywall_enabled: bool = True
    unpaywall_email: str = ""
    write_history: bool = True
    write_manual_review: bool = True
    write_run_report: bool = True
    resume: bool = False
    only_missing_emails: bool = False
    retry_email_errors: bool = False

    @classmethod
    def from_env(cls, enabled=None, **overrides):
        config = cls(
            enabled=_env_bool("EMAIL_LOOKUP_ENABLED", False) if enabled is None else bool(enabled),
            search_provider=get_config("EMAIL_SEARCH_PROVIDER", "none") or "none",
            search_api_key=get_config("EMAIL_SEARCH_API_KEY", "") or "",
            fallback_providers=_env_list("EMAIL_SEARCH_FALLBACK_PROVIDERS"),
            max_queries_per_researcher=_env_int("EMAIL_MAX_QUERIES_PER_RESEARCHER", 10),
            max_pages_per_researcher=_env_int("EMAIL_MAX_PAGES_PER_RESEARCHER", 25),
            request_delay_seconds=_env_float("EMAIL_REQUEST_DELAY_SECONDS", 2.0),
            request_timeout_seconds=_env_float("EMAIL_REQUEST_TIMEOUT_SECONDS", 20.0),
            max_retries=_env_int("EMAIL_MAX_RETRIES", 4),
            allow_personal_domains=_env_bool("EMAIL_ALLOWED_PERSONAL_DOMAINS", False),
            fetch_pdfs=_env_bool("EMAIL_FETCH_PDFS", True),
            cache_ttl_days=_env_int("EMAIL_CACHE_TTL_DAYS", 30),
            user_agent=get_config("EMAIL_USER_AGENT", "OpenAlexProfessorCRM/2.0 academic-contact-enrichment"),
            min_confidence=_env_int("EMAIL_MIN_CONFIDENCE", 80),
            refresh_cache=_env_bool("EMAIL_REFRESH_CACHE", False),
            force_email_recheck=_env_bool("EMAIL_FORCE_RECHECK", False),
            infer_email_patterns=_env_bool("EMAIL_INFER_PATTERNS", False),
            validate_dns=_env_bool("EMAIL_VALIDATE_DNS", False),
            respect_robots=_env_bool("EMAIL_RESPECT_ROBOTS", True),
            max_content_bytes=_env_int("EMAIL_MAX_CONTENT_BYTES", 2_000_000),
            max_pdf_bytes=_env_int("EMAIL_MAX_PDF_BYTES", 15_000_000),
            redirect_limit=_env_int("EMAIL_REDIRECT_LIMIT", 5),
            global_concurrency=_env_int("EMAIL_GLOBAL_CONCURRENCY", 5),
            link_traversal_enabled=_env_bool("EMAIL_LINK_TRAVERSAL_ENABLED", True),
            max_link_depth=_env_int("EMAIL_MAX_LINK_DEPTH", 2),
            max_links_per_page=_env_int("EMAIL_MAX_LINKS_PER_PAGE", 10),
            stay_on_trusted_domains=_env_bool("EMAIL_STAY_ON_TRUSTED_DOMAINS", True),
            second_pass_enabled=_env_bool("EMAIL_SECOND_PASS_ENABLED", True),
            second_pass_max_queries=_env_int("EMAIL_SECOND_PASS_MAX_QUERIES", 5),
            second_pass_max_pages=_env_int("EMAIL_SECOND_PASS_MAX_PAGES", 10),
            allow_researcher_controlled_sites=_env_bool("EMAIL_ALLOW_RESEARCHER_CONTROLLED_SITES", True),
            ror_enabled=_env_bool("ROR_ENABLED", True),
            crossref_enabled=_env_bool("CROSSREF_ENABLED", True),
            crossref_mailto=get_config("CROSSREF_MAILTO", "") or get_config("OPENALEX_MAILTO", "") or "",
            unpaywall_enabled=_env_bool("UNPAYWALL_ENABLED", True),
            unpaywall_email=get_config("UNPAYWALL_EMAIL", "") or get_config("OPENALEX_MAILTO", "") or "",
            write_history=_env_bool("EMAIL_WRITE_HISTORY", True),
            write_manual_review=_env_bool("EMAIL_WRITE_MANUAL_REVIEW", True),
            write_run_report=_env_bool("EMAIL_WRITE_RUN_REPORT", True),
        )
        for key, value in overrides.items():
            if value is not None and hasattr(config, key):
                setattr(config, key, value)
        return config


@dataclass
class EmailEnrichmentResult:
    email: str | None = None
    email_status: str = "not_publicly_found"
    primary_email: str | None = None
    all_public_emails: str | None = None
    accepted_email_count: int = 0
    email_confidence: int | None = None
    email_source_url: str | None = None
    email_source_type: str | None = None
    email_source_title: str | None = None
    email_found_at: str | None = None
    email_domain: str | None = None
    email_domain_matches_institution: bool | None = None
    email_identity_evidence: dict | None = None
    email_lookup_notes: str | None = None
    email_candidates: list[dict] = field(default_factory=list)
    accepted_emails: list[dict] = field(default_factory=list)
    inferred_email: str | None = None
    inferred_email_pattern: str | None = None
    institution_fields: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)

    def to_output_fields(self):
        return {
            "email": self.email,
            "primary_email": self.primary_email or self.email,
            "all_public_emails": self.all_public_emails,
            "accepted_email_count": self.accepted_email_count,
            "email_status": self.email_status,
            "email_confidence": self.email_confidence,
            "email_source_url": self.email_source_url,
            "email_source_type": self.email_source_type,
            "email_source_title": self.email_source_title,
            "email_found_at": self.email_found_at,
            "email_domain": self.email_domain,
            "email_domain_matches_institution": self.email_domain_matches_institution,
            "email_identity_evidence": json.dumps(self.email_identity_evidence or {}, ensure_ascii=False),
            "email_lookup_notes": self.email_lookup_notes,
            "email_candidates_json": json.dumps(self.email_candidates, ensure_ascii=False),
            "accepted_emails_json": json.dumps(self.accepted_emails, ensure_ascii=False),
            "inferred_email": self.inferred_email,
            "inferred_email_pattern": self.inferred_email_pattern,
            **self.institution_fields,
            **self.metrics,
        }

    @classmethod
    def from_cached(cls, data):
        result = cls()
        for key, value in (data or {}).items():
            if hasattr(result, key):
                setattr(result, key, value)
        return result

    def to_cache_dict(self):
        return asdict(self)


def email_output_defaults(status="lookup_disabled"):
    result = EmailEnrichmentResult(email_status=status)
    return result.to_output_fields()


def _env_bool(key, default):
    value = get_config(key)
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(key, default):
    try:
        return int(get_config(key, default))
    except (TypeError, ValueError):
        return default


def _env_float(key, default):
    try:
        return float(get_config(key, default))
    except (TypeError, ValueError):
        return default


def _env_list(key):
    value = get_config(key, "") or ""
    return [item.strip().lower() for item in str(value).split(",") if item.strip()]


def _email_cache_path(kind, identity):
    ensure_cache_dir()
    key = make_cache_key(f"email:{kind}", identity)
    return CACHE_DIR / f"{key}.json"


def _email_cache_get(kind, identity, ttl_days, refresh=False):
    if refresh:
        return None
    path = _email_cache_path(kind, identity)
    if not path.exists():
        return None
    max_age = max(float(ttl_days), 0) * 86400
    if max_age and datetime.datetime.now().timestamp() - path.stat().st_mtime > max_age:
        path.unlink(missing_ok=True)
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("data")
    except Exception:
        return None


def _email_cache_set(kind, identity, data):
    path = _email_cache_path(kind, identity)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"cached_at": now_iso(), "data": data}, f, ensure_ascii=False)


class SafeFetcher:
    def __init__(self, config: EmailEnrichmentConfig):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": config.user_agent})
        self._last_request_by_domain = {}
        self._robots_cache = {}
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(max(config.global_concurrency, 1))

    def normalize_url(self, url):
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise FetchBlocked("unsupported_or_missing_url_scheme")
        if parsed.username or parsed.password:
            raise FetchBlocked("url_credentials_not_allowed")
        return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", "", parsed.query, ""))

    def _host_allowed(self, url):
        parsed = urlparse(url)
        host = parsed.hostname
        if not host:
            raise FetchBlocked("missing_host")
        try:
            ip = ip_address(host.strip("[]"))
            if not ip.is_global:
                raise FetchBlocked("private_or_local_ip_rejected")
            return True
        except ValueError:
            pass

        try:
            addresses = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise FetchBlocked("dns_resolution_failed") from exc
        for info in addresses:
            resolved_ip = ip_address(info[4][0])
            if not resolved_ip.is_global:
                raise FetchBlocked("private_or_local_ip_rejected")
        return True

    def _rate_limit(self, url):
        domain = urlparse(url).hostname or ""
        with self._lock:
            last_request = self._last_request_by_domain.get(domain, 0.0)
            elapsed = time.time() - last_request
            delay = max(float(self.config.request_delay_seconds), 0.0)
            if elapsed < delay:
                sleep_for = delay - elapsed
                logger.debug("Email lookup rate limit for %s: %.2fs", domain, sleep_for)
                time.sleep(sleep_for)
            self._last_request_by_domain[domain] = time.time()

    def _robots_allowed(self, url):
        if not self.config.respect_robots:
            return True
        parsed = urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        cache_key = parsed.netloc.lower()
        if cache_key in self._robots_cache:
            parser = self._robots_cache[cache_key]
            return parser.can_fetch(self.config.user_agent, url)
        try:
            self._host_allowed(robots_url)
            response = self.session.get(
                robots_url,
                timeout=self.config.request_timeout_seconds,
                allow_redirects=False,
                headers={"User-Agent": self.config.user_agent},
            )
            parser = RobotFileParser()
            parser.set_url(robots_url)
            if response.status_code == 200:
                parser.parse(response.text.splitlines())
            else:
                parser.parse([])
            self._robots_cache[cache_key] = parser
            return parser.can_fetch(self.config.user_agent, url)
        except Exception as exc:
            logger.debug("robots.txt check skipped for %s: %s", url, exc)
            return True

    def _read_response_content(self, response, max_bytes):
        content_length = response.headers.get("content-length") or response.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > max_bytes:
                    raise FetchBlocked("content_length_exceeds_limit")
            except ValueError:
                pass

        chunks = []
        total = 0
        if hasattr(response, "iter_content"):
            iterator = response.iter_content(chunk_size=64_000)
        else:
            iterator = [getattr(response, "content", b"")]
        for chunk in iterator:
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise FetchBlocked("download_exceeds_limit")
            chunks.append(chunk)
        return b"".join(chunks)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type((requests.exceptions.RequestException,)),
    )
    def _get_once(self, url):
        self._rate_limit(url)
        response = self.session.get(
            url,
            timeout=self.config.request_timeout_seconds,
            allow_redirects=False,
            stream=True,
            headers={"User-Agent": self.config.user_agent},
        )
        if response.status_code in {429, 500, 502, 503, 504}:
            if response.status_code == 429:
                try:
                    retry_after = min(int(response.headers.get("Retry-After", "1")), 30)
                    time.sleep(retry_after)
                except ValueError:
                    pass
            raise requests.exceptions.RequestException(f"retryable_http_{response.status_code}")
        return response

    def fetch(self, url):
        normalized_url = self.normalize_url(url)
        self._host_allowed(normalized_url)
        cached = _email_cache_get(
            "fetch",
            {"url": normalized_url},
            self.config.cache_ttl_days,
            refresh=self.config.refresh_cache,
        )
        if cached is not None:
            content = base64.b64decode(cached.get("content_b64") or "") if cached.get("content_b64") else b""
            return FetchedPage(
                url=normalized_url,
                final_url=cached.get("final_url") or normalized_url,
                content_type=cached.get("content_type") or "",
                text=cached.get("text") or "",
                content=content,
                from_cache=True,
                is_pdf=bool(cached.get("is_pdf")),
                last_modified=cached.get("last_modified") or "",
            )
        if not self._robots_allowed(normalized_url):
            raise FetchBlocked("robots_txt_disallowed")

        with self._semaphore:
            current_url = normalized_url
            response = None
            for _ in range(max(self.config.redirect_limit, 0) + 1):
                self._host_allowed(current_url)
                response = self._get_once(current_url)
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location") or response.headers.get("Location")
                    if not location:
                        break
                    current_url = self.normalize_url(urljoin(current_url, location))
                    continue
                break
            else:
                raise FetchBlocked("redirect_limit_exceeded")

            if response is None:
                raise FetchBlocked("empty_response")
            if response.status_code in {401, 403, 407, 451}:
                raise FetchBlocked(f"http_access_blocked_{response.status_code}")
            if response.status_code >= 400:
                raise FetchBlocked(f"http_error_{response.status_code}")

            content_type = (response.headers.get("content-type") or response.headers.get("Content-Type") or "").split(";", 1)[0].lower()
            path = urlparse(current_url).path.lower()
            is_pdf = content_type in PDF_MIME_TYPES or path.endswith(".pdf")
            is_text = (not content_type and not is_pdf) or content_type in TEXT_MIME_TYPES or content_type.startswith("text/")
            is_vcard = content_type in VCARD_MIME_TYPES or path.endswith(".vcf")
            if is_pdf and not self.config.fetch_pdfs:
                raise FetchBlocked("pdf_fetch_disabled")
            if not is_pdf and not is_text and not is_vcard:
                raise FetchBlocked("unsupported_mime_type")

            max_bytes = self.config.max_pdf_bytes if is_pdf else self.config.max_content_bytes
            content = self._read_response_content(response, max_bytes)
            if is_pdf and b"%PDF" not in content[:1024]:
                raise FetchBlocked("invalid_pdf_header")
            encoding = getattr(response, "encoding", None) or "utf-8"
            text = "" if is_pdf else content.decode(encoding, errors="replace")
            if not is_pdf and _looks_like_captcha(text):
                raise FetchBlocked("captcha_detected")
            data = {
                "final_url": current_url,
                "content_type": content_type,
                "text": text,
                "content_b64": base64.b64encode(content).decode("ascii") if is_pdf else "",
                "is_pdf": is_pdf,
                "last_modified": response.headers.get("last-modified") or response.headers.get("Last-Modified") or "",
            }
            _email_cache_set("fetch", {"url": normalized_url}, data)
            return FetchedPage(
                url=normalized_url,
                final_url=current_url,
                content_type=content_type,
                text=text,
                content=content,
                is_pdf=is_pdf,
                last_modified=data["last_modified"],
            )


class EmailEnricher:
    def __init__(self, config: EmailEnrichmentConfig | None = None, fetcher: SafeFetcher | None = None, search_provider=None):
        self.config = config or EmailEnrichmentConfig.from_env()
        self.fetcher = fetcher or SafeFetcher(self.config)
        self.search_provider = search_provider or self._make_provider(self.config.search_provider)
        self.fallback_search_providers = [self._make_provider(name) for name in self.config.fallback_providers]
        self.institution_resolver = InstitutionResolver(
            enabled=self.config.ror_enabled,
            timeout=self.config.request_timeout_seconds,
            user_agent=self.config.user_agent,
        )
        self.crossref = CrossrefClient(
            enabled=self.config.crossref_enabled,
            mailto=self.config.crossref_mailto,
            timeout=self.config.request_timeout_seconds,
            user_agent=self.config.user_agent,
        )
        self.unpaywall = UnpaywallClient(
            enabled=self.config.unpaywall_enabled,
            email=self.config.unpaywall_email,
            timeout=self.config.request_timeout_seconds,
            user_agent=self.config.user_agent,
        )

    def _make_provider(self, provider_name):
        return get_search_provider(
            provider_name,
            api_key=self._provider_api_key(provider_name),
            timeout=self.config.request_timeout_seconds,
            user_agent=self.config.user_agent,
        )

    def _provider_api_key(self, provider_name):
        provider_name = (provider_name or "").strip().lower()
        specific = {
            "bing": get_config("BING_SEARCH_API_KEY", ""),
            "brave": get_config("BRAVE_SEARCH_API_KEY", ""),
            "serpapi": get_config("SERPAPI_API_KEY", ""),
        }.get(provider_name, "")
        return specific or self.config.search_api_key

    def enrich(self, row):
        if not self.config.enabled:
            return EmailEnrichmentResult(email_status="lookup_disabled", email_lookup_notes="Email lookup disabled")

        started_at = time.time()
        profile = build_researcher_profile(row)
        institution = self.institution_resolver.resolve(profile, row=row)
        cache_identity = {
            "professor_openalex_id": profile.professor_openalex_id,
            "professor_name": profile.professor_name,
            "university_name": profile.university_name,
            "orcid": profile.orcid,
            "source_urls": profile.source_urls,
            "paper_urls": [
                {
                    "doi": paper.get("doi"),
                    "landing_page_url": paper.get("landing_page_url"),
                    "pdf_url": paper.get("pdf_url"),
                }
                for paper in profile.paper_details[:10]
            ],
            "min_confidence": self.config.min_confidence,
            "fetch_pdfs": self.config.fetch_pdfs,
            "allow_personal_domains": self.config.allow_personal_domains,
            "infer_email_patterns": self.config.infer_email_patterns,
            "official_domains": institution.institution_official_domains,
            "second_pass": self.config.second_pass_enabled,
        }
        cached = _email_cache_get(
            "final",
            cache_identity,
            self.config.cache_ttl_days,
            refresh=self.config.refresh_cache or self.config.force_email_recheck,
        )
        if cached is not None:
            return EmailEnrichmentResult.from_cached(cached)

        logger.info(
            "Email lookup researcher=%s stage=start",
            profile.professor_openalex_id or profile.professor_name or "unknown",
        )
        notes = []
        scored_candidates = []
        metrics = self._new_metrics()
        queries = self._targeted_queries(profile, institution, second_pass=False)
        urls = self._candidate_urls(profile, institution)
        search_urls, search_count = self._search_urls(queries)
        urls.extend(search_urls)
        metrics["email_search_queries_count"] += len(queries)
        metrics["email_search_results_count"] += search_count
        urls = self._dedupe_urls(urls)
        metrics["email_candidate_urls_count"] = len(urls)
        self._inspect_urls(profile, institution, urls, scored_candidates, metrics, notes, self.config.max_pages_per_researcher)

        accepted_records = self._accepted_records(scored_candidates)
        if not accepted_records and self.config.second_pass_enabled:
            second_queries = self._targeted_queries(profile, institution, second_pass=True)[: self.config.second_pass_max_queries]
            second_urls, second_count = self._search_urls(second_queries)
            metrics["email_search_queries_count"] += len(second_queries)
            metrics["email_search_results_count"] += second_count
            second_urls = self._dedupe_urls(second_urls)
            self._inspect_urls(profile, institution, second_urls, scored_candidates, metrics, notes, self.config.second_pass_max_pages)
            accepted_records = self._accepted_records(scored_candidates)

        candidate_records = self._candidate_records(scored_candidates, accepted_records)
        metrics["email_rejected_candidates_count"] = len([item for item in candidate_records if not item.get("accepted")])
        metrics["email_accepted_candidates_count"] = len(accepted_records)
        metrics["email_search_duration_ms"] = int((time.time() - started_at) * 1000)
        best_record = self._choose_primary_record(accepted_records)

        if best_record:
            domain = email_domain(best_record["email"])
            result = EmailEnrichmentResult(
                email=best_record["email"],
                primary_email=best_record["email"],
                all_public_emails="; ".join(record["email"] for record in accepted_records),
                accepted_email_count=len(accepted_records),
                email_status=confidence_label(int(best_record.get("score") or 0)),
                email_confidence=int(best_record.get("score") or 0),
                email_source_url=best_record.get("source_url"),
                email_source_type=best_record.get("source_type"),
                email_source_title=best_record.get("source_title"),
                email_found_at=now_iso(),
                email_domain=domain,
                email_domain_matches_institution=domain_matches_institution(domain, profile.current_affiliation or profile.university_name),
                email_identity_evidence=best_record,
                email_lookup_notes=self._notes(notes, queries, metrics["email_pages_fetched"], metrics["email_pages_blocked"]),
                email_candidates=candidate_records,
                accepted_emails=accepted_records,
                institution_fields=institution.to_output_fields(),
                metrics=metrics,
            )
            logger.info(
                "Email lookup researcher=%s stage=accepted source_type=%s score=%s email=%s urls=%s queries=%s",
                profile.professor_openalex_id or profile.professor_name or "unknown",
                best_record.get("source_type"),
                best_record.get("score"),
                mask_email(best_record.get("email")),
                metrics["email_pages_fetched"],
                metrics["email_search_queries_count"],
            )
        else:
            inferred_email = None
            inferred_pattern = None
            if self.config.infer_email_patterns:
                inferred_email, inferred_pattern = infer_professional_email(profile, self._inference_domains(profile, urls, candidate_records))
            status = self._failure_status(candidate_records, metrics, notes, bool(inferred_email))
            result = EmailEnrichmentResult(
                email_status=status,
                email_lookup_notes=self._notes(notes, queries, metrics["email_pages_fetched"], metrics["email_pages_blocked"]),
                email_candidates=candidate_records,
                inferred_email=inferred_email,
                inferred_email_pattern=inferred_pattern,
                institution_fields=institution.to_output_fields(),
                metrics=metrics,
            )

        _email_cache_set("final", cache_identity, result.to_cache_dict())
        return result

    def _extract_with_cache(self, fetched: FetchedPage, source_type):
        if fetched.is_pdf:
            content_hash = hashlib.sha256(fetched.content).hexdigest()
        else:
            content_hash = hashlib.sha256((fetched.text or "").encode("utf-8", errors="ignore")).hexdigest()
        cache_identity = {"url": fetched.final_url, "content_hash": content_hash, "source_type": source_type}
        cached = _email_cache_get(
            "extract",
            cache_identity,
            self.config.cache_ttl_days,
            refresh=self.config.refresh_cache,
        )
        if cached is not None:
            return [ExtractedEmail(**item) for item in cached]

        if fetched.is_pdf:
            extracted = extract_emails_from_pdf(fetched.content, source_url=fetched.final_url, source_type=source_type)
        elif fetched.content_type in VCARD_MIME_TYPES or fetched.final_url.lower().endswith(".vcf"):
            extracted = extract_emails_from_vcard(fetched.text, source_url=fetched.final_url, source_type=source_type)
        elif fetched.content_type in {"text/plain"}:
            extracted = extract_emails_from_text(fetched.text, source_url=fetched.final_url, source_type=source_type)
        else:
            extracted = extract_emails_from_html(fetched.text, source_url=fetched.final_url, source_type=source_type)
        _email_cache_set("extract", cache_identity, [asdict(item) for item in extracted])
        return extracted

    def _new_metrics(self):
        return {
            "email_search_queries_count": 0,
            "email_search_results_count": 0,
            "email_candidate_urls_count": 0,
            "email_pages_requested": 0,
            "email_pages_fetched": 0,
            "email_pages_blocked": 0,
            "email_html_pages_parsed": 0,
            "email_pdfs_parsed": 0,
            "email_raw_candidates_count": 0,
            "email_rejected_candidates_count": 0,
            "email_accepted_candidates_count": 0,
            "email_search_duration_ms": 0,
        }

    def _inspect_urls(self, profile, institution, urls, scored_candidates, metrics, notes, max_pages):
        queue = sorted(urls, key=lambda item: (item.priority, -item.depth), reverse=True)
        seen = set()
        while queue and metrics["email_pages_requested"] < max_pages:
            candidate_url = queue.pop(0)
            normalized = normalize_candidate_url(candidate_url.url) or candidate_url.url
            if normalized in seen:
                continue
            seen.add(normalized)
            try:
                metrics["email_pages_requested"] += 1
                fetched = self.fetcher.fetch(candidate_url.url)
                metrics["email_pages_fetched"] += 1
            except FetchBlocked as exc:
                metrics["email_pages_blocked"] += 1
                logger.info(
                    "Email lookup researcher=%s stage=fetch_blocked source_type=%s reason=%s",
                    profile.professor_openalex_id or profile.professor_name or "unknown",
                    candidate_url.source_type,
                    exc,
                )
                notes.append(f"Blocked {candidate_url.source_type}: {exc}")
                continue
            except Exception as exc:
                metrics["email_pages_blocked"] += 1
                logger.warning(
                    "Email lookup researcher=%s stage=fetch_error source_type=%s error=%s",
                    profile.professor_openalex_id or profile.professor_name or "unknown",
                    candidate_url.source_type,
                    exc,
                )
                notes.append(f"Fetch error for {candidate_url.source_type}: {exc}")
                continue

            try:
                extracted = self._extract_with_cache(fetched, candidate_url.source_type)
            except Exception as exc:
                notes.append(f"Parsing error for {candidate_url.source_type}: {exc}")
                logger.debug("Email parsing failed for %s: %s", candidate_url.url, exc)
                continue

            if fetched.is_pdf:
                metrics["email_pdfs_parsed"] += 1
            elif fetched.text:
                metrics["email_html_pages_parsed"] += 1
            metrics["email_raw_candidates_count"] += len(extracted)
            page_text = fetched.text[:20_000] if fetched.text else ""
            self._score_extracted(profile, extracted, page_text, scored_candidates, fetched)

            if (
                self.config.link_traversal_enabled
                and fetched.text
                and candidate_url.depth < self.config.max_link_depth
                and self._page_is_trusted_for_traversal(profile, institution, candidate_url, fetched.text)
            ):
                child_links = extract_relevant_links(
                    fetched.text,
                    fetched.final_url,
                    profile,
                    institution,
                    max_links=self.config.max_links_per_page,
                    stay_on_trusted_domains=self.config.stay_on_trusted_domains,
                    parent_source_type=candidate_url.source_type,
                )
                for child in child_links:
                    queue.append(
                        CandidateUrl(
                            child.url,
                            child.source_type,
                            child.title,
                            child.priority,
                            candidate_url.depth + 1,
                            fetched.final_url,
                            child.provider,
                        )
                    )
                queue.sort(key=lambda item: (item.priority, -item.depth), reverse=True)

            if fetched.content_type in {"text/xml", "application/xml"} or fetched.final_url.endswith("sitemap.xml"):
                for item in extract_sitemap_urls(fetched.text, profile, institution, max_urls=self.config.max_links_per_page):
                    queue.append(CandidateUrl(item.url, item.source_type, item.title, item.priority, candidate_url.depth + 1, fetched.final_url))

    def _score_extracted(self, profile, extracted, page_text, scored_candidates, fetched):
        for candidate in extracted:
            validation = validate_email_address(
                candidate.email,
                allow_personal_domains=self.config.allow_personal_domains,
                validate_dns=self.config.validate_dns,
            )
            if not validation.valid:
                scored_candidates.append(
                    (
                        candidate,
                        None,
                        {
                            "email": validation.email or candidate.email,
                            "source_url": candidate.source_url,
                            "source_type": candidate.source_type,
                            "source_title": candidate.source_title,
                            "score": 0,
                            "name_match": False,
                            "institution_match": False,
                            "domain_match": False,
                            "paper_match": False,
                            "context": candidate.context,
                            "evidence_context": candidate.context,
                            "accepted": False,
                            "rejection_reason": validation.rejection_reason,
                        },
                    )
                )
                continue
            score = score_email_candidate(profile, candidate, page_text=page_text)
            record = candidate_to_evidence_record(candidate, score, accepted=False)
            record["page_last_modified"] = fetched.last_modified or None
            record["first_seen_at"] = now_iso()
            record["last_checked_at"] = now_iso()
            record["pdf_page_number"] = candidate.pdf_page_number
            record["pdf_context"] = candidate.pdf_context
            record["pdf_document_title"] = candidate.pdf_document_title
            if validation.domain_has_dns is False:
                record["rejection_reason"] = "domain_dns_validation_failed"
            scored_candidates.append((candidate, score, record))

    def _accepted_records(self, scored_candidates):
        best_by_email = {}
        for candidate, score, record in scored_candidates:
            if score is None or score.rejection_reason or score.score < self.config.min_confidence or not candidate.source_url:
                continue
            clean_email = clean_email_address(candidate.email)
            if not clean_email:
                continue
            accepted = dict(record)
            accepted["accepted"] = True
            accepted["rejection_reason"] = None
            current = best_by_email.get(clean_email)
            if current is None or int(accepted.get("score") or 0) > int(current.get("score") or 0):
                best_by_email[clean_email] = accepted
        records = list(best_by_email.values())
        records.sort(key=lambda item: self._primary_sort_key(item), reverse=True)
        return records

    def _candidate_records(self, scored_candidates, accepted_records):
        accepted_keys = {(record.get("email"), record.get("source_url")) for record in accepted_records}
        records = []
        for _, _, record in scored_candidates:
            record = dict(record)
            if (record.get("email"), record.get("source_url")) in accepted_keys:
                record["accepted"] = True
                record["rejection_reason"] = None
            records.append(record)
        records.sort(key=lambda item: int(item.get("score") or 0), reverse=True)
        return records[:50]

    def _choose_primary_record(self, accepted_records):
        return accepted_records[0] if accepted_records else None

    def _primary_sort_key(self, record):
        relationship_rank = {
            "current_professional": 6,
            "researcher_controlled_professional": 5,
            "historical_professional": 4,
            "lab_contact": 2,
            "department_contact": 1,
            "generic_contact": 0,
            "ambiguous": 0,
        }
        source_rank = source_priority(record.get("source_type") or "")
        generic_penalty = -5 if record.get("relationship") in {"generic_contact", "department_contact", "lab_contact"} else 0
        return (
            relationship_rank.get(record.get("relationship"), 0) + generic_penalty,
            int(record.get("score") or 0),
            source_rank,
            1 if record.get("explicit_email_label") else 0,
            record.get("email") or "",
        )

    def _candidate_urls(self, profile, institution):
        urls = []
        for column, value in profile.source_urls.items():
            for raw_url in _split_urls(value):
                source_type = _source_type_for_column(column)
                urls.append(CandidateUrl(raw_url, source_type, priority=source_priority(source_type)))

        if profile.orcid:
            orcid_url = profile.orcid if profile.orcid.startswith("http") else f"https://orcid.org/{profile.orcid.strip()}"
            urls.append(CandidateUrl(orcid_url, "orcid_record", priority=source_priority("orcid_record")))

        for paper in profile.paper_details[:10]:
            landing_page = paper.get("landing_page_url")
            pdf_url = paper.get("pdf_url")
            doi = paper.get("doi")
            if landing_page:
                urls.append(CandidateUrl(str(landing_page), "public_paper_html", paper.get("title") or "", source_priority("public_paper_html")))
            if self.config.fetch_pdfs and pdf_url:
                urls.append(CandidateUrl(str(pdf_url), "public_paper_pdf", paper.get("title") or "", source_priority("public_paper_pdf")))
            if doi:
                doi_value = normalize_doi(doi)
                if doi_value:
                    urls.append(CandidateUrl(f"https://doi.org/{quote(doi_value, safe='/')}", "publisher_page", paper.get("title") or "", source_priority("publisher_page")))
                    for item in self.crossref.urls_for_doi(doi_value) + self.unpaywall.urls_for_doi(doi_value):
                        urls.append(CandidateUrl(item.url, item.source_type, item.title, item.priority))

        for link in re.findall(r"Link:([^|;]+)", profile.recent_papers or ""):
            source_type = classify_source_url(link.strip(), institution)
            urls.append(CandidateUrl(link.strip(), source_type, priority=source_priority(source_type)))
        for doi in re.findall(r"DOI:([^|;]+)", profile.recent_papers or ""):
            doi_value = normalize_doi(doi)
            if doi_value:
                urls.append(CandidateUrl(f"https://doi.org/{quote(doi_value, safe='/')}", "publisher_page", priority=source_priority("publisher_page")))
        for domain in institution.institution_official_domains[:3]:
            urls.append(CandidateUrl(f"https://{domain}/sitemap.xml", "linked_page", priority=5))
        return self._dedupe_urls(urls)

    def _targeted_queries(self, profile, institution, second_pass=False):
        if not self._configured_search_providers() or self.config.max_queries_per_researcher <= 0:
            return []
        max_queries = self.config.second_pass_max_queries if second_pass else self.config.max_queries_per_researcher
        return build_email_search_queries(profile, institution, max_queries=max_queries, second_pass=second_pass)

    def _search_urls(self, queries):
        urls = []
        result_count = 0
        if not queries:
            return urls, result_count
        for query in queries:
            provider_items = []
            for provider in self._configured_search_providers():
                provider_items = self._search_with_provider(provider, query)
                if provider_items:
                    break
            result_count += len(provider_items)
            for item in provider_items:
                url = item.get("url")
                if url:
                    source_type = item.get("source_type") or "search_result"
                    urls.append(CandidateUrl(url, source_type, item.get("title") or "", source_priority(source_type), provider=item.get("provider") or ""))
        return urls, result_count

    def _configured_search_providers(self):
        return [provider for provider in [self.search_provider] + self.fallback_search_providers if provider and provider.configured()]

    def _search_with_provider(self, provider, query):
        cached = _email_cache_get(
            "search",
            {"provider": provider.name, "query": query},
            self.config.cache_ttl_days,
            refresh=self.config.refresh_cache,
        )
        if cached is None:
            try:
                results = provider.search(query, max_results=5)
                cached = [_search_result_to_dict(result) for result in results]
                for item in cached:
                    item["provider"] = provider.name
                _email_cache_set("search", {"provider": provider.name, "query": query}, cached)
            except Exception:
                logger.warning("Email search provider %s failed for configured query", provider.name)
                return []
        return cached or []

    def _dedupe_urls(self, urls):
        deduped = []
        seen = set()
        for item in urls:
            try:
                normalized = self.fetcher.normalize_url(normalize_candidate_url(item.url) or item.url)
            except FetchBlocked:
                continue
            if _is_disallowed_email_source(normalized):
                logger.info("Email lookup skipped low-quality source domain: %s", urlparse(normalized).hostname)
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            deduped.append(CandidateUrl(normalized, item.source_type, item.title, item.priority or source_priority(item.source_type), item.depth, item.parent_url, item.provider))
        deduped.sort(key=lambda item: item.priority, reverse=True)
        return deduped

    def _page_is_trusted_for_traversal(self, profile, institution, candidate_url, page_text):
        source_type = candidate_url.source_type or ""
        domain = domain_from_url(candidate_url.url)
        official = is_official_institution_domain(domain, institution)
        name_on_page = profile.professor_name and profile.professor_name.lower() in (page_text or "").lower()
        return name_on_page and (official or source_type.startswith("input_") or source_type in {"orcid_record", "researcher_professional_site"})

    def _failure_status(self, candidate_records, metrics, notes, inferred):
        if inferred:
            return "inferred_unverified"
        joined = "; ".join(notes).lower()
        if "robots_txt_disallowed" in joined:
            return "robots_disallowed"
        if "captcha_detected" in joined:
            return "captcha_detected"
        if "timeout" in joined:
            return "timeout"
        if "dns_resolution_failed" in joined:
            return "dns_error"
        if "unsupported_mime_type" in joined:
            return "invalid_mime_type"
        if "content_length_exceeds_limit" in joined or "download_exceeds_limit" in joined:
            return "oversized_content"
        if metrics["email_pages_blocked"] and not metrics["email_pages_fetched"]:
            return "page_blocked"
        if candidate_records:
            return "manual_review"
        if self.search_provider.name != "none" and not self.search_provider.configured():
            return "missing_search_api_key"
        return "not_publicly_found"

    def _inference_domains(self, profile, urls, candidate_records):
        domains = []
        for record in candidate_records:
            domain = record.get("email_domain")
            if domain:
                domains.append(domain)
        for item in urls:
            domain = domain_from_url(item.url)
            if domain:
                domains.append(domain)
        deduped = []
        seen = set()
        for domain in domains:
            if domain not in seen:
                seen.add(domain)
                deduped.append(domain)
        return deduped

    def _notes(self, notes, queries, inspected_urls, blocked_urls):
        parts = [
            f"queries={len(queries)}",
            f"urls_inspected={inspected_urls}",
            f"blocked_urls={blocked_urls}",
        ]
        parts.extend(notes[:5])
        return "; ".join(part for part in parts if part)


def _source_type_for_column(column):
    return {
        "profile_url": "input_profile_url",
        "faculty_url": "input_faculty_url",
        "homepage_url": "input_homepage_url",
        "email_source_url": "input_email_source_url",
    }.get(column, "input_url")


def _split_urls(value):
    urls = []
    for raw_url in re.split(r"[;,\s]+", str(value or "")):
        raw_url = raw_url.strip()
        if not raw_url:
            continue
        parsed = urlparse(raw_url)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            urls.append(raw_url)
    return urls


def _is_disallowed_email_source(url):
    parsed = urlparse(url or "")
    domain = (parsed.hostname or "").lower().strip(".")
    path = (parsed.path or "").lower()
    if domain in DISALLOWED_EMAIL_SOURCE_DOMAINS:
        return True
    if any(domain.endswith("." + blocked) for blocked in DISALLOWED_EMAIL_SOURCE_DOMAINS):
        return True
    return any(keyword in domain or keyword in path for keyword in DISALLOWED_EMAIL_SOURCE_KEYWORDS)


def _looks_like_captcha(text):
    normalized = (text or "").lower()
    return any(marker in normalized for marker in ("captcha", "recaptcha", "cf-challenge", "verify you are human", "access denied"))


def _search_result_to_dict(result):
    if hasattr(result, "__dataclass_fields__"):
        return asdict(result)
    if isinstance(result, dict):
        return dict(result)
    return {
        "url": getattr(result, "url", ""),
        "title": getattr(result, "title", ""),
        "snippet": getattr(result, "snippet", ""),
        "source_type": getattr(result, "source_type", "search_result"),
    }


def enrich_email_fields(row, config: EmailEnrichmentConfig | None = None):
    return EmailEnricher(config=config).enrich(row).to_output_fields()
