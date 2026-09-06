"""Unit tests for SerpApi result normalization."""

from app.ingest import flatten_news_results


def test_flatten_news_results_handles_clusters_and_duplicates() -> None:
    raw = [
        {
            "highlight": {"title": "Headline A", "link": "https://example.com/a"},
            "stories": [
                {"title": "Headline B", "link": "https://example.com/b"},
                {"title": "Duplicate", "link": "https://example.com/a"},
            ],
        }
    ]
    result = flatten_news_results(raw)
    assert [item["link"] for item in result] == [
        "https://example.com/a",
        "https://example.com/b",
    ]


def test_flatten_news_results_rejects_wrong_shape() -> None:
    assert flatten_news_results({"title": "not a list"}) == []

