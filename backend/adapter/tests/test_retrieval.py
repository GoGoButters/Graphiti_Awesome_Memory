"""Raw-episode retrieval: normalization, identifier passes, fusion and dedupe."""
import asyncio

import pytest

from app.services import retrieval


def test_normalize_joins_digit_groups():
    assert "4800" in retrieval.normalize_for_search("цена 4 800 €")
    assert "4800" in retrieval.normalize_for_search("4\u00a0800")
    # Versions and IPs keep their shape
    assert "3.4.7" in retrieval.normalize_for_search("Remnawave 3.4.7")
    assert "192.168.1.164" in retrieval.normalize_for_search("стенд 192.168.1.164")


def test_normalize_adds_cyrillic_stems():
    text = retrieval.normalize_for_search("тестового релея")
    # Original word plus its 4-letter stem, so other word forms match
    assert "тестового" in text and "тест" in text
    assert "релея" in text and "реле" in text
    assert "ё" not in retrieval.normalize_for_search("Ёлка")


def test_query_terms_drop_stop_words():
    terms = retrieval._query_terms("какая текущая версия панели Remnawave")
    assert "версия" in terms and "remnawave" in terms
    assert "какая" not in terms and "панели" not in terms


def test_identifiers_pick_exact_values():
    terms = retrieval._query_terms("IP 192.168.1.164 и версия 3.4.7 и токен stop_xtr")
    idents = retrieval._identifiers(terms)
    assert "192.168.1.164" in idents
    assert "3.4.7" in idents
    assert "stop_xtr" in idents


def test_lucene_query_escapes_specials():
    query = retrieval._lucene_query(["a+b", "c:d", "stop_xtr"])
    assert "\\+" in query and "\\:" in query
    assert "stop_xtr" in query


def test_snippet_windows_around_the_match():
    content = "x" * 2000 + " IP 192.168.1.164 " + "y" * 2000
    snippet = retrieval._snippet(content, ["192.168.1.164"], size=200)
    assert "192.168.1.164" in snippet
    assert len(snippet) <= 200


def test_dedupe_ranked_drops_restatements():
    candidates = [
        {"kind": "fact", "text": "Денис — сооснователь Smart Tester Solutions"},
        {"kind": "fact", "text": "Денис — сооснователь Smart Tester Solutions."},
        {"kind": "episode", "text": "Вадим работает над прокси-панелью Remnawave"},
    ]
    kept = retrieval.dedupe_ranked(candidates)
    assert len(kept) == 2


def test_rank_candidates_falls_back_to_rrf_without_reranker():
    class Boom:
        async def rank(self, query, passages):
            raise RuntimeError("429")

    candidates = [{"kind": "fact", "text": "a"}, {"kind": "episode", "text": "b"}]
    ranked, reranked = asyncio.run(retrieval.rank_candidates(Boom(), "q", candidates))
    assert reranked is False
    assert ranked[0]["score"] > ranked[1]["score"]


def test_rank_candidates_uses_cross_encoder_scores():
    class Fake:
        async def rank(self, query, passages):
            return [("b", 0.9), ("a", 0.1)]

    candidates = [{"kind": "fact", "text": "a"}, {"kind": "episode", "text": "b"}]
    ranked, reranked = asyncio.run(retrieval.rank_candidates(Fake(), "q", candidates))
    assert reranked is True
    assert ranked[0]["text"] == "b"


def test_answer_gate_reads_no_data():
    class NoData:
        async def generate_response(self, messages, max_tokens=None):
            return "NO_DATA"

    class Answers:
        async def generate_response(self, messages, max_tokens=None):
            return "3.4.7"

    assert asyncio.run(retrieval.answer_gate(NoData(), "версия?", ["..."], timeout=1)) is False
    assert asyncio.run(retrieval.answer_gate(Answers(), "версия?", ["..."], timeout=1)) is True
