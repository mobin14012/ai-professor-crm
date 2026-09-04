import html
import io
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from src.email_verifier import EMAIL_RE, clean_email_address

logger = logging.getLogger(__name__)

CONTEXT_CHARS = 180


@dataclass(frozen=True)
class ExtractedEmail:
    email: str
    context: str
    source_url: str = ""
    source_type: str = ""
    source_title: str = ""
    extraction_method: str = "text"
    pdf_page_number: int | None = None
    pdf_context: str = ""
    pdf_document_title: str = ""


def normalize_obfuscated_email_text(text):
    normalized = html.unescape(text or "")
    normalized = normalized.replace("\u0040", "@").replace("&#64;", "@")
    normalized = normalized.replace("%40", "@").replace("%2e", ".").replace("%2E", ".")
    normalized = re.sub(
        r"\s*(?:\[|\(|\{)\s*at\s*(?:\]|\)|\})\s*",
        "@",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"(?<=\w)\s+at\s+(?=[\w.-]+\s+(?:dot|DOT)\s+)",
        "@",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"(?<=\w)\s+AT\s+(?=\w)",
        "@",
        normalized,
    )
    normalized = re.sub(
        r"\s*(?:\[|\(|\{)\s*dot\s*(?:\]|\)|\})\s*",
        ".",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"(?<=\w)\s+dot\s+(?=\w)",
        ".",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"(?<=\w)\s*@\s*(?=\w)", "@", normalized)
    normalized = re.sub(r"(?<=\w)\s*\.\s*(?=\w)", ".", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized


def _clean_context(text):
    text = re.sub(r"\s+", " ", html.unescape(text or "")).strip()
    if len(text) > CONTEXT_CHARS:
        return text[: CONTEXT_CHARS - 3].rstrip() + "..."
    return text


def _context_for_match(text, start, end):
    left = max(0, start - CONTEXT_CHARS // 2)
    right = min(len(text), end + CONTEXT_CHARS // 2)
    return _clean_context(text[left:right])


def extract_emails_from_text(
    text,
    source_url="",
    source_type="",
    source_title="",
    extraction_method="text",
):
    normalized = normalize_obfuscated_email_text(text)
    candidates = []
    seen = set()
    for match in EMAIL_RE.finditer(normalized):
        email = clean_email_address(match.group(0))
        if not email:
            continue
        key = (email, extraction_method, match.start())
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            ExtractedEmail(
                email=email,
                context=_context_for_match(normalized, match.start(), match.end()),
                source_url=source_url,
                source_type=source_type,
                source_title=source_title,
                extraction_method=extraction_method,
            )
        )
    return candidates


def _page_title(soup):
    if soup.title and soup.title.get_text(strip=True):
        return soup.title.get_text(" ", strip=True)
    heading = soup.find(["h1", "h2"])
    if heading:
        return heading.get_text(" ", strip=True)
    return ""


def _metadata_text(soup):
    parts = []
    for tag in soup.find_all("meta"):
        content = tag.get("content")
        if content:
            parts.append(content)
    return " ".join(parts)


def _accessibility_text(soup):
    parts = []
    for tag in soup.find_all(True):
        for attr in ("alt", "aria-label", "title", "data-email", "content"):
            value = tag.get(attr)
            if value:
                parts.append(str(value))
    return " ".join(parts)


def _script_texts(soup):
    json_ld = []
    script_vars = []
    for tag in soup.find_all("script"):
        text = tag.string or tag.get_text(" ", strip=True)
        if not text:
            continue
        script_type = (tag.get("type") or "").lower()
        if "ld+json" in script_type:
            try:
                parsed = json.loads(text)
                json_ld.append(json.dumps(parsed, ensure_ascii=False))
            except Exception:
                json_ld.append(text)
        elif "@" in text or " at " in text.lower() or "[at]" in text.lower():
            script_vars.append(text)
    return " ".join(json_ld), " ".join(script_vars)


def _mailto_candidates(soup, source_url, source_type, source_title):
    candidates = []
    for tag in soup.find_all("a", href=True):
        href = tag.get("href") or ""
        if not href.lower().startswith("mailto:"):
            continue
        raw = unquote(href[7:].split("?", 1)[0].split("#", 1)[0])
        email = clean_email_address(raw)
        if not email:
            continue
        label = tag.get_text(" ", strip=True) or raw
        context = _clean_context(f"{label} {raw}")
        candidates.append(
            ExtractedEmail(
                email=email,
                context=context,
                source_url=source_url,
                source_type=source_type,
                source_title=source_title,
                extraction_method="mailto",
            )
        )
    return candidates


def extract_emails_from_html(page_html, source_url="", source_type="web_page"):
    soup = BeautifulSoup(page_html or "", "html.parser")
    source_title = _page_title(soup)
    candidates = _mailto_candidates(soup, source_url, source_type, source_title)
    candidates.extend(_structured_record_candidates(soup, source_url, source_type, source_title))

    metadata = _metadata_text(soup)
    if metadata:
        candidates.extend(
            extract_emails_from_text(
                metadata,
                source_url=source_url,
                source_type=source_type,
                source_title=source_title,
                extraction_method="metadata",
            )
        )

    json_ld, script_vars = _script_texts(soup)
    if json_ld:
        candidates.extend(
            extract_emails_from_text(
                json_ld,
                source_url=source_url,
                source_type=source_type,
                source_title=source_title,
                extraction_method="json_ld",
            )
        )
    if script_vars:
        candidates.extend(
            extract_emails_from_text(
                script_vars,
                source_url=source_url,
                source_type=source_type,
                source_title=source_title,
                extraction_method="script_variable",
            )
        )

    accessibility = _accessibility_text(soup)
    if accessibility:
        candidates.extend(
            extract_emails_from_text(
                accessibility,
                source_url=source_url,
                source_type=source_type,
                source_title=source_title,
                extraction_method="accessibility_text",
            )
        )

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    visible_text = soup.get_text(" ", strip=True)
    candidates.extend(
        extract_emails_from_text(
            visible_text,
            source_url=source_url,
            source_type=source_type,
            source_title=source_title,
            extraction_method="visible_text",
        )
    )
    return dedupe_extracted_emails(candidates)


def _structured_record_candidates(soup, source_url, source_type, source_title):
    candidates = []
    selectors = [
        "tr",
        "li",
        "dl",
        "div[class*=faculty]",
        "div[class*=profile]",
        "div[class*=person]",
        "div[class*=people]",
        "div[class*=staff]",
        "article",
        "section",
        "[itemscope]",
        "[typeof]",
    ]
    for selector in selectors:
        for node in soup.select(selector):
            text = node.get_text(" ", strip=True)
            if "@" not in normalize_obfuscated_email_text(text) and " at " not in text.lower() and "[at]" not in text.lower():
                continue
            method = "directory_record" if selector in {"tr", "li", "dl"} else "faculty_card"
            candidates.extend(
                extract_emails_from_text(
                    text,
                    source_url=source_url,
                    source_type=source_type,
                    source_title=source_title,
                    extraction_method=method,
                )
            )
    return candidates


def extract_text_from_pdf_bytes(pdf_bytes, max_pages=5):
    try:
        from pypdf import PdfReader
    except ImportError:
        logger.warning("pypdf is not installed; PDF email extraction skipped")
        return ""

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = []
        for page in reader.pages[:max_pages]:
            pages.append(page.extract_text() or "")
        return "\n".join(pages)
    except Exception as exc:
        logger.debug("PDF parsing failed: %s", exc)
        return ""


def extract_emails_from_pdf(pdf_bytes, source_url="", source_type="public_pdf"):
    title = urlparse(source_url).path.rsplit("/", 1)[-1] if source_url else "PDF"
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        candidates = []
        metadata_title = ""
        try:
            metadata_title = str((reader.metadata or {}).get("/Title") or "")
        except Exception:
            metadata_title = ""
        for page_number, page in enumerate(reader.pages[:5], start=1):
            text = page.extract_text() or ""
            page_candidates = extract_emails_from_text(
                text,
                source_url=source_url,
                source_type=source_type,
                source_title=metadata_title or title,
                extraction_method="pdf_text",
            )
            for candidate in page_candidates:
                candidates.append(
                    ExtractedEmail(
                        email=candidate.email,
                        context=candidate.context,
                        source_url=candidate.source_url,
                        source_type=candidate.source_type,
                        source_title=candidate.source_title,
                        extraction_method=candidate.extraction_method,
                        pdf_page_number=page_number,
                        pdf_context=candidate.context,
                        pdf_document_title=metadata_title or title,
                    )
                )
        return dedupe_extracted_emails(candidates)
    except Exception:
        text = extract_text_from_pdf_bytes(pdf_bytes)
        return dedupe_extracted_emails(
            extract_emails_from_text(
                text,
                source_url=source_url,
                source_type=source_type,
                source_title=title,
                extraction_method="pdf_text",
            )
        )


def extract_emails_from_vcard(vcard_text, source_url="", source_type="linked_page"):
    normalized_lines = []
    for line in str(vcard_text or "").splitlines():
        upper = line.upper()
        if upper.startswith(("FN", "N:", "ORG", "TITLE", "EMAIL")) or "@" in line:
            normalized_lines.append(line.replace("EMAIL", "").replace(";", " ").replace(":", " "))
    return dedupe_extracted_emails(
        extract_emails_from_text(
            " ".join(normalized_lines),
            source_url=source_url,
            source_type=source_type,
            source_title="vCard",
            extraction_method="vcard",
        )
    )


def dedupe_extracted_emails(candidates):
    best_by_email = {}
    method_rank = {
        "mailto": 5,
        "visible_text": 4,
        "json_ld": 3,
        "metadata": 2,
        "script_variable": 1,
        "accessibility_text": 2,
        "directory_record": 5,
        "faculty_card": 5,
        "pdf_text": 4,
        "vcard": 5,
        "text": 1,
    }
    for candidate in candidates:
        current = best_by_email.get(candidate.email)
        if current is None:
            best_by_email[candidate.email] = candidate
            continue
        current_rank = method_rank.get(current.extraction_method, 0)
        new_rank = method_rank.get(candidate.extraction_method, 0)
        if new_rank > current_rank or (
            new_rank == current_rank and len(candidate.context) > len(current.context)
        ):
            best_by_email[candidate.email] = candidate
    return sorted(best_by_email.values(), key=lambda item: item.email)
