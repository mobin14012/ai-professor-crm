import requests

from src.search_providers.base import SearchProvider, SearchResult


class SerpAPISearchProvider(SearchProvider):
    name = "serpapi"
    endpoint = "https://serpapi.com/search.json"

    def search(self, query, max_results=10):
        if not self.configured():
            return []
        response = requests.get(
            self.endpoint,
            params={
                "engine": "google",
                "q": query,
                "num": max_results,
                "api_key": self.api_key,
            },
            headers={"User-Agent": self.user_agent},
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        results = []
        for item in data.get("organic_results") or []:
            url = item.get("link")
            if url:
                results.append(
                    SearchResult(
                        url=url,
                        title=item.get("title") or "",
                        snippet=item.get("snippet") or "",
                    )
                )
        return results[:max_results]
