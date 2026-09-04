import os
import json
import csv
import hashlib
import datetime
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

SPREADSHEET_FORMULA_PREFIXES = ("=", "+", "-", "@")


def setup_logging(level=logging.INFO):
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def load_env(path="config.env"):
    path_obj = Path(path)
    if not path_obj.exists():
        path_obj = Path("config.example.env")
    if path_obj.exists():
        with open(path_obj) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if not value:
                    continue
                os.environ.setdefault(key, value)


def get_config(key, default=None):
    return os.environ.get(key, default)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def make_cache_key(endpoint, params):
    raw = endpoint + json.dumps(params, sort_keys=True)
    return hashlib.md5(raw.encode()).hexdigest()


CACHE_DIR = Path("data/cache")


def ensure_cache_dir():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def cache_get(key):
    if get_config("CACHE_ENABLED", "true").lower() != "true":
        return None
    ensure_cache_dir()
    path = CACHE_DIR / f"{key}.json"
    if not path.exists():
        return None
    age = datetime.datetime.now().timestamp() - path.stat().st_mtime
    ttl = float(get_config("CACHE_TTL_HOURS", "24")) * 3600
    if age > ttl:
        path.unlink(missing_ok=True)
        return None
    with open(path) as f:
        return json.load(f)


def cache_set(key, data):
    if get_config("CACHE_ENABLED", "true").lower() != "true":
        return
    ensure_cache_dir()
    path = CACHE_DIR / f"{key}.json"
    with open(path, "w") as f:
        json.dump(data, f)


def read_csv(path):
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)
    return rows


def write_csv(path, rows, fieldnames):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(sanitize_row_for_spreadsheet(row) for row in rows)


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, default=str, ensure_ascii=False) + "\n")


def extract_openalex_id(url):
    if not url:
        return None
    return url.rstrip("/").split("/")[-1]


def safe_get(dct, *keys, default=None):
    for key in keys:
        if isinstance(dct, dict):
            dct = dct.get(key)
        else:
            return default
        if dct is None:
            return default
    return dct if dct is not None else default


def escape_spreadsheet_cell(value):
    if isinstance(value, str) and value.startswith(SPREADSHEET_FORMULA_PREFIXES):
        return "'" + value
    return value


def sanitize_row_for_spreadsheet(row):
    return {key: escape_spreadsheet_cell(value) for key, value in row.items()}


def sanitize_rows_for_spreadsheet(rows):
    return [sanitize_row_for_spreadsheet(row) for row in rows]
