"""Answer shape: one ranked list, stale marking, language of topics."""
from app.services import retrieval
from app.services.communities import detect_language
from app.services.memory_service import _mark_superseded, _ranked_results


def test_ranked_results_keeps_order_and_kinds():
    ranked = [
        {"kind": "episode", "score": 0.9, "text": "record", "payload": {"text": "r", "memory": "M",
                                                                        "created_at": "2026-12-08"}},
        {"kind": "fact", "score": 0.8, "text": "fact", "payload": {"fact": "f", "memory": "M",
                                                                   "created_at": "2026-12-07",
                                                                   "stale": False}},
        {"kind": "topic", "score": 0.7, "text": "topic", "payload": {"name": "T", "summary": "s"}},
    ]
    results = _ranked_results(ranked, no_data=False)
    assert [r["kind"] for r in results] == ["episode", "fact", "topic"]
    assert results[0]["text"] == "r"
    assert results[1]["kind"] == "fact" and results[1]["stale"] is False


def test_ranked_results_empty_when_no_data():
    assert _ranked_results([{"kind": "fact", "score": 1.0, "text": "x", "payload": {"fact": "x"}}],
                           no_data=True) == []


def test_superseded_marks_older_record_with_shared_identifier():
    results = [
        {"kind": "episode", "date": "2026-12-08",
         "text": "релей подписки compton перенесён с 89.22.236.178 на 194.117.80.31"},
        {"kind": "episode", "date": "2026-12-08 00:00:00",
         "text": "для compton сделан выделенный релей на 89.22.236.178"},
    ]
    _mark_superseded(results)
    assert results[1].get("probably_outdated") is True
    assert not results[0].get("probably_outdated")


def test_superseded_ignores_unrelated_records():
    results = [
        {"kind": "episode", "date": "2026-12-08", "text": "сервер Remnawave перенесён на новый хост"},
        {"kind": "episode", "date": "2026-12-07", "text": "нода Yandex CDN перезапущена"},
    ]
    _mark_superseded(results)
    assert not results[1].get("probably_outdated")


def test_detect_language():
    assert detect_language("Перенесли релей на новый адрес") == "ru"
    assert detect_language("The relay was moved to a new address") == "en"
    assert detect_language("2026-12-08: 192.168.1.164") == "ru"  # nothing to go by: keep the memory's


def test_shares_term_filters_unrelated_text():
    assert retrieval.shares_term("какой IP тестового стенда", "тестовый стенд на 192.168.1.164")
    assert not retrieval.shares_term("курс биткоина", "нода Yandex CDN перезапущена")
