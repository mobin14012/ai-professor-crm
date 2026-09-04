import time
import logging
from urllib.parse import quote

import requests
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.utils import get_config, make_cache_key, cache_get, cache_set, extract_openalex_id

logger = logging.getLogger(__name__)

BASE_URL = "https://api.openalex.org"
MAX_PER_PAGE = 100


class OpenAlexClient:
    def __init__(self):
        self.api_key = get_config("OPENALEX_API_KEY")
        self.mailto = get_config("OPENALEX_MAILTO")
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "OpenAlex-CRM-Pipeline/1.0"})
        self._last_request_time = 0.0
        self._min_interval = 0.05  # 50ms between requests (well within rate limits)

    def _build_params(self, params=None):
        params = dict(params or {})
        if self.api_key:
            params["api_key"] = self.api_key
        if self.mailto:
            params["mailto"] = self.mailto
        return params

    def _rate_limit(self):
        elapsed = time.time() - self._last_request_time
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request_time = time.time()

    @retry(
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        retry=retry_if_exception_type(
            (requests.exceptions.RequestException,)
        ),
    )
    def _request(self, endpoint, params=None):
        url = f"{BASE_URL}{endpoint}"
        params = self._build_params(params)
        self._rate_limit()
        resp = self.session.get(url, params=params, timeout=30)
        if resp.status_code == 429:
            retry_after = min(int(resp.headers.get("Retry-After", 5)), 60)
            logger.warning(f"429 received, retrying after {retry_after}s")
            time.sleep(retry_after)
            raise requests.exceptions.RequestException("429 Too Many Requests")
        if resp.status_code >= 500:
            logger.warning(f"Server error {resp.status_code} on {url}")
            raise requests.exceptions.RequestException(f"Server error {resp.status_code}")
        resp.raise_for_status()
        return resp.json()

    def get(self, endpoint, params=None, use_cache=True):
        if use_cache:
            key = make_cache_key(endpoint, params or {})
            cached = cache_get(key)
            if cached is not None:
                logger.debug(f"Cache hit for {endpoint}")
                return cached
        result = self._request(endpoint, params)
        if use_cache:
            cache_set(key, result)
        return result

    def get_paginated(self, endpoint, params=None, max_results=None):
        params = dict(params or {})
        params["per_page"] = MAX_PER_PAGE
        results = []
        page = 1
        while True:
            params["page"] = page
            data = self.get(endpoint, params)
            batch = data.get("results", [])
            if not batch:
                break
            results.extend(batch)
            if max_results and len(results) >= max_results:
                results = results[:max_results]
                break
            total = data.get("meta", {}).get("count", 0)
            if len(results) >= total:
                break
            page += 1
            if page > 100:
                break
        return results

    def get_cursor_paginated(self, endpoint, params=None, max_results=None):
        params = dict(params or {})
        params["per_page"] = MAX_PER_PAGE
        params["cursor"] = "*"
        results = []
        while True:
            data = self.get(endpoint, params)
            batch = data.get("results", [])
            if not batch:
                break
            results.extend(batch)
            if max_results and len(results) >= max_results:
                results = results[:max_results]
                break
            next_cursor = data.get("meta", {}).get("next_cursor")
            if not next_cursor:
                break
            params["cursor"] = next_cursor
        return results

    def search_institutions(self, query):
        params = {"search": query, "per_page": 10, "select": "id,display_name,country_code,type,works_count,cited_by_count,display_name_alternatives"}
        return self.get("/institutions", params).get("results", [])

    def get_institution(self, inst_id):
        params = {"select": "id,display_name,country_code,type,works_count,cited_by_count,display_name_alternatives,geo"}
        return self.get(f"/institutions/{extract_openalex_id(inst_id)}", params)

    def search_authors(self, query, institution_id=None):
        params = {"search": query, "per_page": 25, "select": "id,display_name,orcid,works_count,cited_by_count,last_known_institutions,summary_stats,topics,x_concepts,counts_by_year"}
        if institution_id:
            params["filter"] = f"last_known_institutions.id:{extract_openalex_id(institution_id)}"
        return self.get("/authors", params).get("results", [])

    def get_author(self, author_id):
        params = {"select": "id,display_name,orcid,works_count,cited_by_count,last_known_institutions,summary_stats,topics,x_concepts,counts_by_year"}
        return self.get(f"/authors/{extract_openalex_id(author_id)}", params)

    def get_author_works(self, author_id, sort="publication_date:desc", per_page=10):
        aid = extract_openalex_id(author_id)
        params = {
            "filter": f"authorships.author.id:{aid}",
            "sort": sort,
            "per_page": per_page,
            "select": "id,doi,title,publication_year,publication_date,cited_by_count,type,primary_location,authorships,concepts,topics,keywords,abstract_inverted_index,open_access,primary_topic",
        }
        return self.get("/works", params).get("results", [])

    def get_work_by_doi(self, doi):
        normalized = (doi or "").strip()
        normalized = normalized.replace("https://doi.org/", "").replace("http://doi.org/", "")
        normalized = normalized.replace("doi:", "", 1).strip()
        if not normalized:
            return None
        return self.get(f"/works/doi:{quote(normalized, safe='')}")

    def search_works_by_topic_and_institution(self, institution_id, topic_keywords, max_results=200):
        inst_id = extract_openalex_id(institution_id)
        params = {
            "filter": f"authorships.institutions.id:{inst_id}",
            "sort": "cited_by_count:desc",
            "per_page": MAX_PER_PAGE,
            "select": "id,doi,title,publication_year,publication_date,cited_by_count,type,primary_location,authorships,concepts,topics,keywords,abstract_inverted_index",
        }
        return self.get_paginated("/works", params, max_results=max_results)
