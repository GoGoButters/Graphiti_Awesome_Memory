"""Raw-episode retrieval: normalization, identifier passes, fusion and dedupe."""
import asyncio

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
    assert "какая" not in terms and "кака" not in terms


def test_query_terms_are_capped():
    terms = retrieval._query_terms(" ".join(f"слово{i}" for i in range(80)))
    assert len(terms) <= 32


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


def test_redact_masks_credentials():
    text = "pass: 123 password: hunter2 token=abcdef ghp_" + "a" * 30 + " sk-" + "b" * 30
    masked = retrieval.redact(text)
    assert "hunter2" not in masked and "abcdef" not in masked
    assert "a" * 30 not in masked and "b" * 30 not in masked
    assert "[redacted]" in masked
    # Ordinary text is untouched
    assert retrieval.redact("версия панели 3.4.7") == "версия панели 3.4.7"


def test_dedupe_ranked_drops_restatements():
    candidates = [
        {"kind": "fact", "text": "Денис — сооснователь Smart Tester Solutions"},
        {"kind": "fact", "text": "Денис — сооснователь Smart Tester Solutions."},
        {"kind": "episode", "text": "Вадим работает над прокси-панелью Remnawave"},
    ]
    kept = retrieval.dedupe_ranked(candidates)
    assert len(kept) == 2
    assert kept[1]["text"].startswith("Вадим")


def test_dedupe_keeps_short_facts_that_differ():
    candidates = [
        {"kind": "fact", "text": "Нода Yandex CDN имеет IP 77.105.133.24"},
        {"kind": "fact", "text": "Нода Yandex CDN имеет IP 188.72.103.4"},
    ]
    assert len(retrieval.dedupe_ranked(candidates)) == 2


def test_rank_candidates_falls_back_to_rrf_without_reranker():
    class Boom:
        async def rank(self, query, passages):
            raise RuntimeError("429")

    candidates = [{"kind": "fact", "text": "a"}, {"kind": "episode", "text": "b"}]
    ranked, mode = asyncio.run(retrieval.rank_candidates(Boom(), "q", candidates))
    assert mode == "rrf"
    assert ranked[0]["score"] > ranked[1]["score"]


def test_rank_candidates_uses_cross_encoder_scores():
    class Fake:
        async def rank(self, query, passages):
            return [("b", 0.9), ("a", 0.1)]

    candidates = [{"kind": "fact", "text": "a"}, {"kind": "episode", "text": "b"}]
    ranked, mode = asyncio.run(retrieval.rank_candidates(Fake(), "q", candidates))
    assert mode == "cross_encoder"
    assert ranked[0]["text"] == "b"


class _FakeCompletions:
    def __init__(self, content):
        self.content = content

    async def create(self, **kwargs):
        class Msg:
            pass

        msg = Msg()
        msg.content = self.content
        choice = Msg()
        choice.message = msg
        resp = Msg()
        resp.choices = [choice]
        return resp


class _FakeClient:
    def __init__(self, content):
        self.chat = type("Chat", (), {})()
        self.chat.completions = _FakeCompletions(content)


def test_answer_gate_reads_no_data():
    assert asyncio.run(retrieval.answer_gate(
        _FakeClient('{"summary": "NO_DATA"}'), "m", "версия?", ["..."])) is False
    assert asyncio.run(retrieval.answer_gate(
        _FakeClient("3.4.7"), "m", "версия?", ["..."])) is True
    assert asyncio.run(retrieval.answer_gate(None, "m", "версия?", ["..."])) is None


def test_value_regexes_match_neo4j_style_patterns():
    import re as _re

    ip = retrieval._VALUE_REGEXES["ip"]
    assert _re.match(ip, "2026-12-06: тестовый стенд, адрес 192.168.1.164, nginx")
    assert not _re.match(ip, "тестовый стенд без адреса")
    # (?s) lets the pattern span lines; the index text is lowercased
    assert _re.match(retrieval._VALUE_REGEXES["price"], "цена:\n4 800 eur")
    assert _re.match(retrieval._VALUE_REGEXES["version"], "обновили до 3.4.7")


def test_value_types_are_detected():
    assert retrieval.asked_value_types("какой IP тестового стенда") == ["ip"]
    assert "version" in retrieval.asked_value_types("какая версия панели")
    assert retrieval.asked_value_types("кто партнёр по Smart Tester") == []
    # "update" must not be read as a date question
    assert "date" not in retrieval.asked_value_types("n8n update 4 декабря")


def test_rank_candidates_falls_back_to_embeddings():
    class Boom:
        async def rank(self, query, passages):
            raise RuntimeError("402")

    class Embedder:
        async def create_batch(self, texts):
            # query, "a", "b": "a" is the closest to the query vector
            return [[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]]

    candidates = [{"kind": "fact", "text": "a"}, {"kind": "episode", "text": "b"}]
    ranked, mode = asyncio.run(
        retrieval.rank_candidates(Boom(), "q", candidates, embedder=Embedder())
    )
    assert mode == "embedding"
    assert ranked[0]["text"] == "a"
