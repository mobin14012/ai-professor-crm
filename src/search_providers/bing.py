import requests

from src.search_providers.base import SearchProvider, SearchResult


class BingSearchProvider(SearchProvider):
    name = "bing"
    endpoint = "https://api.bing.microsoft.com/v7.0/search"

    def search(self, query, max_results=10):
        if not self.configured():
            return []
        response = requests.get(
            self.endpoint,
            params={"q": query, "count": max_results, "responseFilter": "Webpages"},
            headers={
                "Ocp-Apim-Subscription-Key": self.api_key,
                "User-Agent": self.user_agent,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        results = []
        for item in (data.get("webPages") or {}).get("value") or []:
            url = item.get("url")
            if url:
                results.append(
                    SearchResult(
                        url=url,
                        title=item.get("name") or "",
                        snippet=item.get("snippet") or "",
                    )
                )
        return results[:max_results]
