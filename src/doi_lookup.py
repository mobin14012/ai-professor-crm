import re

from src.email_finder import find_public_email_from_urls
from src.openalex_client import OpenAlexClient
from src.summarize import reconstruct_abstract
from src.utils import load_env


DOI_RESULT_FIELDS = [
    "country",
    "professor_name",
    "professor_university",
    "professor_email",
    "paper_name",
    "paper_year",
    "paper_description",
    "short_description",
    "research_topic",
    "paper_keywords",
    "paper_doi",
    "paper_link",
    "possible_research_gap",
    "email_source_url",
]


def normalize_doi(value):
    doi = (value or "").strip()
    doi = doi.replace("https://doi.org/", "").replace("http://doi.org/", "")
    doi = doi.replace("doi:", "", 1).strip()
    doi = doi.strip(" .,")
    return doi


def parse_dois(text):
    parts = re.split(r"[\s,;]+", text or "")
    dois = []
    seen = set()
    for part in parts:
        doi = normalize_doi(part)
        if not doi or "/" not in doi:
            continue
        key = doi.lower()
        if key not in seen:
            seen.add(key)
            dois.append(doi)
    return dois


def first_location(work):
    return (work.get("best_oa_location") or work.get("primary_location") or {}) if work else {}


def paper_link(work):
    loc = first_location(work)
    oa = work.get("open_access") or {}
    return loc.get("landing_page_url") or oa.get("oa_url") or work.get("doi") or ""


def paper_keywords(work):
    keywords = []
    seen = set()
    for source_key in ("keywords", "topics", "concepts", "x_concepts"):
        for item in work.get(source_key) or []:
            name = item.get("display_name") or item.get("keyword")
            if not name:
                continue
            normalized = str(name).strip()
            key = normalized.lower()
            if key not in seen:
                seen.add(key)
                keywords.append(normalized)
    primary_topic = work.get("primary_topic") or {}
    primary_name = primary_topic.get("display_name")
    if primary_name and primary_name.lower() not in seen:
        keywords.insert(0, primary_name)
    return keywords[:12]


def research_topic(work, keywords):
    primary_topic = work.get("primary_topic") or {}
    if primary_topic.get("display_name"):
        return primary_topic["display_name"]
    topics = work.get("topics") or []
    if topics and topics[0].get("display_name"):
        return topics[0]["display_name"]
    return keywords[0] if keywords else "Research topic not available in OpenAlex metadata"


def short_description(description):
    clean = re.sub(r"\s+", " ", description or "").strip()
    if not clean:
        return "No short description available from OpenAlex metadata."
    if len(clean) <= 220:
        return clean
    return clean[:217].rsplit(" ", 1)[0] + "..."


def possible_topic_gap(topic, description):
    text = (description or "").lower()
    if not text or "no abstract/description available" in text.lower():
        return (
            f"Possible gap for {topic}: OpenAlex does not provide enough abstract detail for this DOI. "
            "Review the full paper before deciding the exact research gap."
        )

    gaps = []
    if not any(term in text for term in ("benchmark", "evaluation", "experiment", "validation", "case study")):
        gaps.append("limited evidence of benchmarked or independently validated evaluation")
    if not any(term in text for term in ("dataset", "data", "code", "reproducib", "open source")):
        gaps.append("limited evidence of open data/code or reproducibility support")
    if not any(term in text for term in ("real-world", "field", "deployment", "longitudinal", "large-scale")):
        gaps.append("real-world, field, longitudinal, or large-scale validation may be underexplored")
    if not gaps:
        gaps.append("the metadata does not clearly show a narrow underexplored extension area")

    return f"Possible gap for {topic}: " + "; ".join(gaps[:3]) + "."


def author_country(authorship):
    countries = authorship.get("countries") or []
    if countries:
        return "; ".join(countries)
    institutions = authorship.get("institutions") or []
    country_codes = [inst.get("country_code") for inst in institutions if inst.get("country_code")]
    return "; ".join(dict.fromkeys(country_codes))


def author_university(authorship):
    institutions = authorship.get("institutions") or []
    names = [inst.get("display_name") for inst in institutions if inst.get("display_name")]
    return "; ".join(dict.fromkeys(names))


def doi_lookup_rows(dois, include_public_email=True):
    load_env()
    client = OpenAlexClient()
    rows = []

    for doi in dois:
        work = client.get_work_by_doi(doi)
        if not work:
            continue

        description = reconstruct_abstract(work.get("abstract_inverted_index")) or "No abstract/description available from OpenAlex for this DOI."
        keywords = paper_keywords(work)
        topic = research_topic(work, keywords)
        link = paper_link(work)
        email_urls = [link] if link else []
        gap = possible_topic_gap(topic, description)

        for authorship in work.get("authorships") or []:
            author = authorship.get("author") or {}
            professor_name = author.get("display_name") or ""
            university = author_university(authorship)
            email = ""
            email_source_url = ""
            if include_public_email and email_urls:
                email, email_source_url = find_public_email_from_urls(
                    email_urls,
                    professor_name=professor_name,
                    university_name=university,
                )
                email = email or ""
                email_source_url = email_source_url or ""

            rows.append(
                {
                    "country": author_country(authorship),
                    "professor_name": professor_name,
                    "professor_university": university,
                    "professor_email": email,
                    "paper_name": work.get("title") or work.get("display_name") or "",
                    "paper_year": work.get("publication_year") or "",
                    "paper_description": description,
                    "short_description": short_description(description),
                    "research_topic": topic,
                    "paper_keywords": "; ".join(keywords),
                    "paper_doi": work.get("doi") or doi,
                    "paper_link": link,
                    "possible_research_gap": gap,
                    "email_source_url": email_source_url,
                }
            )

        if not work.get("authorships"):
            rows.append(
                {
                    "country": "",
                    "professor_name": "",
                    "professor_university": "",
                    "professor_email": "",
                    "paper_name": work.get("title") or work.get("display_name") or "",
                    "paper_year": work.get("publication_year") or "",
                    "paper_description": description,
                    "short_description": short_description(description),
                    "research_topic": topic,
                    "paper_keywords": "; ".join(keywords),
                    "paper_doi": work.get("doi") or doi,
                    "paper_link": link,
                    "possible_research_gap": gap,
                    "email_source_url": "",
                }
            )

    return rows
