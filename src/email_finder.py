from urllib.parse import urlparse

from src.email_enrichment import EmailEnricher, EmailEnrichmentConfig
from src.email_extractor import extract_emails_from_html as extract_email_candidates_from_html
from src.email_extractor import normalize_obfuscated_email_text
from src.email_verifier import clean_email_address

URL_COLUMNS = (
    "email_source_url",
    "profile_url",
    "faculty_url",
    "homepage_url",
    "personal_website",
    "website",
    "url",
)


def clean_email(value):
    return clean_email_address(value)


def extract_emails_from_html(page_html):
    return sorted({candidate.email for candidate in extract_email_candidates_from_html(page_html)})


def candidate_urls(row):
    urls = []
    seen = set()
    for column in URL_COLUMNS:
        value = (row.get(column) or "").strip()
        if not value:
            continue
        for raw_url in value.replace(";", " ").replace(",", " ").split():
            parsed = urlparse(raw_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                continue
            normalized = raw_url.rstrip("/")
            if normalized not in seen:
                seen.add(normalized)
                urls.append(normalized)
    return urls


def score_email(email, professor_name, university_name):
    local_part, _, domain = (email or "").partition("@")
    score = 0
    for token in professor_name.lower().replace("-", " ").split():
        if len(token) > 1 and token in local_part.lower():
            score += 3
    for token in university_name.lower().replace("-", " ").split():
        if len(token) > 2 and token in domain.lower():
            score += 1
    return score


def choose_best_email(emails, professor_name, university_name):
    if not emails:
        return None
    return max(
        emails,
        key=lambda email: (
            score_email(email, professor_name, university_name),
            -len(email),
            email,
        ),
    )


def find_public_email(row, timeout=12):
    return _find_public_email_from_row(row, timeout=timeout)


def find_public_email_from_urls(urls, professor_name="", university_name="", timeout=12):
    row = {
        "professor_name": professor_name,
        "university_name": university_name,
        "profile_url": ";".join(urls or []),
    }
    return _find_public_email_from_row(row, timeout=timeout)


def _find_public_email_from_row(row, timeout=12):
    config = EmailEnrichmentConfig.from_env(
        enabled=True,
        search_provider="none",
        search_api_key="",
        request_timeout_seconds=timeout,
        max_pages_per_researcher=max(len(candidate_urls(row)), 1),
        min_confidence=75,
        fetch_pdfs=False,
        infer_email_patterns=False,
    )
    enricher = EmailEnricher(config=config)
    result = enricher.enrich(row)
    return result.email, result.email_source_url
