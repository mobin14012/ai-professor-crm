import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from src.institution_resolver import is_official_institution_domain
from src.researcher_identity import normalize_text, person_tokens

TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "mc_cid", "mc_eid"}
RELEVANT_ANCHOR_WORDS = {
    "about", "academics", "biography", "bio", "contact", "cv", "curriculum", "directory", "email",
    "faculty", "homepage", "lab", "laboratory", "members", "people", "personal", "profile", "publications",
    "research", "researchers", "staff", "team", "vita", "vcard",
}
NEGATIVE_PATH_WORDS = {"news", "event", "events", "course", "courses", "student", "students", "calendar", "login", "signin"}


@dataclass(frozen=True)
class DiscoveredUrl:
    url: str
    source_type: str
    title: str = ""
    priority: int = 0
    depth: int = 0
    parent_url: str = ""
    provider: str = ""


def generate_name_variants(full_name, max_variants=8):
    tokens = [token for token in re.split(r"[^A-Za-z0-9]+", str(full_name or "").strip()) if token]
    if not tokens:
        return []
    variants = []
    canonical = " ".join(token.capitalize() for token in tokens)
    variants.append(canonical)
    if len(tokens) >= 2:
        first = tokens[0].capitalize()
        last = tokens[-1].capitalize()
        middle = [token.capitalize() for token in tokens[1:-1]]
        if middle:
            variants.append(f"{first} {middle[0][0]} {last}")
            variants.append(f"{first} {middle[0][0]}. {last}")
        variants.append(f"{last} {first}")
        variants.append(f"{first[0]} {last}")
        variants.append(f"{first[0]}. {last}")
        if "-" in str(full_name):
            variants.append(str(full_name).replace("-", " "))
    return list(dict.fromkeys(variants))[:max_variants]


def build_email_search_queries(profile, institution_identity, max_queries=10, second_pass=False):
    variants = generate_name_variants(profile.professor_name, max_variants=4 if not second_pass else 8)
    full_name = variants[0] if variants else profile.professor_name
    institution_name = institution_identity.institution_official_name or profile.current_affiliation or profile.university_name
    department = getattr(profile, "department", "") or ""
    domains = institution_identity.institution_official_domains[:3]
    query_templates = [
        'site:{domain} "{name}"',
        'site:{domain} "{name}" email',
        'site:{domain} "{name}" contact',
        'site:{domain} "{name}" faculty',
        'site:{domain} "{name}" professor',
        'site:{domain} "{name}" researcher',
        'site:{domain} "{name}" CV',
        'site:{domain} "{name}" directory',
        'site:{domain} "{name}" laboratory',
    ]
    queries = []
    for domain in domains:
        for variant in variants[:2]:
            for template in query_templates:
                queries.append(template.format(domain=domain, name=variant))
    if full_name and institution_name:
        queries.append(f'"{full_name}" "{institution_name}" email')
        queries.append(f'"{full_name}" "{institution_name}" faculty')
    if full_name and department:
        queries.append(f'"{full_name}" "{department}"')
    if full_name and profile.orcid:
        queries.append(f'"{full_name}" "{profile.orcid}"')
    paper_limit = 3 if second_pass else 1
    for paper in profile.paper_details[:paper_limit]:
        title = str(paper.get("title") or "").strip()
        if title and full_name:
            queries.append(f'"{full_name}" "{title}"')
    if second_pass and full_name:
        queries.append(f'"{full_name}" filetype:pdf')
        queries.append(f'"{full_name}" "curriculum vitae"')
        queries.append(f'"{full_name}" "corresponding author"')
    deduped = []
    seen = set()
    for query in queries:
        if query not in seen:
            seen.add(query)
            deduped.append(query)
        if len(deduped) >= max_queries:
            break
    return deduped


def normalize_candidate_url(raw_url):
    parsed = urlparse(str(raw_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k.lower() not in TRACKING_PARAMS])
    path = re.sub(r"/(?:index|default)\.(?:html?|aspx?)$", "/", parsed.path or "/", flags=re.IGNORECASE)
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", query, ""))


def classify_source_url(url, institution_identity=None, title="", parent_source_type=""):
    parsed = urlparse(url)
    domain = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    official = bool(institution_identity and is_official_institution_domain(domain, institution_identity))
    if path.endswith(".vcf"):
        return "linked_page"
    if path.endswith(".pdf") and any(word in path for word in ("cv", "vita", "resume")):
        return "official_cv_pdf" if official else "researcher_professional_site"
    if path.endswith(".pdf"):
        return "public_paper_pdf"
    if official and any(word in path for word in ("faculty", "profile", "profiles", "person", "people")):
        return "official_faculty_profile"
    if official and any(word in path for word in ("directory", "staff")):
        return "official_staff_directory"
    if official and any(word in path for word in ("lab", "labs", "laboratory", "group", "team")):
        return "official_lab_profile"
    if official and "~" in path:
        return "official_personal_homepage"
    if official:
        return "official_department_profile"
    if "orcid.org" in domain:
        return "orcid_record"
    if any(word in domain for word in ("repository", "dspace", "escholarship")):
        return "institutional_repository"
    if any(word in domain for word in ("conference", "workshop", "symposium")):
        return "conference_profile"
    if parent_source_type.startswith("official_"):
        return "researcher_professional_site"
    return "linked_page"


def source_priority(source_type):
    order = {
        "input_faculty_url": 100,
        "input_profile_url": 98,
        "input_homepage_url": 95,
        "input_email_source_url": 95,
        "official_faculty_profile": 92,
        "official_department_profile": 88,
        "official_staff_directory": 84,
        "official_lab_profile": 82,
        "official_personal_homepage": 80,
        "official_cv_pdf": 78,
        "institutional_repository": 72,
        "orcid_record": 68,
        "publisher_page": 64,
        "public_paper_html": 60,
        "public_paper_pdf": 58,
        "researcher_professional_site": 55,
        "conference_profile": 48,
        "academic_society_profile": 46,
        "search_result": 30,
        "linked_page": 25,
    }
    return order.get(source_type, 10)


def extract_relevant_links(html, base_url, profile, institution_identity, max_links=10, stay_on_trusted_domains=True, parent_source_type=""):
    soup = BeautifulSoup(html or "", "html.parser")
    full_name = normalize_text(profile.professor_name)
    links = []
    seen = set()
    for tag in soup.find_all("a", href=True):
        href = tag.get("href") or ""
        if href.startswith("mailto:") or href.startswith("javascript:") or href.startswith("#"):
            continue
        absolute = normalize_candidate_url(urljoin(base_url, href))
        if not absolute or absolute in seen:
            continue
        parsed = urlparse(absolute)
        path_text = normalize_text(parsed.path.replace("/", " ").replace("-", " ").replace("_", " "))
        anchor_text = normalize_text(tag.get_text(" ", strip=True) + " " + (tag.get("title") or "") + " " + (tag.get("aria-label") or ""))
        if any(word in path_text for word in NEGATIVE_PATH_WORDS):
            continue
        domain = parsed.hostname or ""
        official = is_official_institution_domain(domain, institution_identity) if institution_identity else False
        same_domain = domain == (urlparse(base_url).hostname or "")
        if stay_on_trusted_domains and not (official or same_domain or parent_source_type.startswith("official_")):
            continue
        relevant = bool(set(anchor_text.split()) & RELEVANT_ANCHOR_WORDS or set(path_text.split()) & RELEVANT_ANCHOR_WORDS)
        if full_name and full_name in (anchor_text + " " + path_text):
            relevant = True
        if not relevant:
            continue
        source_type = classify_source_url(absolute, institution_identity, parent_source_type=parent_source_type)
        seen.add(absolute)
        links.append(DiscoveredUrl(absolute, source_type, tag.get_text(" ", strip=True), source_priority(source_type), parent_url=base_url))
        if len(links) >= max_links:
            break
    return links


def extract_sitemap_urls(xml_text, profile, institution_identity, max_urls=25):
    urls = []
    full_name_tokens = person_tokens(profile.professor_name)
    for match in re.findall(r"<loc>(.*?)</loc>", xml_text or "", flags=re.IGNORECASE | re.DOTALL):
        url = normalize_candidate_url(match.strip())
        if not url:
            continue
        path = normalize_text(urlparse(url).path)
        if any(token in path for token in full_name_tokens if len(token) > 2) or set(path.split()) & RELEVANT_ANCHOR_WORDS:
            source_type = classify_source_url(url, institution_identity)
            urls.append(DiscoveredUrl(url, source_type, priority=source_priority(source_type)))
        if len(urls) >= max_urls:
            break
    return urls
