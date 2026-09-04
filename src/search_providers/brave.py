import requests

from src.search_providers.base import SearchProvider, SearchResult


class BraveSearchProvider(SearchProvider):
    name = "brave"
    endpoint = "https://api.search.brave.com/res/v1/web/search"

    def search(self, query, max_results=10):
        if not self.configured():
            return []
        response = requests.get(
            self.endpoint,
            params={"q": query, "count": max_results},
            headers={
                "X-Subscription-Token": self.api_key,
                "Accept": "application/json",
                "User-Agent": self.user_agent,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        results = []
        for item in (data.get("web") or {}).get("results") or []:
            url = item.get("url")
            if url:
                results.append(
                    SearchResult(
                        url=url,
                        title=item.get("title") or "",
                        snippet=item.get("description") or "",
                    )
                )
        return results[:max_results]
