import csv
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import requests

from src import email_enrichment
from src.email_enrichment import EmailEnricher, EmailEnrichmentConfig, FetchedPage, SafeFetcher, FetchBlocked
from src.email_extractor import extract_emails_from_html
from src.email_verifier import clean_email_address, validate_email_address
from src.utils import write_csv


@pytest.fixture(autouse=True)
def isolated_email_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(email_enrichment, "CACHE_DIR", tmp_path)


class StubFetcher:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def normalize_url(self, url):
        return str(url).rstrip("/")

    def fetch(self, url):
        normalized = self.normalize_url(url)
        self.calls.append(normalized)
        page = self.pages[normalized]
        if isinstance(page, Exception):
            raise page
        return page


def html_page(url, html, content_type="text/html"):
    return FetchedPage(url=url, final_url=url, content_type=content_type, text=html)


def config(**overrides):
    base = dict(
        enabled=True,
        search_provider="none",
        search_api_key="",
        request_delay_seconds=0,
        max_pages_per_researcher=10,
        max_queries_per_researcher=0,
        fetch_pdfs=False,
        respect_robots=False,
        refresh_cache=True,
    )
    base.update(overrides)
    return EmailEnrichmentConfig(**base)


def profile(**overrides):
    base = {
        "professor_name": "Ada Lovelace",
        "university_name": "Example University",
        "current_affiliation": "Example University",
        "profile_url": "https://example.edu/faculty/ada",
        "research_topics": "Computing; Algorithms",
        "coauthors": "Bob Jones; Grace Hopper",
        "paper_details": [
            {
                "title": "Analytical Engines for Research",
                "doi": "10.1234/example",
                "landing_page_url": "https://publisher.example/paper",
            }
        ],
    }
    base.update(overrides)
    return base


def enrich_with_page(row, url, html, **config_overrides):
    fetcher = StubFetcher({url: html_page(url, html)})
    enricher = EmailEnricher(config=config(**config_overrides), fetcher=fetcher)
    return enricher.enrich(row), fetcher


def test_visible_mailto_address_is_verified_public():
    url = "https://example.edu/faculty/ada"
    html = """
    <html><title>Ada Lovelace | Example University</title>
    <body><h1>Ada Lovelace</h1><a href="mailto:Ada.Lovelace@example.edu">Email Ada</a></body></html>
    """
    result, _ = enrich_with_page(profile(), url, html)
    assert result.email == "ada.lovelace@example.edu"
    assert result.email_status == "verified_public"
    assert result.email_source_url == url
    assert result.email_confidence >= 90


def test_plain_text_email_is_extracted_and_ranked():
    url = "https://example.edu/faculty/ada"
    html = "<h1>Ada Lovelace</h1><p>Example University contact: ada.lovelace@example.edu</p>"
    result, _ = enrich_with_page(profile(), url, html)
    assert result.email == "ada.lovelace@example.edu"
    assert result.email_status in {"verified_public", "high_confidence_public"}


def test_at_dot_obfuscation_is_supported():
    candidates = extract_emails_from_html("Ada Lovelace: ada [at] cs [dot] example [dot] edu")
    assert [candidate.email for candidate in candidates] == ["ada@cs.example.edu"]


def test_multiple_emails_on_faculty_page_chooses_researcher():
    url = "https://example.edu/faculty/ada"
    html = """
    <title>Ada Lovelace | Example University</title>
    <h1>Ada Lovelace</h1>
    <p>Administrative contact: admin@example.edu</p>
    <p>Email: ada.lovelace@example.edu</p>
    """
    result, _ = enrich_with_page(profile(), url, html)
    assert result.email == "ada.lovelace@example.edu"
    assert all(candidate["email"] != "admin@example.edu" or not candidate["accepted"] for candidate in result.email_candidates)


def test_researcher_and_administrator_same_page_rejects_admin_email():
    url = "https://example.edu/faculty/ada"
    html = """
    <h1>Ada Lovelace</h1>
    <p>Department administrator Jane Admin: jane.admin@example.edu</p>
    <p>Ada Lovelace, Example University: ada.lovelace@example.edu</p>
    """
    result, _ = enrich_with_page(profile(), url, html)
    assert result.email == "ada.lovelace@example.edu"
    assert "jane.admin@example.edu" in {candidate["email"] for candidate in result.email_candidates}


def test_coauthor_email_on_paper_page_is_not_assigned_to_researcher():
    url = "https://publisher.example/paper"
    row = profile(profile_url="", faculty_url="", homepage_url="", email_source_url="")
    html = """
    <title>Analytical Engines for Research</title>
    <p>Ada Lovelace; Bob Jones</p>
    <p>Corresponding author: Bob Jones, bob.jones@example.edu</p>
    """
    result, _ = enrich_with_page(row, url, html)
    assert result.email is None
    assert result.email_status in {"manual_review", "not_found"}
    assert result.email_candidates[0]["rejection_reason"] == "candidate_context_matches_coauthor"


def test_correct_corresponding_author_mapping_accepts_named_researcher():
    url = "https://publisher.example/paper"
    row = profile(profile_url="", faculty_url="", homepage_url="", email_source_url="")
    html = """
    <title>Analytical Engines for Research</title>
    <p>Ada Lovelace; Bob Jones</p>
    <p>Corresponding author: Ada Lovelace, ada.lovelace@example.edu</p>
    <p>Bob Jones, bob.jones@example.edu</p>
    """
    result, _ = enrich_with_page(row, url, html)
    assert result.email == "ada.lovelace@example.edu"


def test_researcher_changed_institutions_old_domain_is_low_confidence():
    url = "https://old.example/faculty/ada"
    row = profile(profile_url=url, university_name="New University", current_affiliation="New University")
    html = "<h1>Ada Lovelace</h1><p>Former professor, Old Institute. Email ada.lovelace@old.example</p>"
    result, _ = enrich_with_page(row, url, html)
    assert result.email is None
    assert result.email_status == "manual_review"


def test_orcid_identity_match_can_support_candidate():
    url = "https://orcid.org/0000-0001-2345-6789"
    row = profile(profile_url="", orcid=url)
    html = "<title>Ada Lovelace ORCID</title><p>0000-0001-2345-6789 Example University ada.lovelace@example.edu</p>"
    result, _ = enrich_with_page(row, url, html)
    assert result.email == "ada.lovelace@example.edu"
    assert result.email_identity_evidence["orcid_match"] is True


def test_duplicate_names_at_different_universities_are_rejected():
    url = "https://other.edu/faculty/ada"
    row = profile(profile_url=url, university_name="Example University", current_affiliation="Example University")
    html = "<h1>Ada Lovelace</h1><p>Other University email ada.lovelace@other.edu</p>"
    result, _ = enrich_with_page(row, url, html)
    assert result.email is None
    assert result.email_status == "manual_review"


def test_generic_department_address_rejected():
    url = "https://example.edu/faculty/ada"
    html = "<h1>Ada Lovelace</h1><p>Example University department contact: info@example.edu</p>"
    result, _ = enrich_with_page(profile(), url, html)
    assert result.email is None
    assert result.email_candidates[0]["rejection_reason"] == "generic_department_or_role_address"


def test_malformed_email_rejected():
    assert clean_email_address("bad@@example..edu") is None
    assert clean_email_address("example@example.com") is None
    assert clean_email_address("avatar@example.edu.png") is None


def test_personal_email_handling_is_disabled_by_default():
    url = "https://example.edu/faculty/ada"
    html = "<h1>Ada Lovelace</h1><p>Example University email ada.lovelace@gmail.com</p>"
    result, _ = enrich_with_page(profile(), url, html)
    assert result.email is None
    assert result.email_candidates[0]["rejection_reason"] == "personal_email_domain_not_allowed"


def test_inferred_email_is_separate_and_unverified():
    url = "https://example.edu/faculty/ada"
    html = "<h1>Ada Lovelace</h1><p>Example University profile without email.</p>"
    result, _ = enrich_with_page(profile(), url, html, infer_email_patterns=True)
    assert result.email is None
    assert result.inferred_email == "ada.lovelace@example.edu"
    assert result.email_status == "inferred_unverified"


def test_low_confidence_candidate_is_not_accepted():
    url = "https://example.edu/page"
    row = profile(profile_url=url)
    html = "<p>Unrelated page: random.person@example.edu</p>"
    result, _ = enrich_with_page(row, url, html)
    assert result.email is None
    assert result.email_status == "manual_review"


def test_dns_domain_validation_failure():
    class FailingResolver:
        def resolve(self, *args, **kwargs):
            raise RuntimeError("dns failed")

    validation = validate_email_address("ada@example.invalid", validate_dns=True, resolver=FailingResolver())
    assert validation.valid is False
    assert validation.rejection_reason == "domain_dns_validation_failed"


class FakeResponse:
    def __init__(self, status_code=200, text="", content=b"", headers=None, encoding="utf-8"):
        self.status_code = status_code
        self.text = text
        self.content = content or text.encode(encoding)
        self.headers = headers or {"content-type": "text/html"}
        self.encoding = encoding

    def iter_content(self, chunk_size=64000):
        yield self.content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(self.status_code)


def public_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])


def test_timeout_and_retry(monkeypatch):
    public_dns(monkeypatch)
    cfg = config(respect_robots=False, refresh_cache=True)
    fetcher = SafeFetcher(cfg)
    calls = {"count": 0}

    def fake_get(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise requests.exceptions.Timeout("timeout")
        return FakeResponse(text="Ada Lovelace ada.lovelace@example.edu")

    monkeypatch.setattr(fetcher.session, "get", fake_get)
    page = fetcher.fetch("https://example.edu/faculty/ada")
    assert "ada.lovelace@example.edu" in page.text
    assert calls["count"] == 2


def test_robots_txt_restriction(monkeypatch):
    public_dns(monkeypatch)
    cfg = config(respect_robots=True, refresh_cache=True)
    fetcher = SafeFetcher(cfg)
    monkeypatch.setattr(fetcher.session, "get", lambda *args, **kwargs: FakeResponse(text="User-agent: *\nDisallow: /faculty"))
    with pytest.raises(FetchBlocked, match="robots_txt_disallowed"):
        fetcher.fetch("https://example.edu/faculty/ada")


def test_private_ip_ssrf_rejection():
    cfg = config(respect_robots=False, refresh_cache=True)
    fetcher = SafeFetcher(cfg)
    with pytest.raises(FetchBlocked, match="private_or_local_ip_rejected"):
        fetcher.fetch("http://127.0.0.1/faculty/ada")


def test_oversized_pdf_rejection(monkeypatch):
    public_dns(monkeypatch)
    cfg = config(respect_robots=False, fetch_pdfs=True, max_pdf_bytes=10, refresh_cache=True)
    fetcher = SafeFetcher(cfg)
    monkeypatch.setattr(
        fetcher.session,
        "get",
        lambda *args, **kwargs: FakeResponse(
            content=b"%PDF-" + b"x" * 50,
            headers={"content-type": "application/pdf", "content-length": "55"},
        ),
    )
    with pytest.raises(FetchBlocked, match="content_length_exceeds_limit"):
        fetcher.fetch("https://example.edu/paper.pdf")


def test_spreadsheet_formula_injection_protection(tmp_path):
    output = tmp_path / "out.csv"
    write_csv(str(output), [{"professor_name": "=HYPERLINK(1)", "email": "+cmd@example.edu"}], ["professor_name", "email"])
    with output.open(newline="", encoding="utf-8") as f:
        row = next(csv.DictReader(f))
    assert row["professor_name"].startswith("'=")
    assert row["email"].startswith("'+")


def test_fetch_cache_reuse(monkeypatch):
    public_dns(monkeypatch)
    cfg = config(respect_robots=False, refresh_cache=False)
    fetcher = SafeFetcher(cfg)
    calls = {"count": 0}

    def fake_get(*args, **kwargs):
        calls["count"] += 1
        return FakeResponse(text="Ada Lovelace ada.lovelace@example.edu")

    monkeypatch.setattr(fetcher.session, "get", fake_get)
    first = fetcher.fetch("https://example.edu/faculty/ada")
    second = fetcher.fetch("https://example.edu/faculty/ada")
    assert first.text == second.text
    assert second.from_cache is True
    assert calls["count"] == 1


def test_lookup_disabled_makes_no_fetch_requests():
    class RaisingFetcher(StubFetcher):
        def fetch(self, url):
            raise AssertionError("fetch should not be called")

    enricher = EmailEnricher(config=EmailEnrichmentConfig(enabled=False), fetcher=RaisingFetcher({}))
    result = enricher.enrich(profile())
    assert result.email_status == "lookup_disabled"
    assert result.email is None


def test_existing_cli_help_backward_compatibility():
    completed = subprocess.run(
        [sys.executable, "-m", "src.main", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0
    assert "enrich-professors" in completed.stdout
    assert "discover-by-university" in completed.stdout
    assert "--max-authors-per-university" in completed.stdout
