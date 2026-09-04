import csv
import json
from pathlib import Path

from src.utils import now_iso, sanitize_row_for_spreadsheet, write_jsonl

TEMPORARY_ERROR_STATUSES = {"search_provider_error", "rate_limited", "timeout", "dns_error", "temporary_error", "internal_error", "page_blocked"}
ACCEPTED_STATUSES = {"verified_public", "high_confidence_public"}


def write_email_sidecars(output_path, rows, previous_rows=None):
    output_dir = Path(output_path).parent
    output_dir.mkdir(parents=True, exist_ok=True)
    write_email_report(output_dir / "email_enrichment_report.json", rows)
    write_manual_review(output_dir / "email_manual_review.csv", rows)
    write_accepted_jsonl(output_dir / "accepted_emails.jsonl", rows)
    write_rejected_jsonl(output_dir / "rejected_email_candidates.jsonl", rows)
    write_history(output_dir / "email_history.jsonl", rows, previous_rows or [])


def write_email_report(path, rows):
    total = len(rows)
    statuses = {}
    pages = []
    source_success = {}
    blocked = 0
    for row in rows:
        status = row.get("email_status") or ""
        statuses[status] = statuses.get(status, 0) + 1
        pages.append(_int(row.get("email_pages_fetched")))
        blocked += _int(row.get("email_pages_blocked"))
        source_type = row.get("email_source_type") or ""
        if row.get("email") and source_type:
            source_success[source_type] = source_success.get(source_type, 0) + 1
    report = {
        "generated_at": now_iso(),
        "total_professors": total,
        "professors_with_verified_email": statuses.get("verified_public", 0),
        "professors_with_high_confidence_email": statuses.get("high_confidence_public", 0),
        "professors_needing_manual_review": statuses.get("manual_review", 0),
        "professors_with_no_public_email": statuses.get("not_publicly_found", 0) + statuses.get("not_found", 0),
        "professors_not_fully_searched_because_of_errors": sum(count for status, count in statuses.items() if status in TEMPORARY_ERROR_STATUSES),
        "average_pages_inspected": round(sum(pages) / max(len(pages), 1), 2),
        "search_provider_usage": _sum_field(rows, "email_search_queries_count"),
        "cache_hit_rate": None,
        "source_type_success_rate": source_success,
        "domain_level_block_rate": blocked,
        "status_counts": statuses,
    }
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def write_manual_review(path, rows):
    fields = [
        "professor_name", "university_name", "candidate_email", "candidate_score", "candidate_status",
        "source_url", "source_type", "evidence_context", "positive_signals", "negative_signals",
        "rejection_reasons", "recommended_action",
    ]
    review_rows = []
    for row in rows:
        for candidate in _json_list(row.get("email_candidates_json")):
            score = _int(candidate.get("score"))
            if 60 <= score < _int(row.get("email_confidence") or 80) or candidate.get("rejection_reason"):
                review_rows.append({
                    "professor_name": row.get("professor_name"),
                    "university_name": row.get("university_name"),
                    "candidate_email": candidate.get("email"),
                    "candidate_score": score,
                    "candidate_status": "manual_review" if score >= 65 else "rejected",
                    "source_url": candidate.get("source_url"),
                    "source_type": candidate.get("source_type"),
                    "evidence_context": candidate.get("context"),
                    "positive_signals": json.dumps({k: v for k, v in candidate.items() if k.endswith("match") and v}, ensure_ascii=False),
                    "negative_signals": candidate.get("rejection_reason") or "",
                    "rejection_reasons": candidate.get("rejection_reason") or "",
                    "recommended_action": "review_source" if score >= 65 else "reject_unless_manual_evidence",
                })
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(sanitize_row_for_spreadsheet(row) for row in review_rows)


def write_accepted_jsonl(path, rows):
    output = []
    for row in rows:
        for item in _json_list(row.get("accepted_emails_json")):
            output.append({"professor_openalex_id": row.get("professor_openalex_id"), "professor_name": row.get("professor_name"), **item})
    write_jsonl(str(path), output)


def write_rejected_jsonl(path, rows):
    output = []
    for row in rows:
        for item in _json_list(row.get("email_candidates_json")):
            if not item.get("accepted"):
                output.append({"professor_openalex_id": row.get("professor_openalex_id"), "professor_name": row.get("professor_name"), **item})
    write_jsonl(str(path), output)


def write_history(path, rows, previous_rows):
    previous = {_row_key(row): row for row in previous_rows}
    changes = []
    for row in rows:
        old = previous.get(_row_key(row), {})
        old_email = old.get("primary_email") or old.get("email") or ""
        new_email = row.get("primary_email") or row.get("email") or ""
        if new_email and not old_email:
            change_type = "new_email_found"
        elif old_email and new_email and old_email != new_email:
            change_type = "primary_email_changed"
        elif _int(row.get("email_confidence")) > _int(old.get("email_confidence")):
            change_type = "confidence_increased"
        elif _int(row.get("email_confidence")) < _int(old.get("email_confidence")) and old_email:
            change_type = "confidence_decreased"
        else:
            continue
        changes.append({
            "professor_openalex_id": row.get("professor_openalex_id"),
            "professor_name": row.get("professor_name"),
            "email": new_email or old_email,
            "previous_status": old.get("email_status"),
            "new_status": row.get("email_status"),
            "previous_score": old.get("email_confidence"),
            "new_score": row.get("email_confidence"),
            "change_type": change_type,
            "source_url": row.get("email_source_url"),
            "checked_at": now_iso(),
        })
    write_jsonl(str(path), changes)


def should_process_email_row(existing_row, only_missing=False, retry_errors=False, force=False):
    if force or not existing_row:
        return True
    status = existing_row.get("email_status") or ""
    email = existing_row.get("primary_email") or existing_row.get("email") or ""
    if retry_errors:
        return status in TEMPORARY_ERROR_STATUSES
    if only_missing:
        return not email or status in {"not_publicly_found", "not_found", "manual_review", "rejected", "lookup_disabled"}
    return False


def preserve_stronger_email_evidence(new_row, old_row, force=False):
    if force or not old_row:
        return new_row
    old_score = _int(old_row.get("email_confidence"))
    new_score = _int(new_row.get("email_confidence"))
    old_email = old_row.get("primary_email") or old_row.get("email") or ""
    if old_email and old_score > new_score:
        for key in new_row:
            if key.startswith("email_") or key in {"email", "primary_email", "all_public_emails", "accepted_email_count", "accepted_emails_json", "inferred_email", "inferred_email_pattern"}:
                new_row[key] = old_row.get(key)
    return new_row


def _json_list(value):
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _int(value):
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _sum_field(rows, field):
    return sum(_int(row.get(field)) for row in rows)


def _row_key(row):
    return (row.get("professor_openalex_id") or "", (row.get("professor_name") or "").lower(), (row.get("university_name") or "").lower())
