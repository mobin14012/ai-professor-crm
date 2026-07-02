#!/usr/bin/env python3
import argparse
import sys
import logging

from src.utils import setup_logging, load_env
from src.enrich_professors import run_enrich_professors
from src.discover_authors import run_discover_by_university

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

    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    setup_logging(level)

    logger.info(f"Mode: {args.mode}")
    logger.info(f"Input: {args.input}")
    logger.info(f"Output: {args.output}")

    if args.mode == "enrich-professors":
        run_enrich_professors(args.input, args.output)
    elif args.mode == "discover-by-university":
        run_discover_by_university(
            args.input,
            args.output,
            max_authors_per_university=args.max_authors_per_university,
        )

    logger.info("Pipeline complete.")


if __name__ == "__main__":
    main()
