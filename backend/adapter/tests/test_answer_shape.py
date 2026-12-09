"""Answer shape: one ranked list, stale marking, language of topics."""
from app.services import retrieval
from app.services.communities import detect_language
from app.services.memory_service import _mark_superseded, _merge_results


def test_merge_results_sorts_by_score():
    results = _merge_results(
        [{"kind": "fact", "score": 0.8, "text": "fact", "date": "2026-12-07", "stale": False}],
        [{"kind": "episode", "score": 0.9, "text": "record", "date": "2026-12-08"}],
        [{"kind": "topic", "score": 0.7, "text": "topic"}],
    )
    assert [r["kind"] for r in results] == ["episode", "fact", "topic"]
    assert results[1]["stale"] is False


def test_superseded_marks_older_record_with_shared_identifier():
    results = [
        {"kind": "episode", "date": "2026-12-08 01:00:00",
         "text": "релей подписки compton перенесён с 89.22.236.178 на 194.117.80.31"},
        {"kind": "episode", "date": "2026-12-07 10:00:00",
         "text": "для compton сделан выделенный релей на 89.22.236.178"},
    ]
    _mark_superseded(results)
    assert results[1].get("probably_outdated") is True
    assert not results[0].get("probably_outdated")


def test_superseded_ignores_unrelated_records():
    results = [
        {"kind": "episode", "date": "2026-12-08 10:00:00", "text": "сервер Remnawave перенесён на новый хост"},
        {"kind": "episode", "date": "2026-12-07 10:00:00", "text": "нода Yandex CDN перезапущена"},
    ]
    _mark_superseded(results)
    assert not results[1].get("probably_outdated")


def test_superseded_needs_a_shared_identifier():
    results = [
        {"kind": "episode", "date": "2026-12-08 10:00:00",
         "text": "теперь сервер Remnawave работает через nginx"},
        {"kind": "episode", "date": "2026-12-07 10:00:00",
         "text": "сервер Remnawave перенесён на новый хост"},
    ]
    _mark_superseded(results)
    # same subject words, but no shared identifier: not a supersession signal
    assert not results[1].get("probably_outdated")


def test_detect_language():
    assert detect_language("Перенесли релей на новый адрес") == "ru"
    assert detect_language("The relay was moved to a new address") == "en"
    assert detect_language("2026-12-08: 192.168.1.164") == "ru"  # nothing to go by: keep the memory's


def test_shares_term_filters_unrelated_text():
    assert retrieval.shares_term("какой IP тестового стенда", "тестовый стенд на 192.168.1.164")
    assert not retrieval.shares_term("курс биткоина", "нода Yandex CDN перезапущена")
