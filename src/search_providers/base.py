from dataclasses import dataclass


@dataclass(frozen=True)
class SearchResult:
    url: str
    title: str = ""
    snippet: str = ""
    source_type: str = "search_result"


class SearchProvider:
    name = "base"

    def __init__(self, api_key="", timeout=15, user_agent="OpenAlexProfessorCRM/1.2 academic-contact-enrichment"):
        self.api_key = api_key
        self.timeout = timeout
        self.user_agent = user_agent

    def configured(self):
        return bool(self.api_key)

    def search(self, query, max_results=10):
        raise NotImplementedError


class NullSearchProvider(SearchProvider):
    name = "none"

    def configured(self):
        return False

    def search(self, query, max_results=10):
        return []


def get_search_provider(provider_name, api_key="", timeout=15, user_agent="OpenAlexProfessorCRM/1.2 academic-contact-enrichment"):
    provider_name = (provider_name or "").strip().lower()
    if not provider_name or provider_name in {"none", "disabled"}:
        return NullSearchProvider(api_key=api_key, timeout=timeout, user_agent=user_agent)
    if provider_name == "bing":
        from src.search_providers.bing import BingSearchProvider

        return BingSearchProvider(api_key=api_key, timeout=timeout, user_agent=user_agent)
    if provider_name == "brave":
        from src.search_providers.brave import BraveSearchProvider

        return BraveSearchProvider(api_key=api_key, timeout=timeout, user_agent=user_agent)
    if provider_name == "serpapi":
        from src.search_providers.serpapi import SerpAPISearchProvider

        return SerpAPISearchProvider(api_key=api_key, timeout=timeout, user_agent=user_agent)
    return NullSearchProvider(api_key=api_key, timeout=timeout, user_agent=user_agent)
