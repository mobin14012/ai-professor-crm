# OpenAlex AI/ML Professor CRM Pipeline

A data enrichment pipeline that uses the [OpenAlex API](https://openalex.org) to build a CRM of AI/ML professors and researchers for higher-study outreach planning.

**OpenAlex-first.** Core researcher, institution, paper, topic, and scoring data comes from OpenAlex. Optional public professional email enrichment is disabled by default and, when enabled, inspects only narrow public academic sources tied to the researcher.

## Features

- **Mode A (enrich-professors):** Given a known list of professors, enrich with OpenAlex metadata, research topics, recent papers, summaries, and outreach angles.
- **Mode B (discover-by-university):** Given universities and research areas, discover AI/ML researchers by analyzing works published from those institutions.
- **Optional public email discovery v2:** When explicitly enabled, resolve official institution domains, discover researcher-specific URLs through configured search APIs and trusted academic metadata, traverse trusted profile links, inspect public HTML/vCard/PDF sources, preserve multiple accepted professional emails, and write audit sidecars.

## Email Discovery Architecture

```mermaid
flowchart TD
    A[OpenAlex professor row] --> B[Researcher identity profile]
    B --> C[Institution resolution: OpenAlex + ROR + seed URLs]
    C --> D[Official domain allowlist]
    D --> E[URL discovery]
    E --> E1[Seed URLs]
    E --> E2[ORCID]
    E --> E3[DOI + Crossref + Unpaywall]
    E --> E4[Search APIs with fallback]
    E --> E5[Sitemaps]
    E --> F[Safe fetcher]
    F --> G[HTML / vCard / PDF extraction]
    G --> H[Identity scoring + relationship classification]
    H --> I[Accepted emails + manual review candidates]
    I --> J[CRM CSV/JSONL]
    I --> K[Run report + history + manual-review sidecars]
```

Email discovery remains disabled by default. Search snippets are used only to find URLs; the source page must be fetched and inspected before any email can be accepted.

## Setup

```bash
# 1. Clone and enter the project
cd openalex-professor-crm

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure API credentials
cp config.example.env config.env
# Edit config.env with your email and API key
```

### Getting an OpenAlex API Key

1. Sign up at [openalex.org](https://openalex.org) (free, 30 seconds)
2. Go to [openalex.org/settings/api](https://openalex.org/settings/api) and copy your key
3. Add it to `config.env`:
   ```
   OPENALEX_API_KEY=your_key_here
   OPENALEX_MAILTO=your.email@example.com
   ```

The `mailto` parameter is optional but recommended — it puts you in a polite queue and helps OpenAlex contact you if needed. Without an API key you get \$0.10/day free usage; with a key you get \$1/day free.

## Usage

### Mode A: Known Professor List

Prepare a CSV with these columns:

```csv
country,university_name,professor_name,research_area
United States,Massachusetts Institute of Technology,Daniela Rus,artificial intelligence
United States,Stanford University,Fei-Fei Li,computer vision
```

Optional public email source columns:

```csv
profile_url,faculty_url,homepage_url,email_source_url
```

These columns are ignored unless public email enrichment is enabled. When enabled, they are inspected first because they are the narrowest researcher-specific sources.

Run:

```bash
python src/main.py --mode enrich-professors \
  --input data/input/professors_seed.csv \
  --output data/output/openalex_professor_crm.csv
```

Run with public email enrichment enabled:

```bash
python src/main.py --mode enrich-professors \
  --input data/input/professors_seed.csv \
  --output data/output/openalex_professor_crm.csv \
  --find-public-emails \
  --email-search-provider brave \
  --email-fallback-providers bing,serpapi \
  --email-min-confidence 80 \
  --email-max-queries 10 \
  --email-max-pages 25 \
  --email-link-depth 2 \
  --second-pass \
  --fetch-email-pdfs \
  --only-missing-emails \
  --resume
```

### Mode B: University + Topic Discovery

Prepare a CSV with:

```csv
country,university_name,research_area
United States,Massachusetts Institute of Technology,artificial intelligence
United States,Stanford University,machine learning
```

Run:

```bash
python src/main.py --mode discover-by-university \
  --input data/input/universities_seed.csv \
  --output data/output/openalex_professor_crm.csv \
  --max-authors-per-university 50
```

Run discovery with public email enrichment enabled:

```bash
python src/main.py --mode discover-by-university \
  --input data/input/universities_seed.csv \
  --output data/output/openalex_professor_crm.csv \
  --find-public-emails \
  --max-authors-per-university 50
```

### Public Email Search APIs

Search is optional. The pipeline never scrapes Google search-result pages directly.

Supported providers:

- `none` inspects only existing input/OpenAlex/DOI/ORCID URLs.
- `bing` uses Bing Web Search API.
- `brave` uses Brave Search API.
- `serpapi` uses SerpAPI.

Example `config.env`:

```env
EMAIL_LOOKUP_ENABLED=false
EMAIL_SEARCH_PROVIDER=bing
EMAIL_SEARCH_API_KEY=
EMAIL_MAX_QUERIES_PER_RESEARCHER=5
EMAIL_MAX_PAGES_PER_RESEARCHER=10
EMAIL_REQUEST_DELAY_SECONDS=2
EMAIL_REQUEST_TIMEOUT_SECONDS=15
EMAIL_ALLOWED_PERSONAL_DOMAINS=false
EMAIL_FETCH_PDFS=true
EMAIL_CACHE_TTL_DAYS=30
EMAIL_USER_AGENT=OpenAlexProfessorCRM/1.2 academic-contact-enrichment
```

If no search API key is configured, email enrichment can still inspect profile URLs, ORCID records, paper landing pages, DOI URLs, and public PDFs already available from OpenAlex/input data.

### Optional Academic Metadata APIs

- ROR is used to resolve official institution names, homepages, domains, aliases, and country when `ROR_ENABLED=true`.
- Crossref is used to discover DOI publisher/resource links when `CROSSREF_ENABLED=true`. Set `CROSSREF_MAILTO` for polite usage.
- Unpaywall is used to discover open-access landing pages and public PDFs when `UNPAYWALL_ENABLED=true`. Set `UNPAYWALL_EMAIL` before enabling live use.
- These adapters are optional and non-fatal. A professor record is not failed if an adapter is unavailable.

### Simple Frontend

```bash
streamlit run streamlit_app.py
```

- Opens the bundled CRM export by default
- Adds a `Run Scraper` button for re-running the pipeline from the browser
- Adds a `DOI Lookup` box where you paste one or more DOIs and extract paper/author metadata
- Lets you run either known-professor enrichment or university discovery
- Adds a `Public Professional Email Enrichment` section with enable/disable, primary/fallback provider, confidence threshold, page limits, PDF inspection, trusted-link traversal, second-pass recovery, resume/only-missing/retry-error controls, personal-domain handling, inference, cache refresh, progress, diagnostics, and evidence downloads
- Lets you use sample input CSVs or upload a fresh scraper input CSV
- Lets you upload a CSV, JSONL, or XLSX export
- Shows only the focused professor-paper-topic output
- Lets you search, filter, and download the focused table as XLSX or CSV

Frontend export columns:

```csv
country,professor_name,professor_university,paper_name,paper_year,paper_description,short_description,research_topic,paper_keywords,what_was_scraped,paper_doi,paper_link,possible_research_gap
```

The frontend export is paper metadata only. It does not include the full paper text.

DOI lookup export columns:

```csv
country,professor_name,professor_university,professor_email,paper_name,paper_year,paper_description,short_description,research_topic,paper_keywords,paper_doi,paper_link,possible_research_gap,email_source_url
```

The DOI lookup uses OpenAlex by DOI. Researcher email is only attempted from the DOI/paper landing page when the checkbox is enabled; it does not search or harvest the whole web.

## Output Fields (69 columns)

| Field | Description | Source |
|---|---|---|
| `country` | Country from institution metadata | OpenAlex Institution |
| `university_name` | University display name | OpenAlex Institution |
| `institution_openalex_id` | OpenAlex institution ID | OpenAlex |
| `institution_openalex_url` | OpenAlex institution URL | OpenAlex |
| `department` | Department (not available from OpenAlex) | `null` |
| `professor_name` | Author display name | OpenAlex Author |
| `professor_openalex_id` | OpenAlex author ID | OpenAlex |
| `professor_openalex_url` | OpenAlex author URL | OpenAlex |
| `orcid` | ORCID iD if available | OpenAlex Author |
| `google_scholar_url` | Not available from OpenAlex | `null` |
| `linkedin_url` | Not available from OpenAlex | `null` |
| `email` | Public professional email only when accepted above the configured confidence threshold | Public academic source |
| `primary_email` | Backward-compatible selected primary email, same value as `email` | Email discovery |
| `all_public_emails` | All accepted public professional emails separated by semicolons | Email discovery |
| `accepted_email_count` | Number of accepted professional emails | Email discovery |
| `current_affiliation` | Last known institution | OpenAlex Author |
| `works_count` | Total works count | OpenAlex Author |
| `cited_by_count` | Total citations | OpenAlex Author |
| `h_index` | h-index if available | OpenAlex summary_stats |
| `i10_index` | i10-index if available | OpenAlex summary_stats |
| `research_topics` | Research topics/concepts | OpenAlex Author topics/x_concepts |
| **`coauthors`** | Up to 50 recent coauthor names (semicolon-separated) | Extracted from works `authorships` |
| **`publication_years`** | Sorted unique publication years of recent works | Extracted from works |
| `recent_papers` | Last 10 papers with title, year, DOI, landing page URL, OA status | OpenAlex Works |
| **`paper_details`** | Structured paper metadata (title, year, DOI, links, OA, citations) — best consumed from JSONL | OpenAlex Works |
| `latest_paper_year` | Most recent publication year | OpenAlex Works |
| `latest_paper_title` | Most recent paper title | OpenAlex Works |
| `top_venues` | Most frequent publication venues | OpenAlex Works |
| `ai_ml_relevance_score` | Score 0-100 based on AI/ML alignment | Computed (see scoring.py) |
| `paper_summaries` | Text summary of recent work | Generated from titles/abstracts |
| `possible_research_gap` | Cautious gap analysis from metadata | AI-generated from OpenAlex data |
| `outreach_angle` | Suggested outreach approach | Generated from recent papers |
| `data_source` | Always "OpenAlex" | — |
| `last_checked_at` | ISO timestamp of enrichment | — |
| `confidence_score` | Identity match confidence 0-100 | Computed |
| `notes` | Warnings about data quality | — |
| `email_status` | `verified_public`, `high_confidence_public`, `manual_review`, `not_found`, `source_blocked`, `lookup_disabled`, `inferred_unverified`, or `error` | Email enrichment |
| `email_confidence` | Deterministic email identity score 0-100 | Email enrichment |
| `email_source_url` | Public page/PDF/ORCID/DOI URL where the accepted email was found | Email enrichment |
| `email_source_type` | Source category such as `input_faculty_url`, `orcid_record`, `paper_landing_page`, `public_pdf`, or `search_result` | Email enrichment |
| `email_source_title` | Page title or PDF label used for audit context | Email enrichment |
| `email_found_at` | ISO timestamp for accepted email selection | Email enrichment |
| `email_domain` | Accepted email domain | Email enrichment |
| `email_domain_matches_institution` | Whether the domain matches the institution or academic domain expectation | Email enrichment |
| `email_identity_evidence` | JSON evidence flags for name, institution, ORCID, paper, DOI, local-part, and penalty signals | Email enrichment |
| `email_lookup_notes` | Bounded audit notes such as query count, inspected URLs, blocked URLs, and fetch/parser issues | Email enrichment |
| `email_candidates_json` | Structured candidate evidence with truncated context and rejection reasons | Email enrichment |
| `accepted_emails_json` | Structured evidence for every accepted public professional email | Email discovery |
| `inferred_email` | Optional unverified pattern suggestion only; never treated as found or verified | Email inference |
| `inferred_email_pattern` | Pattern used for the optional inferred suggestion | Email inference |
| `institution_ror_id` | Resolved ROR identifier when available | ROR/OpenAlex/seed URLs |
| `institution_official_name` | Resolved official institution name | ROR/OpenAlex/seed URLs |
| `institution_alternative_names` | Resolved aliases/acronyms | ROR |
| `institution_homepage_url` | Resolved institutional homepage | ROR/seed URLs |
| `institution_official_domains` | Semicolon-separated official/verified institution domains | ROR/seed URLs/known mappings |
| `institution_country` | Institution country from resolution | ROR/OpenAlex |
| `institution_resolution_confidence` | Deterministic institution confidence score | Computed |
| `email_search_queries_count` | Number of search queries issued for this professor | Diagnostics |
| `email_search_results_count` | Search results returned across providers | Diagnostics |
| `email_candidate_urls_count` | Unique candidate URLs considered | Diagnostics |
| `email_pages_requested` | Pages requested by safe fetcher | Diagnostics |
| `email_pages_fetched` | Pages successfully fetched | Diagnostics |
| `email_pages_blocked` | Pages blocked by robots, security, HTTP, MIME, timeout, or size rules | Diagnostics |
| `email_html_pages_parsed` | HTML/text/vCard pages parsed | Diagnostics |
| `email_pdfs_parsed` | PDF documents parsed | Diagnostics |
| `email_raw_candidates_count` | Raw email candidates extracted before scoring | Diagnostics |
| `email_rejected_candidates_count` | Candidate emails rejected or below threshold | Diagnostics |
| `email_accepted_candidates_count` | Accepted public professional emails | Diagnostics |
| `email_search_duration_ms` | Email discovery duration for the professor | Diagnostics |

**Bold** rows are new additions in v1.1.

### Paper Details (JSONL)

The `paper_details` field (best used from the JSONL output) is a structured list with per-paper:

- `title`, `year`, `doi` — paper identity
- `landing_page_url` — link to the paper on its publisher/repository site
- `pdf_url` — direct PDF link if open access
- `is_oa`, `oa_status` — open access status (green, gold, hybrid, bronze, closed)
- `cited_by_count` — citation count from OpenAlex

The `papers.jsonl` output file contains a flat version with one line per paper.

### Email Candidate Evidence

The `email_candidates_json` field stores only enough surrounding context to audit the decision. Example:

```json
[
  {
    "email": "researcher@university.edu",
    "source_url": "https://university.edu/faculty/researcher",
    "source_type": "input_faculty_url",
    "source_title": "Professor Name - University",
    "score": 96,
    "name_match": true,
    "institution_match": true,
    "domain_match": true,
    "paper_match": false,
    "context": "Professor Name Email: researcher@university.edu",
    "accepted": true,
    "rejection_reason": null
  }
]
```

### Accepted Email Evidence

`accepted_emails_json` stores every accepted address. The primary `email` field is selected from this list using relationship, score, and source priority.

Relationships:

- `current_professional`
- `historical_professional`
- `researcher_controlled_professional`
- `department_contact`
- `lab_contact`
- `generic_contact`
- `ambiguous`
- `rejected`

Confidence labels:

- `verified_public`: 90-100
- `high_confidence_public`: 80-89
- `manual_review`: 65-79
- `rejected`: below 65

Sidecar outputs written next to the CRM output:

- `email_enrichment_report.json`
- `email_manual_review.csv`
- `email_history.jsonl`
- `accepted_emails.jsonl`
- `rejected_email_candidates.jsonl`

Manual-review rows are never silently promoted. Keep decisions separate and rerun with resume/only-missing options.

## Limitations

- **LinkedIn, Google Scholar, department** are always `null` — OpenAlex does not provide these.
- **OpenAlex does not normally provide researcher emails.** Emails come from separate public academic sources when public email enrichment is enabled.
- **Email results can be outdated.** Faculty pages, ORCID records, PDFs, and publisher pages may lag current affiliations.
- **Email identity matching is imperfect.** Review `email_candidates_json`, `email_identity_evidence`, and `email_source_url` before outreach.
- **Search is narrow and optional.** Search APIs are used only when configured and limited by per-researcher query/page settings.
- **Some emails remain blank.** This can mean no public professional email was found, pages were blocked, a search API key was missing, or identity evidence was ambiguous. Check `email_status`, `email_lookup_notes`, diagnostics fields, and sidecar reports.
- **Inferred emails are suggestions only.** They are stored in `inferred_email`, labeled `inferred_unverified`, and require human verification.
- **Author disambiguation** is imperfect. If multiple OpenAlex profiles match a name, confidence score is lowered.
- **Research gaps** are generated from titles and abstracts only. Verify with full papers before using.
- **Abstract reconstruction** uses `abstract_inverted_index` — not all papers have abstracts.
- **h-index and i10-index** depend on OpenAlex's `summary_stats` and may not match Google Scholar.
- **Coauthors** are limited to 50 per professor and extracted only from the 10 most recent works fetched. Not a full coauthor network.
- **publication_years** reflects only the 10 recent papers fetched, not the professor's full career.
- **Free API tier**: ~\$0.10/day without key, \$1/day with free key. Large queries may exhaust the daily budget.

## Ethical Notes

- This tool is for **legitimate academic outreach and research collaboration**.
- Do not use for spam, unsolicited mass emailing, or any harassing purpose.
- Outreach should be respectful, student-level, and focused on learning and contribution.
- Public availability of an email address does not imply permission for bulk marketing.
- Collect only publicly visible professional academic emails that clearly belong to the correct researcher.
- Do not bypass login pages, CAPTCHAs, paywalls, access controls, robots.txt restrictions, rate limits, or website terms.
- Do not use SMTP probing, mailbox enumeration, guessed emails, leaked databases, people-search sites, lead databases, or data brokers.
- Review addresses before outreach, especially `manual_review` and all `inferred_unverified` suggestions.
- OpenAlex data is CC0 licensed — attribution is appreciated but not required.
- All gap analysis is clearly labeled as AI-generated from metadata; verify before citing.

## Email Enrichment Safety Controls

- Only `http` and `https` URLs are fetched.
- Localhost, private, loopback, reserved, multicast, link-local, and cloud-metadata IP ranges are rejected before fetches and redirects.
- Fetches use a descriptive user agent, timeouts, redirect limits, MIME checks, content-size limits, PDF-size limits, per-domain rate limiting, retry with exponential backoff, and robots.txt checks.
- HTML is parsed safely from public page content; PDFs are size-limited and parsed defensively.
- Search results, fetched content, parsed candidates, PDF extraction output, and final researcher email decisions are cached under `data/cache`.
- Resume modes preserve stronger existing accepted evidence and only replace the primary email when new evidence is stronger.
- CSV/XLSX exports escape spreadsheet-formula prefixes (`=`, `+`, `-`, `@`).
- Logs mask accepted email addresses and never print API keys.

## Troubleshooting

- If `email_status=lookup_disabled`, enable `--find-public-emails` or set `EMAIL_LOOKUP_ENABLED=true`.
- If no search results are used, confirm `EMAIL_SEARCH_PROVIDER` is not `none` and `EMAIL_SEARCH_API_KEY` is set.
- If many URLs are blocked, check `email_lookup_notes` for robots.txt, HTTP status, MIME type, private-IP, redirect, timeout, or size-limit reasons.
- If PDFs are skipped, confirm `EMAIL_FETCH_PDFS=true` and install `pypdf` from `requirements.txt`.
- If an email is not accepted, inspect `email_candidates_json` and lower `--email-min-confidence` only if you intend to manually review the result.
- Use `--refresh-email-cache` when rechecking pages after source updates.

## Project Structure

```
.
├── config.example.env      # Configuration template
├── requirements.txt        # Python dependencies
├── README.md
├── streamlit_app.py          # Simple CRM viewer
├── data/
│   ├── input/
│   │   ├── professors_seed.csv    # Sample known professors
│   │   └── universities_seed.csv  # Sample universities
│   ├── output/                    # Generated CSVs & JSONLs
│   └── cache/                     # API response cache (auto-created)
├── src/
│   ├── main.py                   # CLI entry point
│   ├── openalex_client.py        # OpenAlex API client with caching
│   ├── enrich_professors.py      # Mode A: known professor enrichment
│   ├── discover_authors.py       # Mode B: topic-based discovery
│   ├── summarize.py              # Abstract reconstruction & summarization
│   ├── scoring.py                # AI/ML relevance & confidence scoring
│   ├── email_enrichment.py       # Public email orchestration, safe fetching, caching
│   ├── email_extractor.py        # Visible text/mailto/metadata/PDF extraction
│   ├── email_verifier.py         # Syntax/domain/nonintrusive validation
│   ├── researcher_identity.py    # Identity profile and deterministic scoring
│   ├── search_providers/         # Bing, Brave, SerpAPI provider adapters
│   ├── schema.py                 # Shared CRM column order
│   └── utils.py                  # Shared utilities
```

## Dependencies

- `requests` — HTTP client
- `python-dotenv` — environment configuration
- `pandas` — data loading and filtering in the frontend
- `streamlit` — simple web UI
- `tenacity` — retry logic with exponential backoff
- `beautifulsoup4` — safe HTML parsing for public pages
- `pypdf` — bounded public PDF text extraction
- `dnspython` — optional nonintrusive DNS/MX domain validation
- `pytest` — unit and integration tests
