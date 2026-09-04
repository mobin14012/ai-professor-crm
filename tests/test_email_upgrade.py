import csv
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from src import email_enrichment
from src.email_discovery import build_email_search_queries, extract_relevant_links
from src.email_enrichment import EmailEnricher, EmailEnrichmentConfig, FetchedPage
from src.email_outputs import write_email_sidecars
from src.institution_resolver import InstitutionIdentity, InstitutionResolver, is_official_institution_domain
from src.researcher_identity import build_researcher_profile


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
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


class SearchProviderStub:
    def __init__(self, name, results=None, error=False):
        self.name = name
        self.results = results or []
        self.error = error
        self.queries = []

    def configured(self):
        return True

    def search(self, query, max_results=10):
        self.queries.append(query)
        if self.error:
            raise RuntimeError("provider failed")
        return self.results[:max_results]


class Result:
    def __init__(self, url, title=""):
        self.url = url
        self.title = title
        self.snippet = "Ada Lovelace ada@example.edu"
        self.source_type = "search_result"


def cfg(**overrides):
    values = dict(
        enabled=True,
        search_provider="none",
        search_api_key="",
        fallback_providers=[],
        request_delay_seconds=0,
        max_pages_per_researcher=10,
        max_queries_per_researcher=5,
        fetch_pdfs=False,
        respect_robots=False,
        refresh_cache=True,
        ror_enabled=False,
        crossref_enabled=False,
        unpaywall_enabled=False,
        second_pass_enabled=False,
    )
    values.update(overrides)
    return EmailEnrichmentConfig(**values)


def row(**overrides):
    base = {
        "professor_name": "Ada Lovelace",
        "university_name": "Example University",
        "current_affiliation": "Example University",
        "profile_url": "https://example.edu/faculty/ada",
        "research_topics": "Computing; Algorithms",
        "coauthors": "Bob Jones",
        "paper_details": [],
    }
    base.update(overrides)
    return base


def page(url, html, content_type="text/html"):
    return FetchedPage(url=url, final_url=url, content_type=content_type, text=html)


def test_ror_institution_resolution_extracts_official_domains(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None
        def json(self):
            return {
                "items": [
                    {
                        "id": "https://ror.org/123",
                        "name": "Lovelace Test University",
                        "links": ["https://www.lovelace-test.edu"],
                        "domains": ["lovelace-test.edu", "cs.lovelace-test.edu"],
                        "aliases": ["Example U"],
                        "country": {"country_name": "United States"},
                    }
                ]
            }

    monkeypatch.setattr("requests.get", lambda *args, **kwargs: Response())
    profile = build_researcher_profile(row(university_name="Lovelace Test University", current_affiliation="Lovelace Test University"))
    identity = InstitutionResolver(enabled=True).resolve(profile)
    assert identity.institution_ror_id == "https://ror.org/123"
    assert "lovelace-test.edu" in identity.institution_official_domains
    assert is_official_institution_domain("cs.lovelace-test.edu", identity)


def test_search_query_generation_uses_official_domain_and_name_variants():
    profile = build_researcher_profile(row(professor_name="Daniela L Rus"))
    institution = InstitutionIdentity(institution_official_name="MIT", institution_official_domains=["mit.edu"])
    queries = build_email_search_queries(profile, institution, max_queries=8)
    assert any(query.startswith('site:mit.edu "Daniela L Rus"') for query in queries)
    assert any("email" in query for query in queries)


def test_search_provider_fallback_discovers_official_profile():
    url = "https://example.edu/faculty/ada"
    fetcher = StubFetcher({url: page(url, "<h1>Ada Lovelace</h1><p>Email ada.lovelace@example.edu</p>")})
    enricher = EmailEnricher(config=cfg(search_provider="brave"), fetcher=fetcher, search_provider=SearchProviderStub("brave", []))
    enricher.fallback_search_providers = [SearchProviderStub("bing", [Result(url)])]
    result = enricher.enrich(row(profile_url=""))
    assert result.email == "ada.lovelace@example.edu"
    assert result.metrics["email_search_results_count"] >= 1


def test_trusted_link_traversal_follows_contact_link_only():
    root = "https://example.edu/faculty/ada"
    contact = "https://example.edu/faculty/ada/contact"
    news = "https://example.edu/news/ada"
    fetcher = StubFetcher(
        {
            root: page(root, f'<h1>Ada Lovelace</h1><a href="{contact}">Contact</a><a href="{news}">News</a>'),
            contact: page(contact, "<h1>Ada Lovelace Contact</h1><p>Email ada.lovelace@example.edu</p>"),
        }
    )
    result = EmailEnricher(config=cfg(max_link_depth=1, max_links_per_page=1), fetcher=fetcher).enrich(row(profile_url=root))
    assert result.email == "ada.lovelace@example.edu"
    assert news not in fetcher.calls


def test_off_domain_link_rejected_by_traversal():
    root = "https://example.edu/faculty/ada"
    off = "https://unrelated.edu/contact"
    profile = build_researcher_profile(row())
    institution = InstitutionIdentity(institution_official_name="Example University", institution_official_domains=["example.edu"])
    links = extract_relevant_links(f'<h1>Ada Lovelace</h1><a href="{off}">Contact</a>', root, profile, institution, stay_on_trusted_domains=True)
    assert links == []


def test_public_vcard_email_extraction():
    url = "https://example.edu/ada.vcf"
    fetcher = StubFetcher({url: page(url, "BEGIN:VCARD\nFN:Ada Lovelace\nEMAIL:ada.lovelace@example.edu\nEND:VCARD", "text/vcard")})
    result = EmailEnricher(config=cfg(), fetcher=fetcher).enrich(row(profile_url=url))
    assert result.email == "ada.lovelace@example.edu"


def test_multiple_current_professional_emails_are_preserved():
    url = "https://example.edu/faculty/ada"
    html = "<h1>Ada Lovelace</h1><p>Email: ada.lovelace@example.edu</p><p>Lab email for Ada Lovelace: ada@cs.example.edu</p>"
    result = EmailEnricher(config=cfg(), fetcher=StubFetcher({url: page(url, html)})).enrich(row(profile_url=url))
    assert result.primary_email == "ada.lovelace@example.edu"
    assert result.accepted_email_count == 2
    assert "ada@cs.example.edu" in result.all_public_emails


def test_current_email_selected_over_historical_email():
    old = "https://old.edu/ada"
    current = "https://example.edu/faculty/ada"
    fetcher = StubFetcher(
        {
            old: page(old, "<h1>Ada Lovelace</h1><p>Old University email: ada.lovelace@old.edu</p>"),
            current: page(current, "<h1>Ada Lovelace</h1><p>Example University email: ada.lovelace@example.edu</p>"),
        }
    )
    result = EmailEnricher(config=cfg(), fetcher=fetcher).enrich(
        row(profile_url=f"{old};{current}", historical_institutions="Old University")
    )
    assert result.primary_email == "ada.lovelace@example.edu"
    assert any(item["relationship"] == "historical_professional" for item in result.accepted_emails)


def test_search_snippet_alone_is_never_accepted():
    url = "https://example.edu/faculty/ada"
    fetcher = StubFetcher({url: page(url, "<h1>Ada Lovelace</h1><p>No public email here</p>")})
    enricher = EmailEnricher(config=cfg(search_provider="brave"), fetcher=fetcher, search_provider=SearchProviderStub("brave", [Result(url)]))
    result = enricher.enrich(row(profile_url=""))
    assert result.email is None
    assert result.accepted_email_count == 0


def test_email_sidecar_outputs(tmp_path):
    rows = [
        {
            "professor_name": "Ada Lovelace",
            "university_name": "Example University",
            "professor_openalex_id": "A1",
            "email": "ada.lovelace@example.edu",
            "primary_email": "ada.lovelace@example.edu",
            "email_status": "verified_public",
            "email_confidence": 95,
            "email_source_url": "https://example.edu/faculty/ada",
            "accepted_emails_json": json.dumps([{"email": "ada.lovelace@example.edu", "score": 95}]),
            "email_candidates_json": json.dumps([{"email": "other@example.edu", "score": 70, "source_url": "u", "source_type": "directory", "context": "x", "rejection_reason": "ambiguous"}]),
        }
    ]
    output = tmp_path / "crm.csv"
    write_email_sidecars(str(output), rows, previous_rows=[])
    assert (tmp_path / "email_enrichment_report.json").exists()
    assert (tmp_path / "email_manual_review.csv").exists()
    assert (tmp_path / "accepted_emails.jsonl").read_text(encoding="utf-8").strip()


def test_new_cli_flags_are_backward_compatible():
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.main",
            "--help",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert "--email-fallback-providers" in completed.stdout
    assert "--only-missing-emails" in completed.stdout
    assert "--resume" in completed.stdout


def test_streamlit_module_imports_successfully():
    completed = subprocess.run(
        [sys.executable, "-c", "import streamlit_app; print('ok')"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
