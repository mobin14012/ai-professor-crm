import logging

logger = logging.getLogger(__name__)

AI_ML_TOPIC_KEYWORDS = {
    "artificial intelligence", "machine learning", "deep learning",
    "computer vision", "natural language processing", "reinforcement learning",
    "robotics", "neural network", "data science", "large language model",
    "generative ai", "transformer", "representation learning",
    "supervised learning", "unsupervised learning", "nlp",
    "computer science", "intelligence", "knowledge", "reasoning",
    "planning", "perception", "autonomous", "optimization",
    "bayesian", "probabilistic", "statistical learning",
    "pattern recognition", "data mining", "predictive",
    "classification", "regression", "clustering",
    "medical ai", "trustworthy ai", "explainable ai",
    "federated learning", "transfer learning", "multi-agent",
    "human-robot interaction", "cognitive science",
    "computational linguistics", "information retrieval",
    "recommender system", "decision making",
}


def compute_ai_ml_relevance(author, works, institution_confidence=0.5):
    score = 0.0

    topics = author.get("topics", []) or []
    x_concepts = author.get("x_concepts", []) or []

    topic_keyword_score = 0
    max_topic_score = 40

    matched_topics = set()
    for t in topics:
        dn = (t.get("display_name") or "").lower()
        for kw in AI_ML_TOPIC_KEYWORDS:
            if kw in dn:
                matched_topics.add(dn)

    for c in x_concepts:
        dn = (c.get("display_name") or "").lower()
        score_val = c.get("score", 0)
        for kw in AI_ML_TOPIC_KEYWORDS:
            if kw in dn:
                matched_topics.add(dn)
                topic_keyword_score += score_val * 5

    topic_keyword_score = min(topic_keyword_score, max_topic_score)
    if topic_keyword_score == 0 and matched_topics:
        topic_keyword_score = 20
    score += topic_keyword_score

    recent_ai_ml_score = 0
    max_recent_score = 25
    if works:
        current_year = 2026
        recent_ai_works = 0
        total_recent = 0
        for w in works:
            year = w.get("publication_year")
            if year and year >= current_year - 5:
                total_recent += 1
                concepts = w.get("concepts", []) or []
                for c in concepts:
                    dn = (c.get("display_name") or "").lower()
                    if any(kw in dn for kw in AI_ML_TOPIC_KEYWORDS):
                        recent_ai_works += 1
                        break
        if total_recent > 0:
            ratio = recent_ai_works / total_recent
            recent_ai_ml_score = ratio * max_recent_score
    score += recent_ai_ml_score

    citations_score = 0
    max_cit_score = 15
    cited_by = author.get("cited_by_count", 0) or 0
    works_ct = author.get("works_count", 0) or 0
    if cited_by > 0 and works_ct > 0:
        avg_cites = cited_by / works_ct
        citations_score = min(avg_cites / 10, 1.0) * max_cit_score
    score += citations_score

    inst_score = institution_confidence * 10
    score += inst_score

    venue_topic_score = 0
    max_venue_score = 10
    if works:
        top_venues = set()
        for w in works[:20]:
            loc = w.get("primary_location") or {}
            source = loc.get("source") or {}
            sn = source.get("display_name") or ""
            if sn:
                top_venues.add(sn)
        ai_venues = {"neurips", "icml", "iclr", "aaai", "ijcai", "acl",
                     "cvpr", "eccv", "iccv", "arxiv", "jmlr",
                     "machine learning", "artificial intelligence",
                     "ieee transactions on pattern analysis",
                     "ieee transactions on neural networks",
                     "neural computation", "neural information processing"}
        matches = 0
        for v in top_venues:
            vl = v.lower()
            if any(av in vl for av in ai_venues):
                matches += 1
        venue_topic_score = min(matches * 3, max_venue_score)
    score += venue_topic_score

    return round(min(score, 100), 1)


def compute_confidence_score(author, institution_matched=True):
    score = 0
    if author.get("display_name"):
        score += 20
    if author.get("orcid"):
        score += 20
    if author.get("works_count", 0) > 0:
        score += 15
    if author.get("cited_by_count", 0) > 0:
        score += 10
    if author.get("summary_stats"):
        score += 10
    if institution_matched:
        score += 15
    if author.get("last_known_institutions"):
        score += 10
    return min(score, 100)
