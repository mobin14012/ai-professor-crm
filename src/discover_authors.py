import logging
from collections import defaultdict
from pathlib import Path

from src.openalex_client import OpenAlexClient
from src.enrich_professors import (
    match_institution,
    enrich_single_professor,
    extract_coauthors,
    extract_publication_years,
    extract_paper_details,
)
from src.summarize import (
    extract_top_venues,
    generate_paper_summary,
    generate_research_gap,
    generate_outreach_angle,
)
from src.scoring import compute_ai_ml_relevance, compute_confidence_score
from src.schema import CRM_FIELDS
from src.utils import now_iso, extract_openalex_id, safe_get
from src.email_enrichment import EmailEnricher, email_output_defaults
from src.email_outputs import write_email_sidecars

logger = logging.getLogger(__name__)

AI_ML_SEARCH_KEYWORDS = [
    "artificial intelligence", "machine learning", "deep learning",
    "computer vision", "natural language processing", "reinforcement learning",
    "robotics", "neural network", "large language model", "transformer",
    "generative ai", "representation learning", "nlp",
]


def discover_authors_by_university(client, university_name, country, research_area, max_authors=50, email_enricher=None):
    inst, inst_conf, inst_note = match_institution(client, university_name, country)
    if not inst:
        logger.warning(f"Could not match institution for '{university_name}'")
        return []

    inst_id = safe_get(inst, "id")
    logger.info(f"Matched institution: {inst.get('display_name')} (ID: {extract_openalex_id(inst_id)})")

    all_works = []
    for keyword in AI_ML_SEARCH_KEYWORDS:
        if research_area and research_area.lower() not in keyword:
            continue
        try:
            works = client.search_works_by_topic_and_institution(inst_id, keyword, max_results=200)
            all_works.extend(works)
            logger.debug(f"  '{keyword}': {len(works)} works")
        except Exception as e:
            logger.warning(f"  Error searching '{keyword}': {e}")

    if not all_works:
        logger.warning(f"No AI/ML works found for '{university_name}'")
        return []

    author_map = defaultdict(lambda: {
        "works": [],
        "total_citations": 0,
        "recent_works_count": 0,
        "ai_works_count": 0,
        "max_year": 0,
    })

    current_year = 2026
    for w in all_works:
        authorships = w.get("authorships") or []
        for authorship in authorships:
            author = authorship.get("author") or {}
            aid = safe_get(author, "id")
            if not aid:
                continue
            is_ai = False
            concepts = w.get("concepts") or []
            for c in concepts:
                dn = (c.get("display_name") or "").lower()
                if any(kw in dn for kw in AI_ML_SEARCH_KEYWORDS):
                    is_ai = True
                    break

            author_map[aid]["id"] = aid
            author_map[aid]["display_name"] = author.get("display_name", "Unknown")
            author_map[aid]["works"].append(w)
            author_map[aid]["total_citations"] += w.get("cited_by_count", 0) or 0
            if is_ai:
                author_map[aid]["ai_works_count"] += 1
            year = w.get("publication_year") or 0
            if year >= current_year - 5:
                author_map[aid]["recent_works_count"] += 1
            if year > author_map[aid]["max_year"]:
                author_map[aid]["max_year"] = year

    author_scores = []
    for aid, data in author_map.items():
        total_works = len(data["works"])
        ai_ratio = data["ai_works_count"] / max(total_works, 1)
        score = (
            ai_ratio * 40 +
            min(data["recent_works_count"] / 5, 1.0) * 25 +
            min(data["total_citations"] / 1000, 1.0) * 15 +
            min(data["max_year"] / 2026, 1.0) * 10 +
            inst_conf * 10
        )
        author_scores.append((score, aid, data))

    author_scores.sort(key=lambda x: x[0], reverse=True)
    author_scores = author_scores[:max_authors]

    results = []
    for score, aid, data in author_scores:
        try:
            author = client.get_author(extract_openalex_id(aid))
            if not author:
                continue
            works = client.get_author_works(aid, per_page=10)

            result = {
                "country": country,
                "university_name": inst.get("display_name", university_name),
                "institution_openalex_id": extract_openalex_id(inst_id),
                "institution_openalex_url": inst_id,
                "department": None,
                "professor_name": author.get("display_name", data["display_name"]),
                "professor_openalex_id": extract_openalex_id(aid),
                "professor_openalex_url": aid,
                "orcid": safe_get(author, "orcid"),
                "google_scholar_url": None,
                "linkedin_url": None,
                "email": None,
                "current_affiliation": safe_get(inst, "display_name"),
                "works_count": author.get("works_count"),
                "cited_by_count": author.get("cited_by_count"),
                "h_index": safe_get(author, "summary_stats", "h_index"),
                "i10_index": safe_get(author, "summary_stats", "i10_index"),
                "research_topics": None,
                "coauthors": None,
                "publication_years": None,
                "recent_papers": None,
                "paper_details": None,
                "latest_paper_year": None,
                "latest_paper_title": None,
                "top_venues": None,
                "ai_ml_relevance_score": round(score, 1),
                "paper_summaries": None,
                "possible_research_gap": None,
                "outreach_angle": None,
                "data_source": "OpenAlex",
                "last_checked_at": now_iso(),
                "confidence_score": None,
                "notes": "",
            }
            result.update(email_output_defaults("lookup_disabled"))

            topics = author.get("topics") or []
            if topics:
                result["research_topics"] = "; ".join(
                    t.get("display_name", "") for t in topics if t.get("display_name")
                )

            if works:
                coauthors = extract_coauthors(works, exclude_author_id=aid)
                if coauthors:
                    result["coauthors"] = "; ".join(coauthors)

                years = extract_publication_years(works)
                if years:
                    result["publication_years"] = ", ".join(str(y) for y in years)

                paper_details = extract_paper_details(works)
                paper_parts = []
                for pd in paper_details:
                    parts = [f"{pd['title']} ({pd['year']})"]
                    if pd["doi"]:
                        parts.append(f"DOI:{pd['doi']}")
                    if pd["landing_page_url"]:
                        parts.append(f"Link:{pd['landing_page_url']}")
                    if pd["is_oa"]:
                        status = pd.get("oa_status", "OA")
                        parts.append(f"[{status.upper()}]")
                    paper_parts.append(" | ".join(parts))
                result["recent_papers"] = " ;; ".join(paper_parts)
                result["paper_details"] = paper_details

                sorted_works = sorted(works, key=lambda w: w.get("publication_year") or 0, reverse=True)
                latest = sorted_works[0]
                result["latest_paper_year"] = latest.get("publication_year")
                result["latest_paper_title"] = latest.get("title")

                venues = extract_top_venues(works)
                if venues:
                    result["top_venues"] = "; ".join(venues)

                result["paper_summaries"] = generate_paper_summary(works)
                result["possible_research_gap"] = generate_research_gap(works)
                result["outreach_angle"] = generate_outreach_angle(author, works)

            result["confidence_score"] = compute_confidence_score(author, bool(inst))
            if email_enricher:
                try:
                    result.update(email_enricher.enrich(result).to_output_fields())
                except Exception as exc:
                    logger.warning("Email enrichment failed for discovered author %s: %s", aid, exc)
                    result.update(email_output_defaults("error"))
                    result["email_lookup_notes"] = f"Email enrichment error: {exc}"
            results.append(result)
        except Exception as e:
            logger.warning(f"Error enriching author {aid}: {e}")
            continue

    results.sort(key=lambda r: r["ai_ml_relevance_score"] or 0, reverse=True)
    return results


def run_discover_by_university(
    input_path,
    output_path,
    max_authors_per_university=50,
    email_config=None,
    progress_callback=None,
    should_cancel=None,
):
    from src.utils import read_csv, write_csv, write_jsonl

    client = OpenAlexClient()
    email_enricher = EmailEnricher(email_config) if email_config else None
    rows = read_csv(input_path)
    previous_rows = read_csv(output_path) if Path(output_path).exists() else []
    CSV_FIELDS = CRM_FIELDS

    all_results = []
    for i, row in enumerate(rows):
        if should_cancel and should_cancel():
            logger.warning("University discovery cancelled after %s/%s rows", i, len(rows))
            break
        if progress_callback:
            progress_callback(i, len(rows), row)
        country = (row.get("country") or "").strip()
        university = (row.get("university_name") or "").strip()
        research_area = (row.get("research_area") or "").strip()
        logger.info(
            f"Discovering authors for university {i+1}/{len(rows)}: "
            f"{university} ({research_area})"
        )
        try:
            authors = discover_authors_by_university(
                client, university, country, research_area,
                max_authors=max_authors_per_university,
                email_enricher=email_enricher,
            )
            all_results.extend(authors)
            write_csv(output_path, all_results, CSV_FIELDS)
            if email_config and email_config.enabled and (email_config.write_history or email_config.write_manual_review or email_config.write_run_report):
                write_email_sidecars(output_path, all_results, previous_rows=previous_rows)
            logger.info(f"  Found {len(authors)} AI/ML authors")
        except Exception as e:
            logger.error(f"Error processing university '{university}': {e}")
        if progress_callback:
            progress_callback(i + 1, len(rows), row)

    all_results.sort(key=lambda r: r["ai_ml_relevance_score"] or 0, reverse=True)
    write_csv(output_path, all_results, CSV_FIELDS)
    jsonl_path = output_path.replace(".csv", ".jsonl") if output_path.endswith(".csv") else output_path + ".jsonl"
    write_jsonl(jsonl_path, all_results)
    if email_config and email_config.enabled and (email_config.write_history or email_config.write_manual_review or email_config.write_run_report):
        write_email_sidecars(output_path, all_results, previous_rows=previous_rows)
    logger.info(f"Wrote {len(all_results)} records to {output_path} and {jsonl_path}")
