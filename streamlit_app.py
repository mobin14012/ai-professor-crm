from __future__ import annotations

import ast
import io
import json
import re
from dataclasses import replace
from pathlib import Path

import pandas as pd
import streamlit as st

from src.doi_lookup import DOI_RESULT_FIELDS, doi_lookup_rows, parse_dois
from src.discover_authors import run_discover_by_university
from src.email_enrichment import EmailEnrichmentConfig
from src.enrich_professors import run_enrich_professors
from src.schema import CRM_FIELDS
from src.utils import escape_spreadsheet_cell, load_env, setup_logging


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_XLSX = BASE_DIR / "data" / "output" / "openalex_professor_crm.xlsx"
DEFAULT_CSV = BASE_DIR / "data" / "output" / "openalex_professor_crm.csv"
DEFAULT_JSONL = BASE_DIR / "data" / "output" / "openalex_professor_crm.jsonl"
FRONTEND_INPUT = BASE_DIR / "data" / "input" / "frontend_scrape_input.csv"
PROFESSORS_SEED = BASE_DIR / "data" / "input" / "professors_seed.csv"
UNIVERSITIES_SEED = BASE_DIR / "data" / "input" / "universities_seed.csv"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SEARCH_COLUMNS = [
    "country",
    "university_name",
    "professor_name",
    "current_affiliation",
    "research_topics",
    "coauthors",
    "publication_years",
    "recent_papers",
    "paper_details",
    "latest_paper_title",
    "top_venues",
    "paper_summaries",
    "possible_research_gap",
    "outreach_angle",
    "email",
    "email_status",
    "email_confidence",
    "email_source_url",
    "inferred_email",
    "notes",
]
TOPIC_VIEW_FIELDS = [
    "country",
    "professor_name",
    "professor_university",
    "paper_name",
    "paper_year",
    "paper_description",
    "short_description",
    "research_topic",
    "paper_keywords",
    "what_was_scraped",
    "paper_doi",
    "paper_link",
    "possible_research_gap",
]


st.set_page_config(
    page_title="OpenAlex CRM",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 2rem;
        max-width: 1600px;
    }
    .stApp {
        background: #faf8f3;
        color: #171717;
    }
    h1, h2, h3, p, span, label, div[data-testid="stMarkdownContainer"] {
        color: #171717;
    }
    section[data-testid="stSidebar"] {
        background: #f3eee4;
        border-right: 1px solid rgba(0, 0, 0, 0.06);
    }
    section[data-testid="stSidebar"] * {
        color: #171717;
    }
    div[data-testid="stMetric"] {
        background: rgba(255, 255, 255, 0.8);
        border: 1px solid rgba(0, 0, 0, 0.07);
        border-radius: 14px;
        padding: 0.9rem 1rem;
    }
    div[data-testid="stDataFrame"] {
        border: 1px solid rgba(0, 0, 0, 0.08);
        border-radius: 14px;
        overflow: hidden;
    }
    .stButton button, .stDownloadButton button,
    section[data-testid="stSidebar"] .stButton button,
    section[data-testid="stSidebar"] .stDownloadButton button {
        background: #9a3412 !important;
        color: #ffffff !important;
        border: 1px solid #7c2d12 !important;
        border-radius: 10px !important;
        box-shadow: 0 2px 0 rgba(124, 45, 18, 0.35) !important;
        font-weight: 700 !important;
    }
    .stButton button:hover, .stDownloadButton button:hover,
    section[data-testid="stSidebar"] .stButton button:hover,
    section[data-testid="stSidebar"] .stDownloadButton button:hover {
        background: #7c2d12 !important;
        color: #ffffff !important;
        border-color: #431407 !important;
    }
    .stButton button:active, .stDownloadButton button:active,
    .stButton button:focus, .stDownloadButton button:focus,
    section[data-testid="stSidebar"] .stButton button:active,
    section[data-testid="stSidebar"] .stButton button:focus,
    section[data-testid="stSidebar"] .stDownloadButton button:active,
    section[data-testid="stSidebar"] .stDownloadButton button:focus {
        background: #431407 !important;
        color: #ffffff !important;
        border-color: #431407 !important;
        outline: 3px solid rgba(180, 83, 9, 0.32) !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_data(show_spinner=False)
def parse_dataset(file_bytes: bytes, filename: str) -> pd.DataFrame:
    name = filename.lower()
    if name.endswith(".xlsx"):
        frame = pd.read_excel(io.BytesIO(file_bytes), dtype=str, keep_default_na=False)
    elif name.endswith(".jsonl"):
        rows = []
        text = file_bytes.decode("utf-8-sig")
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
        frame = pd.DataFrame.from_records(rows)
    elif name.endswith(".csv"):
        frame = pd.read_csv(io.StringIO(file_bytes.decode("utf-8-sig")), dtype=str, keep_default_na=False)
    else:
        frame = pd.DataFrame()

    for column in CRM_FIELDS:
        if column not in frame.columns:
            frame[column] = ""

    return frame.reindex(columns=CRM_FIELDS)


def load_default_dataset() -> tuple[pd.DataFrame, str]:
    for path in (DEFAULT_CSV, DEFAULT_XLSX, DEFAULT_JSONL):
        if path.exists():
            return parse_dataset(path.read_bytes(), path.name), path.name
    return pd.DataFrame(columns=CRM_FIELDS), ""


def dataframe_to_xlsx_bytes(frame: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        spreadsheet_safe_frame(frame).to_excel(writer, sheet_name="CRM", index=False)
    buffer.seek(0)
    return buffer.read()


def spreadsheet_safe_frame(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.apply(lambda column: column.map(escape_spreadsheet_cell))


def dataframe_to_csv_bytes(frame: pd.DataFrame) -> bytes:
    return spreadsheet_safe_frame(frame).to_csv(index=False).encode("utf-8-sig")


def save_uploaded_input(uploaded_file) -> Path:
    FRONTEND_INPUT.parent.mkdir(parents=True, exist_ok=True)
    FRONTEND_INPUT.write_bytes(uploaded_file.getvalue())
    return FRONTEND_INPUT


def write_default_xlsx() -> None:
    if not DEFAULT_CSV.exists():
        return
    frame = parse_dataset(DEFAULT_CSV.read_bytes(), DEFAULT_CSV.name)
    DEFAULT_XLSX.write_bytes(dataframe_to_xlsx_bytes(frame))


def run_scraper(
    mode: str,
    input_path: Path,
    max_authors: int,
    email_config: EmailEnrichmentConfig,
    progress_callback=None,
    should_cancel=None,
) -> None:
    load_env()
    setup_logging()
    DEFAULT_CSV.parent.mkdir(parents=True, exist_ok=True)

    if mode == "enrich-professors":
        run_enrich_professors(
            str(input_path),
            str(DEFAULT_CSV),
            email_config=email_config,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
    else:
        run_discover_by_university(
            str(input_path),
            str(DEFAULT_CSV),
            max_authors_per_university=max_authors,
            email_config=email_config,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
    write_default_xlsx()


def doi_rows_to_frame(rows) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    for column in DOI_RESULT_FIELDS:
        if column not in frame.columns:
            frame[column] = ""
    return frame.reindex(columns=DOI_RESULT_FIELDS)


def build_search_mask(frame: pd.DataFrame, query: str) -> pd.Series:
    query = query.strip()
    if not query:
        return pd.Series(True, index=frame.index)

    searchable = frame[SEARCH_COLUMNS].fillna("").astype(str).agg(" ".join, axis=1).str.lower()
    return searchable.str.contains(query.lower(), na=False, regex=False)


def parse_paper_details(value):
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, str) or not value.strip():
        return []

    raw_value = value.strip()
    for parser in (json.loads, ast.literal_eval):
        try:
            parsed = parser(raw_value)
        except (ValueError, SyntaxError, json.JSONDecodeError):
            continue
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]

    return []


def parse_recent_papers(value):
    if not isinstance(value, str) or not value.strip():
        return []

    papers = []
    for paper_text in value.split(" ;; "):
        paper_text = paper_text.strip()
        if not paper_text:
            continue

        first_part = paper_text.split(" | ", 1)[0]
        title = first_part
        year = ""
        year_match = re.search(r"\((\d{4})\)\s*$", first_part)
        if year_match:
            year = year_match.group(1)
            title = first_part[: year_match.start()].strip()

        doi_match = re.search(r"DOI:([^|]+)", paper_text)
        link_match = re.search(r"Link:([^|]+)", paper_text)
        papers.append(
            {
                "title": title,
                "year": year,
                "doi": doi_match.group(1).strip() if doi_match else "",
                "landing_page_url": link_match.group(1).strip() if link_match else "",
            }
        )
    return papers


def paper_rows_from_record(record):
    details = parse_paper_details(record.get("paper_details"))
    if details:
        return details
    return parse_recent_papers(record.get("recent_papers"))


def choose_paper_topic(record, paper):
    paper_topic = str(paper.get("paper_topic") or "").strip()
    if paper_topic:
        return paper_topic

    paper_keywords = paper.get("keywords") or []
    if isinstance(paper_keywords, str):
        paper_keywords = [keyword.strip() for keyword in re.split(r"[;,]", paper_keywords) if keyword.strip()]
    if paper_keywords:
        return str(paper_keywords[0]).strip()

    topic_text = record.get("research_topics") or ""
    topics = [topic.strip() for topic in str(topic_text).split(";") if topic.strip()]
    if not topics:
        return "AI/ML research topic"

    title = str(paper.get("title") or "").lower()
    for topic in topics:
        topic_words = [word for word in re.split(r"[^a-z0-9]+", topic.lower()) if len(word) > 3]
        if any(word in title for word in topic_words):
            return topic
    return topics[0]


def paper_keywords(record, paper, topic):
    keywords = paper.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [keyword.strip() for keyword in re.split(r"[;,]", keywords) if keyword.strip()]
    if not keywords:
        keywords = [keyword.strip() for keyword in str(record.get("research_topics") or "").split(";") if keyword.strip()]
    if topic and topic not in keywords:
        keywords.insert(0, topic)
    return "; ".join(dict.fromkeys(str(keyword).strip() for keyword in keywords if str(keyword).strip()))


def paper_description(record, paper, topic):
    description = str(paper.get("description") or "").strip()
    if description:
        return description

    return (
        "No per-paper abstract/description is available in this export. "
        f"This row was built from OpenAlex metadata: title, year, DOI/link, keywords/topic, and gap analysis. The selected research topic is {topic}."
    )


def short_description(description, topic):
    clean_description = re.sub(r"\s+", " ", str(description or "")).strip()
    if not clean_description:
        return f"Short topic summary: {topic}."
    if len(clean_description) <= 220:
        return clean_description
    return clean_description[:217].rsplit(" ", 1)[0] + "..."


def describe_gap(record, topic):
    gap = str(record.get("possible_research_gap") or "").strip()
    if gap:
        return gap
    return f"Possible gap for {topic}: available OpenAlex metadata does not clearly show real-world evaluation, low-resource testing, robustness, or fairness analysis."


def build_topic_view(frame: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for _, record in frame.fillna("").iterrows():
        papers = paper_rows_from_record(record)
        if not papers:
            paper_title = record.get("latest_paper_title") or ""
            if paper_title:
                papers = [{"title": paper_title, "year": record.get("latest_paper_year") or ""}]

        for paper in papers:
            paper_title = str(paper.get("title") or "").strip()
            if not paper_title:
                continue
            topic = choose_paper_topic(record, paper)
            description = paper_description(record, paper, topic)
            keywords = paper_keywords(record, paper, topic)
            rows.append(
                {
                    "country": record.get("country") or "",
                    "professor_name": record.get("professor_name") or "",
                    "professor_university": record.get("university_name") or record.get("current_affiliation") or "",
                    "paper_name": paper_title,
                    "paper_year": paper.get("year") or "",
                    "paper_description": description,
                    "short_description": short_description(description, topic),
                    "research_topic": topic,
                    "paper_keywords": keywords,
                    "what_was_scraped": record.get("data_source") or "OpenAlex",
                    "paper_doi": paper.get("doi") or "",
                    "paper_link": paper.get("landing_page_url") or paper.get("pdf_url") or "",
                    "possible_research_gap": describe_gap(record, topic),
                }
            )

    return pd.DataFrame(rows, columns=TOPIC_VIEW_FIELDS)


def main() -> None:
    st.sidebar.title("OpenAlex CRM")

    if "doi_lookup_rows" not in st.session_state:
        st.session_state.doi_lookup_rows = []

    st.sidebar.subheader("Run Scraper")
    scraper_mode = st.sidebar.selectbox(
        "Mode",
        ["enrich-professors", "discover-by-university"],
        format_func=lambda value: "Known professor list" if value == "enrich-professors" else "Discover by university",
    )
    scraper_input_source = st.sidebar.radio(
        "Input",
        ["Sample CSV", "Upload CSV"],
        horizontal=True,
    )
    scraper_input_upload = None
    if scraper_input_source == "Upload CSV":
        scraper_input_upload = st.sidebar.file_uploader(
            "Scraper input CSV",
            type=["csv"],
            key="scraper_input_csv",
            help="Mode A needs country, university_name, professor_name, research_area. Mode B needs country, university_name, research_area.",
        )
    max_authors = st.sidebar.number_input(
        "Max authors per university",
        min_value=1,
        max_value=200,
        value=50,
        disabled=scraper_mode != "discover-by-university",
    )

    st.sidebar.markdown("---")
    st.sidebar.subheader("Public Professional Email Enrichment")
    st.sidebar.warning(
        "Only collect publicly listed professional academic emails that clearly match the researcher. "
        "Do not use this for bulk marketing or guessed addresses."
    )
    find_public_emails = st.sidebar.checkbox(
        "Enable public email lookup",
        value=False,
        help="Disabled by default. When enabled, existing OpenAlex/input URLs are inspected first; search APIs are optional.",
    )
    email_search_provider = st.sidebar.selectbox(
        "Search provider",
        ["none", "bing", "brave", "serpapi"],
        help="Requires the matching EMAIL_SEARCH_API_KEY in config.env or environment. Google result pages are never scraped.",
    )
    email_fallback_providers = st.sidebar.text_input(
        "Fallback providers",
        value="",
        placeholder="bing,serpapi",
        help="Used only when the primary provider errors, is rate-limited, or returns no useful results.",
    )
    st.sidebar.caption("Set EMAIL_SEARCH_API_KEY in config.env for Bing, Brave, or SerpAPI. Without it, only existing input/OpenAlex/DOI/ORCID URLs are inspected.")
    email_min_confidence = st.sidebar.slider("Email confidence threshold", 60, 100, 80)
    email_max_pages = st.sidebar.number_input("Maximum pages per researcher", min_value=1, max_value=75, value=25)
    email_fetch_pdfs = st.sidebar.checkbox("Inspect public PDFs", value=True)
    email_link_traversal = st.sidebar.checkbox("Follow trusted profile links", value=True)
    email_link_depth = st.sidebar.number_input("Maximum traversal depth", min_value=0, max_value=3, value=2)
    email_second_pass = st.sidebar.checkbox("Second-pass recovery", value=True)
    email_resume = st.sidebar.checkbox("Resume existing output", value=False)
    email_only_missing = st.sidebar.checkbox("Only missing emails", value=False)
    email_retry_errors = st.sidebar.checkbox("Retry email errors", value=False)
    email_allow_personal_domains = st.sidebar.checkbox(
        "Include personal email domains",
        value=False,
        help="Personal domains are penalized and disabled by default. They are never inferred as verified.",
    )
    email_infer_patterns = st.sidebar.checkbox(
        "Suggest inferred emails separately",
        value=False,
        help="Stores suggestions only in inferred_email and labels them inferred_unverified.",
    )
    refresh_email_cache = st.sidebar.checkbox("Refresh email cache", value=False)
    cancel_before_start = st.sidebar.checkbox(
        "Cancel next scraper run before it starts",
        value=False,
        help="Streamlit cannot reliably interrupt an in-flight HTTP request; this prevents starting a run.",
    )

    email_config = EmailEnrichmentConfig.from_env(
        enabled=find_public_emails,
        search_provider=email_search_provider,
        fallback_providers=[item.strip() for item in email_fallback_providers.split(",") if item.strip()],
        min_confidence=int(email_min_confidence),
        max_pages_per_researcher=int(email_max_pages),
        fetch_pdfs=email_fetch_pdfs,
        link_traversal_enabled=email_link_traversal,
        max_link_depth=int(email_link_depth),
        second_pass_enabled=email_second_pass,
        resume=email_resume,
        only_missing_emails=email_only_missing,
        retry_email_errors=email_retry_errors,
        allow_personal_domains=email_allow_personal_domains,
        infer_email_patterns=email_infer_patterns,
        refresh_cache=refresh_email_cache,
    )

    def run_sidebar_scrape(config: EmailEnrichmentConfig, fresh_start: bool = False) -> None:
        try:
            if cancel_before_start:
                st.sidebar.warning("Scraper run cancelled before start.")
                st.stop()
            progress_text = "Starting fresh scrape..." if fresh_start else "Starting scraper..."
            progress_bar = st.sidebar.progress(0, text=progress_text)

            def scraper_progress(done, total, row):
                if total:
                    label = row.get("professor_name") or row.get("university_name") or "record"
                    progress_bar.progress(min(done / total, 1.0), text=f"Processed {done}/{total}: {label}")

            if scraper_input_source == "Upload CSV":
                if scraper_input_upload is None:
                    st.sidebar.error("Upload a scraper input CSV first.")
                else:
                    input_path = save_uploaded_input(scraper_input_upload)
                    with st.spinner("Scraping OpenAlex. This can take a few minutes..."):
                        run_scraper(
                            scraper_mode,
                            input_path,
                            int(max_authors),
                            email_config=config,
                            progress_callback=scraper_progress,
                        )
                    st.cache_data.clear()
                    st.sidebar.success("Fresh scrape complete." if fresh_start else "Scrape complete. Results refreshed.")
            else:
                input_path = PROFESSORS_SEED if scraper_mode == "enrich-professors" else UNIVERSITIES_SEED
                with st.spinner("Scraping OpenAlex. This can take a few minutes..."):
                    run_scraper(
                        scraper_mode,
                        input_path,
                        int(max_authors),
                        email_config=config,
                        progress_callback=scraper_progress,
                    )
                st.cache_data.clear()
                st.sidebar.success("Fresh scrape complete." if fresh_start else "Scrape complete. Results refreshed.")
        except Exception as exc:
            st.sidebar.error(f"Scrape failed: {exc}")

    if st.sidebar.button("Run Scraper", type="primary", use_container_width=True):
        run_sidebar_scrape(email_config)

    if st.sidebar.button("Start Fresh Scrape", use_container_width=True, help="Rerun from the beginning. Ignores resume, only-missing, and retry-error filters; refreshes email cache when email lookup is enabled."):
        fresh_email_config = replace(
            email_config,
            resume=False,
            only_missing_emails=False,
            retry_email_errors=False,
            refresh_cache=True,
            force_email_recheck=True,
        )
        run_sidebar_scrape(fresh_email_config, fresh_start=True)

    st.sidebar.markdown("---")
    st.sidebar.subheader("DOI Lookup")
    doi_text = st.sidebar.text_area(
        "Paste DOI",
        placeholder="10.48550/arXiv.1706.03762",
        help="Paste one DOI or multiple DOIs separated by spaces, commas, or new lines.",
    )
    include_public_email = st.sidebar.checkbox(
        "Try public email from paper page",
        value=False,
        help="Only checks the DOI/paper landing page for visible or mailto professional emails. It does not search the whole web.",
    )
    if st.sidebar.button("Lookup DOI", use_container_width=True):
        dois = parse_dois(doi_text)
        if not dois:
            st.sidebar.error("Paste a valid DOI first.")
        else:
            try:
                with st.spinner("Looking up DOI metadata from OpenAlex..."):
                    st.session_state.doi_lookup_rows = doi_lookup_rows(
                        dois,
                        include_public_email=include_public_email,
                    )
                if st.session_state.doi_lookup_rows:
                    st.sidebar.success(f"Found {len(st.session_state.doi_lookup_rows)} author rows.")
                else:
                    st.sidebar.warning("No DOI metadata found.")
            except Exception as exc:
                st.sidebar.error(f"DOI lookup failed: {exc}")

    if st.session_state.doi_lookup_rows and st.sidebar.button("Clear DOI Results", use_container_width=True):
        st.session_state.doi_lookup_rows = []

    st.sidebar.markdown("---")
    st.sidebar.subheader("View Results")
    uploaded_file = st.sidebar.file_uploader(
        "Upload CSV, JSONL, or XLSX",
        type=["csv", "jsonl", "xlsx"],
        key="viewer_output_file",
        help="Upload the exported OpenAlex professor CRM file.",
    )
    st.sidebar.caption("Leave it empty to view the bundled sample export.")

    st.sidebar.markdown("---")
    st.sidebar.subheader("Filters")
    search_query = st.sidebar.text_input(
        "Search",
        placeholder="Professor, university, topic, paper",
    )

    if uploaded_file is not None:
        frame = parse_dataset(uploaded_file.getvalue(), uploaded_file.name)
        source_label = uploaded_file.name
    else:
        frame, source_label = load_default_dataset()

    country_values = sorted(
        {
            value
            for value in frame["country"].fillna("").astype(str).str.strip().tolist()
            if value and value.lower() != "nan"
        }
    )
    selected_country = st.sidebar.selectbox("Country", ["All"] + country_values)
    min_score = st.sidebar.slider("Minimum AI/ML score", 0, 100, 0)
    email_status_values = sorted(
        {
            value
            for value in frame["email_status"].fillna("").astype(str).str.strip().tolist()
            if value and value.lower() != "nan"
        }
    ) if "email_status" in frame.columns else []
    selected_email_status = st.sidebar.selectbox("Email status", ["All"] + email_status_values)
    min_email_confidence = st.sidebar.slider("Minimum email confidence", 0, 100, 0)

    filtered = frame.copy()
    filtered = filtered[build_search_mask(filtered, search_query)]
    if selected_country != "All":
        filtered = filtered[filtered["country"].fillna("").astype(str) == selected_country]

    score_series = pd.to_numeric(filtered["ai_ml_relevance_score"], errors="coerce")
    filtered = filtered[score_series.fillna(-1) >= min_score]
    if selected_email_status != "All":
        filtered = filtered[filtered["email_status"].fillna("").astype(str) == selected_email_status]
    email_confidence_series = pd.to_numeric(filtered["email_confidence"], errors="coerce")
    filtered = filtered[email_confidence_series.fillna(0) >= min_email_confidence]

    filtered = filtered.assign(
        _score=pd.to_numeric(filtered["ai_ml_relevance_score"], errors="coerce"),
        _confidence=pd.to_numeric(filtered["confidence_score"], errors="coerce"),
    ).sort_values(
        by=["_score", "_confidence", "professor_name"],
        ascending=[False, False, True],
        na_position="last",
    ).drop(columns=["_score", "_confidence"])

    topic_frame = build_topic_view(filtered)

    st.title("Professor Paper Research Topics")
    st.caption("A focused table with country, professor, university, paper metadata, keywords, DOI/link, and possible research gap. Full paper text is not included.")
    if source_label:
        st.caption(f"Source file: `{source_label}`")

    if st.session_state.doi_lookup_rows:
        doi_frame = doi_rows_to_frame(st.session_state.doi_lookup_rows)
        st.markdown("### DOI Lookup Results")
        st.caption("Rows are built from OpenAlex DOI metadata. Public email is only filled if it is visibly present on the DOI/paper landing page.")
        doi_download_cols = st.columns(2)
        doi_download_cols[0].download_button(
            label="Download DOI XLSX",
            data=dataframe_to_xlsx_bytes(doi_frame),
            file_name="doi_lookup_results.xlsx",
            mime=XLSX_MIME,
            use_container_width=True,
        )
        doi_download_cols[1].download_button(
            label="Download DOI CSV",
            data=dataframe_to_csv_bytes(doi_frame),
            file_name="doi_lookup_results.csv",
            mime="text/csv",
            use_container_width=True,
        )
        st.dataframe(
            doi_frame,
            use_container_width=True,
            hide_index=True,
            height=360,
        )

    rows = len(topic_frame)
    professors = filtered["professor_name"].replace("", pd.NA).nunique(dropna=True)
    universities = filtered["university_name"].replace("", pd.NA).nunique(dropna=True)
    papers = topic_frame["paper_name"].replace("", pd.NA).nunique(dropna=True) if not topic_frame.empty else 0
    avg_score = pd.to_numeric(filtered["ai_ml_relevance_score"], errors="coerce").dropna().mean()

    metric_cols = st.columns(4)
    metric_cols[0].metric("Topic rows", f"{rows:,}")
    metric_cols[1].metric("Professors", f"{professors:,}")
    metric_cols[2].metric("Universities", f"{universities:,}")
    metric_cols[3].metric("Papers", f"{papers:,}")

    st.caption(
        "Average AI/ML score in current view: "
        + ("—" if pd.isna(avg_score) else f"{avg_score:.1f}")
    )

    email_result_columns = [
        "country",
        "professor_name",
        "university_name",
        "current_affiliation",
        "email",
        "primary_email",
        "all_public_emails",
        "accepted_email_count",
        "email_status",
        "email_confidence",
        "email_source_url",
        "email_source_type",
        "email_source_title",
        "email_found_at",
        "email_domain",
        "email_domain_matches_institution",
        "inferred_email",
        "inferred_email_pattern",
        "email_identity_evidence",
        "email_lookup_notes",
        "email_candidates_json",
        "accepted_emails_json",
        "institution_official_name",
        "institution_official_domains",
        "institution_resolution_confidence",
        "email_search_queries_count",
        "email_search_results_count",
        "email_pages_fetched",
        "email_pages_blocked",
        "email_raw_candidates_count",
        "email_accepted_candidates_count",
    ]
    available_email_columns = [column for column in email_result_columns if column in filtered.columns]
    if available_email_columns:
        email_frame = filtered[available_email_columns].copy()
        public_email_frame = email_frame[email_frame["email"].fillna("").astype(str).str.strip() != ""] if "email" in email_frame.columns else email_frame.iloc[0:0]
        inferred_email_frame = email_frame[
            (email_frame["inferred_email"].fillna("").astype(str).str.strip() != "")
            & (email_frame["email"].fillna("").astype(str).str.strip() == "")
        ] if {"email", "inferred_email"}.issubset(email_frame.columns) else email_frame.iloc[0:0]

        st.markdown("### Public Professional Email Enrichment")
        st.caption("Found emails require a public source URL and confidence score. Inferred emails are shown separately and are not verified.")
        email_download_cols = st.columns(2)
        email_download_cols[0].download_button(
            label="Download Email Evidence XLSX",
            data=dataframe_to_xlsx_bytes(email_frame),
            file_name="public_email_evidence.xlsx",
            mime=XLSX_MIME,
            use_container_width=True,
        )
        email_download_cols[1].download_button(
            label="Download Email Evidence CSV",
            data=dataframe_to_csv_bytes(email_frame),
            file_name="public_email_evidence.csv",
            mime="text/csv",
            use_container_width=True,
        )
        st.dataframe(
            public_email_frame if not public_email_frame.empty else email_frame.head(0),
            use_container_width=True,
            hide_index=True,
            height=260,
        )
        diagnostics_cols = [column for column in [
            "professor_name", "email_status", "accepted_email_count", "email_search_queries_count",
            "email_candidate_urls_count", "email_pages_fetched", "email_pages_blocked",
            "email_raw_candidates_count", "email_rejected_candidates_count", "email_accepted_candidates_count",
        ] if column in filtered.columns]
        if diagnostics_cols:
            st.markdown("#### Per-Professor Lookup Diagnostics")
            st.dataframe(filtered[diagnostics_cols], use_container_width=True, hide_index=True, height=240)
        report_path = BASE_DIR / "data" / "output" / "email_enrichment_report.json"
        manual_review_path = BASE_DIR / "data" / "output" / "email_manual_review.csv"
        accepted_path = BASE_DIR / "data" / "output" / "accepted_emails.jsonl"
        rejected_path = BASE_DIR / "data" / "output" / "rejected_email_candidates.jsonl"
        sidecar_cols = st.columns(4)
        if report_path.exists():
            sidecar_cols[0].download_button("Download Run Report", report_path.read_bytes(), "email_enrichment_report.json", "application/json", use_container_width=True)
        if manual_review_path.exists():
            sidecar_cols[1].download_button("Download Manual Review", manual_review_path.read_bytes(), "email_manual_review.csv", "text/csv", use_container_width=True)
        if accepted_path.exists():
            sidecar_cols[2].download_button("Download Accepted JSONL", accepted_path.read_bytes(), "accepted_emails.jsonl", "application/jsonl", use_container_width=True)
        if rejected_path.exists():
            sidecar_cols[3].download_button("Download Rejected JSONL", rejected_path.read_bytes(), "rejected_email_candidates.jsonl", "application/jsonl", use_container_width=True)
        if not inferred_email_frame.empty:
            st.markdown("#### Inferred Email Suggestions")
            st.caption("These are pattern suggestions only. They are stored in inferred_email and require human verification before outreach.")
            st.dataframe(
                inferred_email_frame,
                use_container_width=True,
                hide_index=True,
                height=220,
            )

    st.markdown("### Focused Paper Metadata Table")
    st.caption("Only the requested paper/topic columns are shown and exported. This is metadata from OpenAlex, not the whole paper.")

    if filtered.empty or topic_frame.empty:
        st.info("No paper/topic rows match the current filters.")
        return

    download_cols = st.columns(2)
    download_cols[0].download_button(
        label="Download XLSX",
        data=dataframe_to_xlsx_bytes(topic_frame),
        file_name="professor_paper_research_topics.xlsx",
        mime=XLSX_MIME,
        use_container_width=True,
    )
    download_cols[1].download_button(
        label="Download CSV",
        data=dataframe_to_csv_bytes(topic_frame),
        file_name="professor_paper_research_topics.csv",
        mime="text/csv",
        use_container_width=True,
    )

    st.dataframe(
        topic_frame,
        use_container_width=True,
        hide_index=True,
        height=760,
    )


if __name__ == "__main__":
    main()
