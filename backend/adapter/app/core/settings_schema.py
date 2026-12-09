"""
Settings managed in the web UI: which fields, how they are grouped and shown.

Each model slot is a (base_url, api_key, model) triple that can be checked
with a live call before it is saved (see settings_service.test_slot).
"""
from typing import Any, Dict, List

# slot -> (base_url field, api_key field, model field, kind)
MODEL_SLOTS: Dict[str, Dict[str, str]] = {
    "llm": {"base_url": "LLM_BASE_URL", "api_key": "LLM_API_KEY", "model": "LLM_MODEL", "kind": "llm",
            "label": "Основная модель", "help": "Извлечение фактов и сущностей из записей."},
    "llm_fast": {"base_url": "LLM_FAST_BASE_URL", "api_key": "LLM_FAST_API_KEY", "model": "LLM_FAST_MODEL",
                 "kind": "llm", "label": "Быстрая модель",
                 "help": "Описания тем (communities). Дешёвая модель без рассуждений."},
    "embedding": {"base_url": "EMBEDDING_BASE_URL", "api_key": "EMBEDDING_API_KEY", "model": "EMBEDDING_MODEL",
                  "kind": "embedding", "label": "Эмбеддинги",
                  "help": "Векторный поиск. Смена модели требует пересчёта всех векторов."},
    "reranker": {"base_url": "RERANKER_BASE_URL", "api_key": "RERANKER_API_KEY", "model": "RERANKER_MODEL",
                 "kind": "reranker", "label": "Реранкер",
                 "help": "Cross-encoder для точности поиска (endpoint /rerank). Необязателен."},
}

# Slots that must be set for memory to work
REQUIRED_SLOTS = ("llm", "llm_fast", "embedding")

# Plain settings: field -> metadata. type: str | text | int | float | bool | select
FIELDS: List[Dict[str, Any]] = [
    # Models (on the main model's endpoint)
    {"key": "LLM_EDGE_MODEL", "group": "models", "type": "str",
     "label": "Модель для дедупликации и устаревания фактов",
     "help": "Решает, заменяет ли новый факт старый. Пусто — основная модель. Слабая модель здесь "
             "ошибочно помечает верные факты устаревшими."},
    {"key": "ROUTER_MODEL", "group": "models", "type": "str", "label": "Модель роутера записей",
     "help": "Раскладывает записи родительского профиля по дочерним. Пусто — основная модель."},
    # Extraction
    {"key": "CUSTOM_EXTRACTION_INSTRUCTIONS", "group": "extraction", "type": "text",
     "label": "Дополнительные инструкции извлечения",
     "help": "Добавляются к промпту извлечения фактов."},
    {"key": "LLM_REASONING_EFFORT", "group": "extraction", "type": "select", "options": ["", "low", "medium", "high"],
     "label": "Reasoning effort основной модели", "help": "Пусто — не передавать."},
    {"key": "LLM_MAX_TOKENS", "group": "extraction", "type": "int", "label": "Лимит токенов ответа"},
    {"key": "SKIP_TRIVIAL_MESSAGES", "group": "extraction", "type": "bool",
     "label": "Пропускать пустые сообщения", "help": "«ок», «спасибо» и подобное не отправляются в LLM."},
    {"key": "MEMORY_LANGUAGE", "group": "extraction", "type": "select",
     "options": ["auto", "ru", "en", "de", "fi"],
     "label": "Язык памяти", "help": "auto — язык, на котором написано большинство записей."},
    # Search
    {"key": "USE_RERANKER", "group": "search", "type": "bool", "label": "Использовать реранкер"},
    {"key": "RERANKER_TIMEOUT", "group": "search", "type": "int", "label": "Таймаут реранкера, с"},
    {"key": "RERANKER_MAX_RETRIES", "group": "search", "type": "int", "label": "Повторы реранкера"},
    {"key": "SEARCH_MIN_SCORE", "group": "search", "type": "float", "label": "Минимальная релевантность"},
    {"key": "SEARCH_EPISODES_ENABLED", "group": "search", "type": "bool",
     "label": "Искать по тексту записей", "help": "Точные значения (IP, версии, цены) попадают в выдачу из самих записей."},
    {"key": "SEARCH_EPISODES_LIMIT", "group": "search", "type": "int", "label": "Записей-кандидатов"},
    {"key": "SEARCH_EPISODES_MAX_SHOWN", "group": "search", "type": "int", "label": "Записей в выдаче"},
    {"key": "SEARCH_ANSWER_GATE", "group": "search", "type": "bool",
     "label": "Проверять, есть ли ответ", "help": "Ниже порога уверенности быстрая модель решает, отвечают ли записи на вопрос."},
    {"key": "SEARCH_GATE_BELOW_SCORE", "group": "search", "type": "float", "label": "Порог уверенности"},
    {"key": "SEARCH_EXCLUDE_INVALID", "group": "search", "type": "bool",
     "label": "Скрывать устаревшие факты", "help": "Агенты всё равно могут запросить историю."},
    {"key": "SEARCH_RECENCY_WEIGHT", "group": "search", "type": "float", "label": "Вес свежести (0–1)"},
    {"key": "SEARCH_RECENCY_HALF_LIFE_DAYS", "group": "search", "type": "float", "label": "Полураспад свежести, дней"},
    {"key": "SEARCH_COMMUNITIES_LIMIT", "group": "search", "type": "int", "label": "Тем в результатах поиска"},
    # Queue
    {"key": "EPISODE_CONCURRENCY", "group": "queue", "type": "int", "label": "Параллельная обработка записей"},
    {"key": "EPISODE_MAX_ATTEMPTS", "group": "queue", "type": "int", "label": "Попыток на запись"},
    {"key": "EPISODE_RETRY_AFTER_MINUTES", "group": "queue", "type": "int", "label": "Повтор через, мин"},
    # Maintenance
    {"key": "CONSOLIDATION_ENABLED", "group": "maintenance", "type": "bool", "label": "Ночное обслуживание",
     "restart": True},
    {"key": "CONSOLIDATION_HOUR_UTC", "group": "maintenance", "type": "int", "label": "Час обслуживания (UTC)"},
    {"key": "CONSOLIDATION_DELETE_ORPHANS", "group": "maintenance", "type": "bool",
     "label": "Удалять сущности без упоминаний"},
    {"key": "CONSOLIDATION_COMMUNITIES", "group": "maintenance", "type": "bool", "label": "Обновлять темы ночью"},
    # Communities
    {"key": "COMMUNITY_NIGHTLY_LLM_BUDGET", "group": "communities", "type": "int",
     "label": "Бюджет вызовов LLM за ночь", "help": "0 — без ограничений."},
    {"key": "COMMUNITY_MIN_SIZE", "group": "communities", "type": "int", "label": "Минимальный размер темы"},
    {"key": "COMMUNITY_FULL_REBUILD_DAYS", "group": "communities", "type": "int", "label": "Полная пересборка, дней"},
    {"key": "COMMUNITY_RESUMMARY_GROWTH", "group": "communities", "type": "float",
     "label": "Пересобрать описание после роста на"},
    {"key": "COMMUNITY_SUMMARY_MAX_MEMBERS", "group": "communities", "type": "int", "label": "Членов в описании"},
    {"key": "COMMUNITY_UPDATE_BATCH", "group": "communities", "type": "int", "label": "Изменений на вызов"},
    {"key": "COMMUNITY_LLM_CONCURRENCY", "group": "communities", "type": "int", "label": "Параллельных вызовов"},
    # Backups
    {"key": "BACKUP_ENABLED", "group": "backup", "type": "bool", "label": "Ночной бэкап", "restart": True},
    {"key": "BACKUP_HOUR_UTC", "group": "backup", "type": "int", "label": "Час бэкапа (UTC)"},
    {"key": "BACKUP_KEEP", "group": "backup", "type": "int", "label": "Хранить архивов"},
    # Graph view
    {"key": "GRAPH_DEFAULT_NODES", "group": "graph", "type": "int", "label": "Узлов графа по умолчанию"},
    {"key": "GRAPH_MAX_NODES", "group": "graph", "type": "int", "label": "Максимум узлов графа"},
]

GROUPS = {
    "models": "Модели",
    "extraction": "Извлечение",
    "search": "Поиск",
    "queue": "Очередь записей",
    "maintenance": "Обслуживание",
    "communities": "Темы",
    "backup": "Бэкапы",
    "graph": "Граф",
}


def secret_keys() -> List[str]:
    return [s["api_key"] for s in MODEL_SLOTS.values()]


def managed_keys() -> List[str]:
    keys = [f["key"] for f in FIELDS]
    for s in MODEL_SLOTS.values():
        keys += [s["base_url"], s["api_key"], s["model"]]
    return keys
