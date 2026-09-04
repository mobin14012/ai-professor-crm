import html
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(
    r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,63}\b",
    re.IGNORECASE,
)

EXAMPLE_EMAILS = {
    "example@example.com",
    "name@example.com",
    "user@example.com",
    "test@example.com",
    "email@example.com",
    "firstname.lastname@example.edu",
}

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico")

GENERIC_LOCAL_PARTS = {
    "admin",
    "administrator",
    "admissions",
    "contact",
    "department",
    "enquiries",
    "enquiry",
    "help",
    "info",
    "office",
    "postmaster",
    "reception",
    "secretary",
    "staff",
    "support",
    "webmaster",
}

PERSONAL_EMAIL_DOMAINS = {
    "aol.com",
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "icloud.com",
    "live.com",
    "mail.com",
    "me.com",
    "msn.com",
    "outlook.com",
    "proton.me",
    "protonmail.com",
    "qq.com",
    "yahoo.com",
    "yandex.com",
    "zoho.com",
}

ACADEMIC_DOMAIN_SUFFIXES = (
    ".edu",
    ".edu.au",
    ".ac.uk",
    ".ac.nz",
    ".ac.jp",
    ".ac.kr",
    ".edu.sg",
    ".edu.cn",
    ".edu.hk",
    ".edu.my",
    ".edu.tr",
)


@dataclass(frozen=True)
class EmailValidation:
    email: str | None
    valid: bool
    domain: str | None = None
    is_personal_domain: bool = False
    is_generic_role: bool = False
    domain_has_dns: bool | None = None
    rejection_reason: str | None = None


def clean_email_address(value):
    if value is None:
        return None
    value = html.unescape(str(value)).strip()
    if value.lower().strip(".,;:!?()[]{}<>\\\"'").endswith(IMAGE_EXTENSIONS):
        return None
    value = value.replace("%40", "@").replace("%2e", ".").replace("%2E", ".")
    value = value.strip(".,;:!?()[]{}<>\\\"'")
    match = EMAIL_RE.search(value)
    if not match:
        return None

    email = match.group(0).lower().strip(".,;:!?()[]{}<>\\\"'")
    local_part, _, domain = email.partition("@")
    if not local_part or not domain:
        return None
    if email in EXAMPLE_EMAILS:
        return None
    if email.endswith(IMAGE_EXTENSIONS):
        return None
    if ".." in local_part or ".." in domain:
        return None
    if domain.startswith("-") or domain.endswith("-") or ".-" in domain or "-." in domain:
        return None
    if any(part.startswith("-") or part.endswith("-") for part in domain.split(".")):
        return None
    return email


def mask_email(email):
    cleaned = clean_email_address(email)
    if not cleaned:
        return "<invalid-email>"
    local_part, _, domain = cleaned.partition("@")
    if len(local_part) <= 1:
        masked_local = "*"
    elif len(local_part) <= 3:
        masked_local = local_part[0] + "*" * (len(local_part) - 1)
    else:
        masked_local = local_part[0] + "***" + local_part[-1]
    return f"{masked_local}@{domain}"


def email_domain(email):
    cleaned = clean_email_address(email)
    if not cleaned:
        return None
    return cleaned.partition("@")[2]


def is_personal_email_domain(domain):
    return (domain or "").lower().strip(".") in PERSONAL_EMAIL_DOMAINS


def is_academic_domain(domain):
    domain = (domain or "").lower().strip(".")
    return domain.endswith(ACADEMIC_DOMAIN_SUFFIXES)


def is_generic_role_address(email):
    cleaned = clean_email_address(email)
    if not cleaned:
        return False
    local_part = cleaned.partition("@")[0]
    normalized = re.sub(r"[^a-z]", "", local_part.lower())
    return local_part.lower() in GENERIC_LOCAL_PARTS or normalized in GENERIC_LOCAL_PARTS


def _tokens(value, min_len=3):
    return {
        token
        for token in re.split(r"[^a-z0-9]+", (value or "").lower())
        if len(token) >= min_len
    }


def domain_matches_institution(domain, institution_name):
    domain = (domain or "").lower().strip(".")
    if not domain or not institution_name:
        return False
    domain_tokens = set(domain.replace(".", " ").replace("-", " ").split())
    institution_tokens = _tokens(institution_name)
    stop_words = {"university", "college", "institute", "school", "the", "of", "and"}
    institution_tokens = institution_tokens - stop_words
    if not institution_tokens:
        return is_academic_domain(domain)
    return bool(domain_tokens & institution_tokens)


def domain_has_dns_records(domain, timeout=2.0, resolver=None):
    domain = (domain or "").lower().strip(".")
    if not domain:
        return False

    if resolver is not None:
        try:
            resolver.resolve(domain, "MX", lifetime=timeout)
            return True
        except Exception:
            try:
                resolver.resolve(domain, "A", lifetime=timeout)
                return True
            except Exception:
                return False

    try:
        import dns.resolver  # type: ignore

        dns_resolver = dns.resolver.Resolver()
        dns_resolver.lifetime = timeout
        dns_resolver.timeout = timeout
        try:
            dns_resolver.resolve(domain, "MX")
            return True
        except Exception:
            dns_resolver.resolve(domain, "A")
            return True
    except ImportError:
        try:
            socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
            return True
        except socket.gaierror:
            return False
    except Exception:
        return False


def validate_email_address(
    value,
    allow_personal_domains=False,
    validate_dns=False,
    dns_timeout=2.0,
    resolver=None,
):
    email = clean_email_address(value)
    if not email:
        return EmailValidation(None, False, rejection_reason="malformed_email")

    domain = email.partition("@")[2]
    is_personal = is_personal_email_domain(domain)
    if is_personal and not allow_personal_domains:
        return EmailValidation(
            email,
            False,
            domain=domain,
            is_personal_domain=True,
            is_generic_role=is_generic_role_address(email),
            rejection_reason="personal_email_domain_not_allowed",
        )

    dns_ok = None
    if validate_dns:
        dns_ok = domain_has_dns_records(domain, timeout=dns_timeout, resolver=resolver)
        if not dns_ok:
            return EmailValidation(
                email,
                False,
                domain=domain,
                is_personal_domain=is_personal,
                is_generic_role=is_generic_role_address(email),
                domain_has_dns=False,
                rejection_reason="domain_dns_validation_failed",
            )

    return EmailValidation(
        email,
        True,
        domain=domain,
        is_personal_domain=is_personal,
        is_generic_role=is_generic_role_address(email),
        domain_has_dns=dns_ok,
    )


def host_is_publicly_routable(host):
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        return ip.is_global
    except ValueError:
        return True
