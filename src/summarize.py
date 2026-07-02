import re
import logging
from collections import Counter

logger = logging.getLogger(__name__)


def reconstruct_abstract(inverted_index):
    if not inverted_index:
        return None
    word_positions = []
    for word, positions in inverted_index.items():
        for pos in positions:
            word_positions.append((pos, word))
    word_positions.sort(key=lambda x: x[0])
    words = [wp[1] for wp in word_positions]
    return " ".join(words)


def extract_top_venues(works, top_n=5):
    venues = []
    for w in works:
        loc = w.get("primary_location") or {}
        source = loc.get("source") or {}
        name = source.get("display_name")
        if name:
            venues.append(name)
    counter = Counter(venues)
    return [v for v, _ in counter.most_common(top_n)]


def extract_research_themes(works, max_themes=5):
    topic_counter = Counter()
    concept_counter = Counter()
    for w in works:
        topics = w.get("topics") or []
        for t in topics:
            name = t.get("display_name")
            if name:
                topic_counter[name] += 1
        concepts = w.get("concepts", []) or []
        for c in concepts:
            name = c.get("display_name")
            if name:
                concept_counter[name] += 1
    combined = topic_counter + concept_counter
    return [t for t, _ in combined.most_common(max_themes)]


def generate_paper_summary(works):
    if not works:
        return None

    themes = extract_research_themes(works)
    top_venues = extract_top_venues(works)
    abstracts = []
    titles = []
    methods = Counter()
    datasets = Counter()
    latest_directions = []

    for w in works[:10]:
        title = w.get("title", "")
        if title:
            titles.append(title)
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
        if abstract:
            abstracts.append(abstract)
        text_for_analysis = (title + " " + (abstract or "")).lower()

        method_indicators = [
            "transformer", "cnn", "rnn", "lstm", "gan", "vae",
            "reinforcement learning", "deep learning", "svm", "random forest",
            "gradient boosting", "attention", "bert", "gpt", "diffusion",
            "neural network", "convolutional", "graph neural",
            "federated", "transfer learning", "meta-learning",
            "self-supervised", "contrastive", "active learning",
            "bayesian", "probabilistic", "variational",
        ]
        for m in method_indicators:
            if m in text_for_analysis:
                methods[m] += 1

        dataset_indicators = [
            "imagenet", "coco", "squad", "glue", "mnist", "cifar",
            "publaynet", "wikitext", "bookcorpus", "common crawl",
            "chestx-ray", "mimic", "cityscapes", "kitti",
        ]
        for d in dataset_indicators:
            if d in text_for_analysis:
                datasets[d] += 1

    summary_parts = ["### Research Themes"]
    if themes:
        summary_parts.append(", ".join(themes[:5]))
    else:
        summary_parts.append("No specific themes identified from OpenAlex metadata")

    summary_parts.append("\n### Recent Work (Last 10 Papers)")
    for t in titles[:5]:
        summary_parts.append(f"- {t}")

    if methods:
        summary_parts.append(f"\n### Methods Observed: {', '.join(m for m, _ in methods.most_common(5))}")
    if datasets:
        summary_parts.append(f"### Datasets Observed: {', '.join(d for d, _ in datasets.most_common(5))}")

    if works:
        sorted_works = sorted(
            works, key=lambda w: w.get("publication_year") or 0, reverse=True
        )
        latest = sorted_works[0]
        latest_year = latest.get("publication_year")
        latest_title = latest.get("title", "")
        summary_parts.append(f"\n### Latest Direction: {latest_title} ({latest_year})")

    return "\n".join(summary_parts)


def generate_research_gap(works):
    if not works:
        return None

    titles_text = " ".join(w.get("title", "") for w in works[:10]).lower()
    abstracts = []
    for w in works[:5]:
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
        if abstract:
            abstracts.append(abstract.lower())
    abstracts_text = " ".join(abstracts)
    combined = titles_text + " " + abstracts_text

    gaps = []

    evaluation_terms = ["evaluation", "benchmark", "empirical", "experiment", "real-world", "deployment"]
    if not any(t in combined for t in evaluation_terms):
        gaps.append("limited evidence of real-world deployment or large-scale evaluation in available abstracts")

    if "robustness" not in combined and "adversarial" not in combined:
        gaps.append("robustness and adversarial testing may be underexplored based on available metadata")

    low_resource_terms = ["low-resource", "low resource", "developing", "global south", "bangladesh", "underrepresented"]
    if not any(t in combined for t in low_resource_terms):
        gaps.append("limited evidence of low-resource-country evaluation in the available abstracts")

    if "fairness" not in combined and "bias" not in combined:
        gaps.append("fairness and bias analysis may be an extension area based on available metadata")

    if gaps:
        gap_text = "Possible gap: " + "; ".join(gaps[:3]) + "."
    else:
        gap_text = "Possible gap: available metadata does not clearly indicate an underexplored area."

    return gap_text


def generate_outreach_angle(author, works):
    if not author or not works:
        return None

    name = author.get("display_name", "the professor")
    sorted_works = sorted(
        works, key=lambda w: w.get("publication_year") or 0, reverse=True
    )
    latest = sorted_works[0] if sorted_works else None
    latest_title = latest.get("title", "latest research") if latest else "latest research"
    latest_year = latest.get("publication_year", "recent") if latest else "recent"

    themes = extract_research_themes(works)
    theme = themes[0].lower() if themes else "artificial intelligence"

    angle = (
        f"Reference {name}'s recent work '{latest_title}' ({latest_year}) on {theme}. "
        f"As an undergraduate researcher from Bangladesh, express interest in their {theme} research "
        f"and propose a small contribution such as replicating experiments on low-resource data "
        f"or exploring deployment challenges in developing-country contexts."
    )
    return angle
