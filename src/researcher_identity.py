import ast
import json
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlparse

from src.email_extractor import ExtractedEmail
from src.email_verifier import (
    domain_matches_institution,
    email_domain,
    is_academic_domain,
    is_generic_role_address,
    is_personal_email_domain,
)


@dataclass(frozen=True)
class ResearcherProfile:
    professor_name: str = ""
    given_name: str = ""
    middle_names: list[str] = field(default_factory=list)
    surname: str = ""
    initials: str = ""
    name_variants: list[str] = field(default_factory=list)
    university_name: str = ""
    current_affiliation: str = ""
    historical_institutions: list[str] = field(default_factory=list)
    orcid: str = ""
    professor_openalex_id: str = ""
    recent_papers: str = ""
    paper_details: list[dict] = field(default_factory=list)
    coauthors: list[str] = field(default_factory=list)
    research_topics: list[str] = field(default_factory=list)
    country: str = ""
    department: str = ""
    source_urls: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CandidateScore:
    score: int
    evidence: dict
    rejection_reason: str | None = None


def normalize_text(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", value).strip().lower()


def person_tokens(name):
    normalized = normalize_text(name)
    return [token for token in re.split(r"[^a-z0-9]+", normalized) if len(token) > 1]


def keyword_tokens(value, min_len=4):
    return {
        token
        for token in re.split(r"[^a-z0-9]+", normalize_text(value))
        if len(token) >= min_len
    }


def split_semicolon_field(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value or "").split(";") if item.strip()]


def parse_paper_details(value):
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, str) or not value.strip():
        return []
    raw = value.strip()
    for parser in (json.loads, ast.literal_eval):
        try:
            parsed = parser(raw)
        except Exception:
            continue
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def build_researcher_profile(row):
    source_urls = {}
    for column in ("profile_url", "faculty_url", "homepage_url", "email_source_url"):
        value = str(row.get(column) or "").strip()
        if value:
            source_urls[column] = value
    name_parts = person_tokens(row.get("professor_name") or "")
    given_name = name_parts[0] if name_parts else ""
    surname = name_parts[-1] if len(name_parts) > 1 else ""
    middle_names = name_parts[1:-1] if len(name_parts) > 2 else []
    initials = "".join(part[0] for part in name_parts if part)
    last_known = split_semicolon_field(row.get("historical_institutions"))
    if row.get("current_affiliation"):
        last_known.append(str(row.get("current_affiliation")))
    return ResearcherProfile(
        professor_name=str(row.get("professor_name") or "").strip(),
        given_name=given_name,
        middle_names=middle_names,
        surname=surname,
        initials=initials,
        name_variants=name_variants(row.get("professor_name") or ""),
        university_name=str(row.get("university_name") or "").strip(),
        current_affiliation=str(row.get("current_affiliation") or "").strip(),
        historical_institutions=list(dict.fromkeys(last_known)),
        orcid=str(row.get("orcid") or "").strip(),
        professor_openalex_id=str(row.get("professor_openalex_id") or "").strip(),
        recent_papers=str(row.get("recent_papers") or ""),
        paper_details=parse_paper_details(row.get("paper_details")),
        coauthors=split_semicolon_field(row.get("coauthors")),
        research_topics=split_semicolon_field(row.get("research_topics")),
        country=str(row.get("country") or "").strip(),
        department=str(row.get("department") or "").strip(),
        source_urls=source_urls,
    )


def name_variants(name):
    tokens = [token.lower() for token in re.split(r"[^A-Za-z0-9]+", str(name or "").strip()) if token]
    if not tokens:
        return []
    variants = [" ".join(tokens)]
    if len(tokens) >= 2:
        first = tokens[0]
        last = tokens[-1]
        middle = tokens[1:-1]
        variants.extend([f"{last} {first}", f"{first[0]} {last}", f"{first[0]}. {last}"])
        if middle:
            variants.extend([f"{first} {middle[0][0]} {last}", f"{first} {middle[0][0]}. {last}"])
        if "-" in str(name):
            variants.append(normalize_text(str(name).replace("-", " ")))
    return list(dict.fromkeys(variants))[:8]


def name_match_score(profile, text):
    name = normalize_text(profile.professor_name)
    if not name:
        return 0, False, False
    text_norm = normalize_text(text)
    if name and name in text_norm:
        return 34, True, False
    for variant in profile.name_variants:
        if variant and variant in text_norm:
            return 28, True, True
    tokens = person_tokens(profile.professor_name)
    if not tokens:
        return 0, False, False
    matched = sum(1 for token in tokens if re.search(rf"\b{re.escape(token)}\b", text_norm))
    if len(tokens) >= 2 and matched == len(tokens):
        return 24, True, True
    if len(tokens) >= 2 and tokens[-1] in text_norm and tokens[0][:1] in text_norm:
        return 16, True, True
    if matched >= 1 and len(tokens) == 1:
        return 12, True, True
    return 0, False, False


def local_part_similarity(email, professor_name):
    local_part = normalize_text((email or "").partition("@")[0])
    local_compact = re.sub(r"[^a-z0-9]", "", local_part)
    tokens = person_tokens(professor_name)
    if not local_compact or not tokens:
        return 0
    score = 0
    for token in tokens:
        if token in local_compact:
            score += 4
    if len(tokens) >= 2:
        first, last = tokens[0], tokens[-1]
        if local_compact in {
            first + last,
            last + first,
            first[0] + last,
            first + last[0],
            first + "." + last,
        }:
            score += 8
        elif local_compact.startswith(first[0]) and last in local_compact:
            score += 6
    return min(score, 14)


def _institution_match(profile, text):
    text_tokens = keyword_tokens(text, min_len=4)
    institution_text = " ".join([profile.university_name, profile.current_affiliation])
    institution_tokens = keyword_tokens(institution_text, min_len=4)
    institution_tokens -= {"university", "college", "school", "institute", "department"}
    if not institution_tokens:
        return False
    return bool(text_tokens & institution_tokens)


def _department_match(profile, text):
    if not profile.department:
        return False
    department_tokens = keyword_tokens(profile.department, min_len=4) - {"department", "school", "faculty"}
    if not department_tokens:
        return False
    return bool(keyword_tokens(text, min_len=4) & department_tokens)


def _historical_institution_match(profile, text, domain):
    current = normalize_text(profile.current_affiliation or profile.university_name)
    for institution in profile.historical_institutions:
        if not institution or normalize_text(institution) == current:
            continue
        if domain_matches_institution(domain, institution) or _institution_tokens_match(institution, text):
            return True
    return False


def _institution_tokens_match(institution, text):
    tokens = keyword_tokens(institution, min_len=4) - {"university", "college", "school", "institute", "department"}
    return bool(tokens and tokens & keyword_tokens(text, min_len=4))


def _paper_match(profile, text):
    text_norm = normalize_text(text)
    for paper in profile.paper_details[:10]:
        title = normalize_text(paper.get("title") or "")
        doi = normalize_text(paper.get("doi") or "")
        if title and len(title) > 12 and title in text_norm:
            return True, "paper_title_match"
        if doi and doi in text_norm:
            return True, "doi_match"
    return False, None


def _topic_match(profile, text):
    text_tokens = keyword_tokens(text, min_len=5)
    topic_tokens = set()
    for topic in profile.research_topics[:12]:
        topic_tokens |= keyword_tokens(topic, min_len=5)
    return bool(text_tokens & topic_tokens)


def _coauthor_near_candidate(profile, text):
    text_norm = normalize_text(text)
    for coauthor in profile.coauthors[:80]:
        coauthor_norm = normalize_text(coauthor)
        if coauthor_norm and coauthor_norm in text_norm:
            return coauthor
    return None


def _email_near_label(text, email):
    text_norm = normalize_text(text)
    email_norm = normalize_text(email)
    index = text_norm.find(email_norm)
    if index < 0:
        return False
    window = text_norm[max(0, index - 40): index + len(email_norm) + 40]
    return any(label in window for label in ("email", "e-mail", "contact", "mail"))


def _reference_or_editor_context(text):
    text_norm = normalize_text(text)
    return any(word in text_norm for word in ("references", "bibliography", "editor", "editorial office", "publisher", "webmaster"))


def _distance_to_email(text, name, email):
    text_norm = normalize_text(text)
    name_norm = normalize_text(name)
    email_norm = normalize_text(email)
    if not name_norm or not email_norm:
        return None
    email_index = text_norm.find(email_norm)
    if email_index < 0:
        return None
    positions = [match.start() for match in re.finditer(re.escape(name_norm), text_norm)]
    if not positions:
        return None
    return min(abs(email_index - position) for position in positions)


def page_has_many_people(text):
    email_count = len(re.findall(r"@", text or ""))
    return email_count >= 10


def source_priority_bonus(source_type):
    source_type = (source_type or "").lower()
    if source_type in {"input_profile_url", "input_faculty_url", "official_faculty_profile"}:
        return 12
    if source_type in {"input_homepage_url", "official_homepage", "input_email_source_url"}:
        return 10
    if source_type == "orcid_record":
        return 8
    if source_type in {"paper_landing_page", "public_pdf", "publisher_page"}:
        return 5
    if source_type == "institutional_repository_author_page":
        return 6
    return 0


def score_email_candidate(profile, candidate: ExtractedEmail, page_text=""):
    email = candidate.email
    domain = email_domain(email) or ""
    local_context = " ".join(
        str(part or "")
        for part in [candidate.source_title, candidate.context, candidate.source_url]
    )
    context = " ".join(
        str(part or "")
        for part in [local_context, page_text[:4000]]
    )
    local_score = local_part_similarity(email, profile.professor_name)
    name_score, name_match, near_name_match = name_match_score(profile, local_context)
    institution_match = _institution_match(profile, context)
    department_match = _department_match(profile, context)
    domain_match = domain_matches_institution(domain, profile.current_affiliation or profile.university_name)
    historical_match = _historical_institution_match(profile, context, domain)
    orcid_match = bool(profile.orcid and normalize_text(profile.orcid) in normalize_text(context))
    paper_match, paper_match_type = _paper_match(profile, context)
    topic_match = _topic_match(profile, context)
    corresponding_author = "corresponding author" in normalize_text(candidate.context)
    explicit_email_label = _email_near_label(candidate.context, email)
    reference_or_editor = _reference_or_editor_context(candidate.context)
    coauthor_name = _coauthor_near_candidate(profile, candidate.context)
    profile_name_distance = _distance_to_email(candidate.context, profile.professor_name, email)
    coauthor_name_distance = _distance_to_email(candidate.context, coauthor_name, email) if coauthor_name else None
    coauthor_closer_than_profile = (
        coauthor_name_distance is not None
        and (profile_name_distance is None or coauthor_name_distance < profile_name_distance)
    )
    generic_role = is_generic_role_address(email)
    personal_domain = is_personal_email_domain(domain)

    score = 0
    score += name_score
    if institution_match:
        score += 14
    if department_match:
        score += 6
    if domain_match:
        score += 14
    if historical_match and not domain_match:
        score += 14
    if orcid_match:
        score += 18
    if paper_match:
        score += 12
    if topic_match:
        score += 5
    if corresponding_author and name_match:
        score += 8
    if explicit_email_label:
        score += 6
    score += local_score
    if candidate.extraction_method == "mailto":
        score += 7
    score += source_priority_bonus(candidate.source_type)

    penalties = []
    if generic_role:
        penalties.append("generic_role_address")
        score -= 35
    if personal_domain:
        penalties.append("noninstitutional_personal_email")
        score -= 15
    if coauthor_name and (not name_match or coauthor_closer_than_profile):
        penalties.append("near_coauthor_not_researcher")
        score -= 45
    if page_has_many_people(page_text) and not name_match:
        penalties.append("page_contains_many_unrelated_emails")
        score -= 20
    if not name_match and not (orcid_match or paper_match):
        penalties.append("no_researcher_identity_match")
        score -= 20
    if candidate.source_type in {"search_result"} and not name_match:
        penalties.append("search_result_without_name_match")
        score -= 10
    if reference_or_editor and not corresponding_author:
        penalties.append("reference_or_editor_context")
        score -= 25

    if is_academic_domain(domain) and not domain_match:
        score += 4

    score = max(0, min(100, int(round(score))))
    rejection_reason = None
    if generic_role:
        rejection_reason = "generic_department_or_role_address"
    elif coauthor_name and (not name_match or coauthor_closer_than_profile):
        rejection_reason = "candidate_context_matches_coauthor"
    elif not name_match and not orcid_match and not paper_match:
        rejection_reason = "insufficient_identity_evidence"
    elif reference_or_editor and not corresponding_author:
        rejection_reason = "reference_or_editor_email"

    relationship = classify_email_relationship(profile, domain, institution_match, domain_match, personal_domain, generic_role, context)
    evidence = {
        "name_match": name_match,
        "name_match_score": min(name_score * 3, 100),
        "near_name_match": near_name_match,
        "institution_match": institution_match,
        "department_match": department_match,
        "historical_institution_match": historical_match,
        "domain_match": domain_match,
        "orcid_match": orcid_match,
        "paper_match": paper_match,
        "paper_match_type": paper_match_type,
        "topic_match": topic_match,
        "corresponding_author_label": corresponding_author,
        "corresponding_author_match": corresponding_author and name_match,
        "explicit_email_label": explicit_email_label,
        "local_part_similarity_score": local_score,
        "local_part_match_score": min(local_score * 7, 100),
        "generic_role_address": generic_role,
        "personal_domain": personal_domain,
        "relationship": relationship,
        "coauthor_context": coauthor_name,
        "profile_name_distance_to_email": profile_name_distance,
        "coauthor_name_distance_to_email": coauthor_name_distance,
        "penalties": penalties,
    }
    return CandidateScore(score=score, evidence=evidence, rejection_reason=rejection_reason)


def classify_email_relationship(profile, domain, institution_match, domain_match, personal_domain, generic_role, context):
    if generic_role:
        if "lab" in normalize_text(context):
            return "lab_contact"
        if "department" in normalize_text(context):
            return "department_contact"
        return "generic_contact"
    if personal_domain:
        return "researcher_controlled_professional"
    if domain_match or institution_match:
        return "current_professional"
    for institution in profile.historical_institutions:
        if institution and domain_matches_institution(domain, institution):
            return "historical_professional"
    return "ambiguous"


def candidate_to_evidence_record(candidate, candidate_score, accepted=False):
    domain = email_domain(candidate.email) or ""
    evidence_hash = str(abs(hash("|".join([candidate.email, candidate.source_url, candidate.context]))))
    return {
        "email": candidate.email,
        "source_url": candidate.source_url,
        "source_type": candidate.source_type,
        "source_title": candidate.source_title,
        "source_domain": domain_from_url(candidate.source_url),
        "score": candidate_score.score,
        "confidence_label": confidence_label(candidate_score.score),
        "relationship": candidate_score.evidence.get("relationship", "ambiguous"),
        "name_match": candidate_score.evidence.get("name_match", False),
        "institution_match": candidate_score.evidence.get("institution_match", False),
        "department_match": candidate_score.evidence.get("department_match", False),
        "domain_match": candidate_score.evidence.get("domain_match", False),
        "paper_match": candidate_score.evidence.get("paper_match", False),
        "orcid_match": candidate_score.evidence.get("orcid_match", False),
        "name_match_score": candidate_score.evidence.get("name_match_score", 0),
        "local_part_match_score": candidate_score.evidence.get("local_part_match_score", 0),
        "email_near_name": candidate_score.evidence.get("profile_name_distance_to_email") is not None,
        "explicit_email_label": candidate_score.evidence.get("explicit_email_label", False),
        "corresponding_author_match": candidate_score.evidence.get("corresponding_author_match", False),
        "mx_valid": None,
        "page_last_modified": None,
        "first_seen_at": None,
        "last_checked_at": None,
        "context": candidate.context,
        "evidence_context": candidate.context,
        "evidence_hash": evidence_hash,
        "email_domain": domain,
        "accepted": accepted,
        "rejection_reason": None if accepted else candidate_score.rejection_reason,
    }


def confidence_label(score):
    if score >= 90:
        return "verified_public"
    if score >= 80:
        return "high_confidence_public"
    if score >= 65:
        return "manual_review"
    return "rejected"


def infer_professional_email(profile, domains):
    tokens = person_tokens(profile.professor_name)
    if len(tokens) < 2:
        return None, None
    first, last = tokens[0], tokens[-1]
    for domain in domains:
        clean_domain = (domain or "").lower().strip(".")
        if not clean_domain or is_personal_email_domain(clean_domain):
            continue
        if not domain_matches_institution(clean_domain, profile.current_affiliation or profile.university_name):
            continue
        inferred = f"{first}.{last}@{clean_domain}"
        return inferred, "firstname.lastname@institution-domain"
    return None, None


def domain_from_url(url):
    parsed = urlparse(url or "")
    return (parsed.hostname or "").lower()
