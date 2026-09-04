import logging
from pathlib import Path

from src.openalex_client import OpenAlexClient
from src.summarize import (
    reconstruct_abstract,
    extract_top_venues,
    generate_paper_summary,
    generate_research_gap,
    generate_outreach_angle,
)
from src.scoring import compute_ai_ml_relevance, compute_confidence_score
from src.email_enrichment import EmailEnricher, email_output_defaults
from src.email_outputs import (
    preserve_stronger_email_evidence,
    should_process_email_row,
    write_email_sidecars,
)
from src.schema import CRM_FIELDS
from src.utils import (
    now_iso,
    safe_get,
    extract_openalex_id,
)

logger = logging.getLogger(__name__)


def match_institution(client, university_name, country):
    results = client.search_institutions(university_name)
    if not results:
        logger.warning(f"No institutions found for '{university_name}'")
        return None, 0.0, "No institution found in OpenAlex"

    best = None
    best_score = 0.0
    notes = []

    for inst in results:
        dn = (inst.get("display_name") or "").lower()
        query_lower = university_name.lower()
        name_similarity = len(set(dn.split()) & set(query_lower.split())) / max(
            len(set(dn.split()) | set(query_lower.split())), 1
        )
        country_match = False
        inst_country = inst.get("country_code", "").lower()
        if country:
            country_lower = country.lower()
            if inst_country and (
                inst_country == country_lower[:2]
                or country_lower.startswith(inst_country)
            ):
                country_match = True

        score = name_similarity * 0.6 + (0.4 if country_match else 0.0)
        if score > best_score:
            best_score = score
            best = inst

    if best and best_score >= 0.3:
        logger.info(
            f"Institution match: {best.get('display_name')} "
            f"(score={best_score:.2f}) for '{university_name}'"
        )
        return best, best_score, None
    elif best:
        notes.append(f"Low-confidence institution match ({best_score:.2f})")
        return best, best_score, "; ".join(notes)

    return None, 0.0, "No matching institution found"


def match_author(client, professor_name, institution_id):
    filtered_results = []
    unfiltered_results = []
    if institution_id:
        filtered_results = client.search_authors(professor_name, institution_id)
    unfiltered_results = client.search_authors(professor_name)

    seen_ids = set()
    merged = []
    for r in filtered_results:
        rid = r.get("id")
        if rid and rid not in seen_ids:
            seen_ids.add(rid)
            merged.append(r)
    for r in unfiltered_results:
        rid = r.get("id")
        if rid and rid not in seen_ids:
            seen_ids.add(rid)
            merged.append(r)

    if not merged:
        logger.warning(f"No authors found for '{professor_name}'")
        return None, 0.0, "No author found in OpenAlex"

    best = None
    best_score = 0.0
    notes = []

    for author in merged:
        dn = (author.get("display_name") or "").lower()
        name_parts = set(professor_name.lower().split())
        author_parts = set(dn.split())
        name_sim = len(name_parts & author_parts) / max(len(name_parts | author_parts), 1)

        inst_match = 0.0
        insts = author.get("last_known_institutions") or []
        if institution_id:
            target_id = extract_openalex_id(institution_id)
            for inst in insts:
                inst_openalex = extract_openalex_id(inst.get("id"))
                if inst_openalex == target_id:
                    inst_match = 1.0
                    break

        filtered_bonus = 0.1 if any(
            r.get("id") == author.get("id") for r in filtered_results
        ) else 0.0

        works_score = min((author.get("works_count") or 0) / 500, 1.0) * 0.20
        cites_score = min((author.get("cited_by_count") or 0) / 10000, 1.0) * 0.20

        score = name_sim * 0.35 + inst_match * 0.15 + filtered_bonus + works_score + cites_score
        if score > best_score:
            best_score = score
            best = author

    if best and best_score >= 0.3:
        inst_match_flag = bool(
            best.get("last_known_institutions")
        )
        return best, best_score, None
    elif best:
        notes.append(f"Low-confidence author match ({best_score:.2f})")
        return best, best_score, "; ".join(notes)

    return None, 0.0, "No confident author match"


def extract_coauthors(works, exclude_author_id=None):
    seen = set()
    coauthors = []
    for w in works:
        for authorship in (w.get("authorships") or []):
            author = authorship.get("author") or {}
            aid = author.get("id")
            name = author.get("display_name")
            if not aid or not name:
                continue
            if exclude_author_id and extract_openalex_id(aid) == extract_openalex_id(exclude_author_id):
                continue
            if aid not in seen:
                seen.add(aid)
                coauthors.append(name)
    return coauthors[:50]


def extract_publication_years(works):
    years = set()
    for w in works:
        y = w.get("publication_year")
        if y:
            years.add(y)
    return sorted(years)


def extract_paper_keywords(work, max_keywords=8):
    keywords = []
    seen = set()
    for source_key in ("topics", "concepts", "x_concepts"):
        for item in work.get(source_key) or []:
            name = item.get("display_name")
            if not name:
                continue
            normalized = name.strip()
            dedupe_key = normalized.lower()
            if dedupe_key not in seen:
                seen.add(dedupe_key)
                keywords.append(normalized)
            if len(keywords) >= max_keywords:
                return keywords
    return keywords


def extract_paper_details(works):
    details = []
    for w in works:
        loc = w.get("primary_location") or {}
        oa = w.get("open_access") or {}
        best_loc = w.get("best_oa_location") or loc
        landing_page = (best_loc or {}).get("landing_page_url")
        pdf_url = (oa or {}).get("oa_url") or (best_loc or {}).get("pdf_url")
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
        keywords = extract_paper_keywords(w)
        details.append({
            "title": w.get("title", ""),
            "year": w.get("publication_year"),
            "doi": w.get("doi"),
            "openalex_id": extract_openalex_id(w.get("id")),
            "landing_page_url": landing_page,
            "pdf_url": pdf_url,
            "description": abstract,
            "keywords": keywords,
            "paper_topic": keywords[0] if keywords else None,
            "is_oa": (oa or {}).get("is_oa"),
            "oa_status": (oa or {}).get("oa_status"),
            "cited_by_count": w.get("cited_by_count"),
        })
    return details


def enrich_single_professor(client, row, email_enricher=None):
    country = (row.get("country") or "").strip()
    university = (row.get("university_name") or "").strip()
    prof_name = (row.get("professor_name") or "").strip()
    research_area = (row.get("research_area") or "").strip()

    result = {
        "country": country,
        "university_name": university,
        "institution_openalex_id": None,
        "institution_openalex_url": None,
        "department": None,
        "professor_name": prof_name,
        "professor_openalex_id": None,
        "professor_openalex_url": None,
        "orcid": None,
        "google_scholar_url": None,
        "linkedin_url": None,
        "email": None,
        "current_affiliation": None,
        "works_count": None,
        "cited_by_count": None,
        "h_index": None,
        "i10_index": None,
        "research_topics": None,
        "coauthors": None,
        "publication_years": None,
        "recent_papers": None,
        "paper_details": None,
        "latest_paper_year": None,
        "latest_paper_title": None,
        "top_venues": None,
        "ai_ml_relevance_score": None,
        "paper_summaries": None,
        "possible_research_gap": None,
        "outreach_angle": None,
        "data_source": "OpenAlex",
        "last_checked_at": now_iso(),
        "confidence_score": None,
        "notes": "",
    }
    result.update(email_output_defaults("lookup_disabled"))

    notes = []
    inst, inst_conf, inst_note = match_institution(client, university, country)
    if inst:
        inst_id = safe_get(inst, "id")
        result["institution_openalex_id"] = extract_openalex_id(inst_id)
        result["institution_openalex_url"] = inst_id
        result["university_name"] = inst.get("display_name", university)
        result["current_affiliation"] = inst.get("display_name")
        if not result["country"] and inst.get("country_code"):
            result["country"] = inst["country_code"]
    if inst_note:
        notes.append(inst_note)

    if not prof_name:
        notes.append("No professor name provided")
        result["notes"] = "; ".join(notes)
        return result

    author, auth_conf, auth_note = match_author(client, prof_name, inst_id if inst else None)
    if author:
        result["professor_name"] = author.get("display_name", prof_name)
        auth_id = safe_get(author, "id")
        result["professor_openalex_id"] = extract_openalex_id(auth_id)
        result["professor_openalex_url"] = auth_id
        result["orcid"] = safe_get(author, "orcid")
        result["works_count"] = author.get("works_count")
        result["cited_by_count"] = author.get("cited_by_count")

        summary_stats = author.get("summary_stats") or {}
        result["h_index"] = summary_stats.get("h_index")
        result["i10_index"] = summary_stats.get("i10_index")

        topics = author.get("topics") or []
        if topics:
            result["research_topics"] = "; ".join(
                t.get("display_name", "") for t in topics if t.get("display_name")
            )

        x_concepts = author.get("x_concepts") or []
        if not result["research_topics"] and x_concepts:
            result["research_topics"] = "; ".join(
                c.get("display_name", "") for c in x_concepts[:10] if c.get("display_name")
            )

        works = client.get_author_works(auth_id, per_page=10)
        if works:
            coauthors = extract_coauthors(works, exclude_author_id=auth_id)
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

            sorted_works = sorted(
                works, key=lambda w: w.get("publication_year") or 0, reverse=True
            )
            latest = sorted_works[0]
            result["latest_paper_year"] = latest.get("publication_year")
            result["latest_paper_title"] = latest.get("title")

            venues = extract_top_venues(works)
            if venues:
                result["top_venues"] = "; ".join(venues)

            result["paper_summaries"] = generate_paper_summary(works)
            result["possible_research_gap"] = generate_research_gap(works)
            result["outreach_angle"] = generate_outreach_angle(author, works)

        inst_conf_score = inst_conf if inst else 0.0
        result["ai_ml_relevance_score"] = compute_ai_ml_relevance(
            author, works or [], inst_conf_score
        )

        institution_matched = bool(inst and any(
            extract_openalex_id(i.get("id")) == extract_openalex_id(inst.get("id"))
            for i in (author.get("last_known_institutions") or [])
        ))
        result["confidence_score"] = compute_confidence_score(author, institution_matched)
    if auth_note:
        notes.append(auth_note)

    if email_enricher:
        try:
            email_profile = dict(row)
            email_profile.update(result)
            result.update(email_enricher.enrich(email_profile).to_output_fields())
        except Exception as exc:
            logger.warning("Email enrichment failed for %s: %s", prof_name or result.get("professor_name"), exc)
            result.update(email_output_defaults("error"))
            result["email_lookup_notes"] = f"Email enrichment error: {exc}"

    result["notes"] = "; ".join(notes) if notes else None
    return result


def run_enrich_professors(input_path, output_path, email_config=None, progress_callback=None, should_cancel=None):
    import csv
    from src.utils import read_csv, write_csv, write_jsonl

    client = OpenAlexClient()
    email_enricher = EmailEnricher(email_config) if email_config else None
    rows = read_csv(input_path)
    previous_rows = read_csv(output_path) if Path(output_path).exists() else []
    previous_by_key = {_row_key(row): row for row in previous_rows}
    CSV_FIELDS = CRM_FIELDS

    results = []
    for i, row in enumerate(rows):
        if should_cancel and should_cancel():
            logger.warning("Professor enrichment cancelled after %s/%s rows", i, len(rows))
            break
        if progress_callback:
            progress_callback(i, len(rows), row)
        logger.info(f"Processing professor {i+1}/{len(rows)}: {row.get('professor_name', 'N/A')}")
        previous = previous_by_key.get(_row_key(row))
        if email_config and (email_config.resume or email_config.only_missing_emails or email_config.retry_email_errors) and not should_process_email_row(
            previous,
            only_missing=email_config.only_missing_emails,
            retry_errors=email_config.retry_email_errors,
            force=email_config.force_email_recheck,
        ):
            results.append(previous)
            if progress_callback:
                progress_callback(i + 1, len(rows), row)
            continue
        try:
            enriched = enrich_single_professor(client, row, email_enricher=email_enricher)
            enriched = preserve_stronger_email_evidence(
                enriched,
                previous,
                force=bool(email_config and email_config.force_email_recheck),
            )
            results.append(enriched)
        except Exception as e:
            logger.error(f"Error processing row {i}: {e}")
            results.append({
                k: None for k in CSV_FIELDS
            })
            results[-1]["professor_name"] = row.get("professor_name", "UNKNOWN")
            results[-1]["university_name"] = row.get("university_name", "")
            results[-1]["country"] = row.get("country", "")
            results[-1]["data_source"] = "OpenAlex"
            results[-1]["last_checked_at"] = now_iso()
            results[-1]["notes"] = f"Error during enrichment: {e}"
            results[-1].update(email_output_defaults("error"))
        write_csv(output_path, results, CSV_FIELDS)
        if email_config and email_config.enabled and (email_config.write_history or email_config.write_manual_review or email_config.write_run_report):
            write_email_sidecars(output_path, results, previous_rows=previous_rows)
        if progress_callback:
            progress_callback(i + 1, len(rows), row)

    write_csv(output_path, results, CSV_FIELDS)
    jsonl_path = output_path.replace(".csv", ".jsonl") if output_path.endswith(".csv") else output_path + ".jsonl"
    write_jsonl(jsonl_path, results)

    output_file = Path(output_path)
    if output_file.name == "openalex_professor_crm.csv":
        papers_path = str(output_file.with_name("papers.jsonl"))
    else:
        papers_path = str(output_file.with_name(f"{output_file.stem}_papers.jsonl"))
    papers_rows = []
    for r in results:
        details = r.get("paper_details")
        if r.get("professor_openalex_id") and details:
            for pd in details:
                papers_rows.append({
                    "professor_openalex_id": r["professor_openalex_id"],
                    "professor_name": r["professor_name"],
                    "title": pd.get("title"),
                    "year": pd.get("year"),
                    "doi": pd.get("doi"),
                    "landing_page_url": pd.get("landing_page_url"),
                    "pdf_url": pd.get("pdf_url"),
                    "is_oa": pd.get("is_oa"),
                    "oa_status": pd.get("oa_status"),
                    "cited_by_count": pd.get("cited_by_count"),
                    "data_source": "OpenAlex",
                    "last_checked_at": now_iso(),
                })
    if papers_rows:
        write_jsonl(papers_path, papers_rows)
        logger.info(f"Wrote {len(papers_rows)} paper records to {papers_path}")
    if email_config and email_config.enabled and (email_config.write_history or email_config.write_manual_review or email_config.write_run_report):
        write_email_sidecars(output_path, results, previous_rows=previous_rows)

    logger.info(f"Wrote {len(results)} records to {output_path} and {jsonl_path}")


def _row_key(row):
    return (
        row.get("professor_openalex_id") or "",
        (row.get("professor_name") or "").strip().lower(),
        (row.get("university_name") or "").strip().lower(),
    )
