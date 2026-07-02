# OpenAlex AI/ML Professor CRM Pipeline

A data enrichment pipeline that uses the [OpenAlex API](https://openalex.org) to build a CRM of AI/ML professors and researchers for higher-study outreach planning.

**OpenAlex-only (v1).** No Google Scholar, LinkedIn, university websites, or other scrapers. All data comes from OpenAlex. Fields unavailable from OpenAlex are set to `null`.

## Features

- **Mode A (enrich-professors):** Given a known list of professors, enrich with OpenAlex metadata, research topics, recent papers, summaries, and outreach angles.
- **Mode B (discover-by-university):** Given universities and research areas, discover AI/ML researchers by analyzing works published from those institutions.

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

Run:

```bash
python src/main.py --mode enrich-professors \
  --input data/input/professors_seed.csv \
  --output data/output/openalex_professor_crm.csv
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

## Output Fields (33 columns)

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
| `email` | Not available from OpenAlex | `null` |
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

**Bold** rows are new additions in v1.1.

### Paper Details (JSONL)

The `paper_details` field (best used from the JSONL output) is a structured list with per-paper:

- `title`, `year`, `doi` — paper identity
- `landing_page_url` — link to the paper on its publisher/repository site
- `pdf_url` — direct PDF link if open access
- `is_oa`, `oa_status` — open access status (green, gold, hybrid, bronze, closed)
- `cited_by_count` — citation count from OpenAlex

The `papers.jsonl` output file contains a flat version with one line per paper.

## Limitations

- **Email, LinkedIn, Google Scholar, department** are always `null` — OpenAlex does not provide these.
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
- OpenAlex data is CC0 licensed — attribution is appreciated but not required.
- All gap analysis is clearly labeled as AI-generated from metadata; verify before citing.

## Project Structure

```
.
├── config.example.env      # Configuration template
├── requirements.txt        # Python dependencies
├── README.md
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
│   └── utils.py                  # Shared utilities
```

## Dependencies

- `requests` — HTTP client
- `python-dotenv` — environment configuration
- `tenacity` — retry logic with exponential backoff
