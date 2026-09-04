#!/usr/bin/env python3
import argparse
import sys
import logging

from src.utils import setup_logging, load_env
from src.enrich_professors import run_enrich_professors
from src.discover_authors import run_discover_by_university
from src.email_enrichment import EmailEnrichmentConfig

logger = logging.getLogger(__name__)


def main():
    load_env()

    parser = argparse.ArgumentParser(
        description="OpenAlex AI/ML Professor CRM Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  Mode A: python src/main.py --mode enrich-professors \\\n"
            "    --input data/input/professors_seed.csv \\\n"
            "    --output data/output/openalex_professor_crm.csv\n\n"
            "  Mode A with public email enrichment: python src/main.py --mode enrich-professors \\\n"
            "    --input data/input/professors_seed.csv \\\n"
            "    --output data/output/openalex_professor_crm.csv \\\n"
            "    --find-public-emails --email-min-confidence 80 --email-max-pages 25\n\n"
            "  Mode B: python src/main.py --mode discover-by-university \\\n"
            "    --input data/input/universities_seed.csv \\\n"
            "    --output data/output/openalex_professor_crm.csv \\\n"
            "    --max-authors-per-university 50\n"
        ),
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=["enrich-professors", "discover-by-university"],
        help="enrich-professors: known list. discover-by-university: topic-based discovery.",
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to input CSV file",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Path to output CSV file (JSONL will be generated alongside)",
    )
    parser.add_argument(
        "--max-authors-per-university",
        type=int,
        default=50,
        help="Max authors per university in discovery mode (default: 50)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "--find-public-emails",
        action="store_true",
        help="Opt in to narrow public professional email enrichment. Disabled by default.",
    )
    parser.add_argument(
        "--email-min-confidence",
        type=int,
        default=None,
        help="Minimum confidence required to populate the primary email field (default: env or 80).",
    )
    parser.add_argument(
        "--email-max-pages",
        type=int,
        default=None,
        help="Maximum email-source pages to inspect per researcher (default: env or 25).",
    )
    parser.add_argument(
        "--email-max-queries",
        type=int,
        default=None,
        help="Maximum targeted search queries per researcher when a search API is configured.",
    )
    parser.add_argument(
        "--email-search-provider",
        choices=["none", "bing", "brave", "serpapi"],
        default=None,
        help="Optional configured search API provider. Search-result pages are never scraped.",
    )
    parser.add_argument(
        "--email-fallback-providers",
        default=None,
        help="Comma-separated fallback providers, for example bing,serpapi.",
    )
    parser.add_argument(
        "--email-request-delay-seconds",
        type=float,
        default=None,
        help="Per-domain delay between email-source fetches.",
    )
    parser.add_argument(
        "--email-request-timeout-seconds",
        type=float,
        default=None,
        help="Timeout for email-source HTTP requests.",
    )
    parser.add_argument(
        "--email-fetch-pdfs",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable public PDF inspection during email lookup.",
    )
    parser.add_argument(
        "--fetch-email-pdfs",
        dest="email_fetch_pdfs",
        action="store_true",
        default=None,
        help="Alias for --email-fetch-pdfs.",
    )
    parser.add_argument(
        "--email-link-depth",
        type=int,
        default=None,
        help="Maximum trusted-link traversal depth for email lookup.",
    )
    parser.add_argument(
        "--second-pass",
        action="store_true",
        help="Run the configured second-pass email recovery search for unresolved professors.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from an existing output file and preserve completed email evidence.",
    )
    parser.add_argument(
        "--only-missing-emails",
        action="store_true",
        help="Only rerun email lookup for blank, rejected, manual-review, not-found, or disabled email rows.",
    )
    parser.add_argument(
        "--retry-email-errors",
        action="store_true",
        help="Only retry temporary email lookup failures from an existing output file.",
    )
    parser.add_argument(
        "--force-email-recheck",
        action="store_true",
        help="Ignore previous final email decisions and recheck evidence.",
    )
    parser.add_argument(
        "--email-allow-personal-domains",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Allow noninstitutional personal email domains as candidates. Disabled by default.",
    )
    parser.add_argument(
        "--email-infer-patterns",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Suggest inferred emails separately in inferred_email. Never marks them verified.",
    )
    parser.add_argument(
        "--refresh-email-cache",
        action="store_true",
        help="Refresh email search, fetch, parse, and final-result caches.",
    )

    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    setup_logging(level)

    logger.info(f"Mode: {args.mode}")
    logger.info(f"Input: {args.input}")
    logger.info(f"Output: {args.output}")

    email_config = EmailEnrichmentConfig.from_env(
        enabled=True if args.find_public_emails else None,
        min_confidence=args.email_min_confidence,
        max_pages_per_researcher=args.email_max_pages,
        max_queries_per_researcher=args.email_max_queries,
        search_provider=args.email_search_provider,
        fallback_providers=[item.strip() for item in args.email_fallback_providers.split(",") if item.strip()] if args.email_fallback_providers else None,
        request_delay_seconds=args.email_request_delay_seconds,
        request_timeout_seconds=args.email_request_timeout_seconds,
        fetch_pdfs=args.email_fetch_pdfs,
        allow_personal_domains=args.email_allow_personal_domains,
        infer_email_patterns=args.email_infer_patterns,
        refresh_cache=True if args.refresh_email_cache else None,
        max_link_depth=args.email_link_depth,
        second_pass_enabled=True if args.second_pass else None,
        resume=True if args.resume else None,
        only_missing_emails=True if args.only_missing_emails else None,
        retry_email_errors=True if args.retry_email_errors else None,
        force_email_recheck=True if args.force_email_recheck else None,
    )
    if email_config.enabled:
        logger.info(
            "Public email enrichment enabled: min_confidence=%s max_pages=%s provider=%s",
            email_config.min_confidence,
            email_config.max_pages_per_researcher,
            email_config.search_provider,
        )
    else:
        logger.info("Public email enrichment disabled")

    if args.mode == "enrich-professors":
        run_enrich_professors(args.input, args.output, email_config=email_config)
    elif args.mode == "discover-by-university":
        run_discover_by_university(
            args.input,
            args.output,
            max_authors_per_university=args.max_authors_per_university,
            email_config=email_config,
        )

    logger.info("Pipeline complete.")


if __name__ == "__main__":
    main()
