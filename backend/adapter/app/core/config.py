import os
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    """
    Bootstrap values (Neo4j, ports) come from the environment. Everything else
    is managed in the web UI: values are stored in Neo4j and applied at runtime
    (see app.services.settings_service, which overlays them onto this object).
    Environment values of UI-managed fields only seed the store on first start.
    """

    PROJECT_NAME: str = "graphiti-memory"
    ENVIRONMENT: str = "production"

    # Neo4j (bootstrap)
    NEO4J_URI: str = "bolt://neo4j:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str = "password"

    # Legacy global key for the pre-profile /memory/* API. Empty = legacy API off.
    ADAPTER_API_KEY: str = ""
    ALLOWED_ORIGINS: str = ""

    # Directory with the built web UI ("" = do not serve it)
    STATIC_DIR: str = "/app/static"
    # Admin setup token lifetime
    SETUP_TOKEN_MINUTES: int = 15

    # --- UI-managed from here on -------------------------------------------

    # Main LLM (extraction)
    LLM_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""

    # Model for graphiti's small tasks during extraction: entity/fact dedup and
    # deciding whether a new fact invalidates an old one. "" = the main model.
    LLM_EDGE_MODEL: str = ""
    # Model of the write router (parent -> child memories). "" = the main model.
    ROUTER_MODEL: str = ""

    # Fast LLM (communities)
    LLM_FAST_BASE_URL: str = ""
    LLM_FAST_API_KEY: str = ""
    LLM_FAST_MODEL: str = ""

    # Embeddings
    EMBEDDING_BASE_URL: str = ""
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_MODEL: str = ""

    # Reranker
    RERANKER_BASE_URL: str = ""
    RERANKER_API_KEY: str = ""
    RERANKER_MODEL: str = ""

    # Extraction quality
    CUSTOM_EXTRACTION_INSTRUCTIONS: str = ""

    # Language of facts, records and topic summaries ("auto" = as written in the records)
    MEMORY_LANGUAGE: str = "auto"

    # Search quality
    SEARCH_MIN_SCORE: float = 0.3  # Min cross-encoder score (0.0 = no filtering)
    # Cosine similarity floor when the cross-encoder is unavailable. Calibrated on
    # the gold set: 0.65 gives 7/8 abstention but loses weak answers, 0.55 balances
    # recall and noise while the reranker account is empty.
    SEARCH_EMBEDDING_MIN_SCORE: float = 0.55
    USE_RERANKER: bool = True  # Use cross-encoder reranker; false = fallback to RRF
    RERANKER_TIMEOUT: int = 6  # seconds; the fusion falls back to RRF on timeout
    RERANKER_MAX_RETRIES: int = 1
    # Raw episode text in recall: exact values that extraction left in the record
    SEARCH_EPISODES_ENABLED: bool = True
    SEARCH_EPISODES_LIMIT: int = 12  # candidates fetched before fusion
    SEARCH_EPISODES_MAX_SHOWN: int = 4  # raw records returned with a query
    # Abstention: below this cross-encoder score the fast model decides whether the
    # records answer the question at all; a "no" is reported as no data.
    SEARCH_ANSWER_GATE: bool = True
    SEARCH_GATE_BELOW_SCORE: float = 0.55

    # Graph (per-user node limit for GET /admin/users/{id}/graph)
    GRAPH_DEFAULT_NODES: int = 300
    GRAPH_MAX_NODES: int = 3000
    GRAPH_MAX_EDGES_FACTOR: int = 4

    # LLM request tuning. Graphiti only sends reasoning effort to gpt-5/o-series models,
    # so other reasoning models (deepseek via litellm) fall back to the provider default
    # (often "high") and burn the whole output budget. "" = do not inject.
    LLM_REASONING_EFFORT: str = "low"
    LLM_MAX_TOKENS: int = 16384

    # Episode processing (PendingEpisode retry queue)
    EPISODE_MAX_ATTEMPTS: int = 3
    EPISODE_CONCURRENCY: int = 4
    EPISODE_RETRY_AFTER_MINUTES: int = 30

    # Search: temporal validity and recency
    SEARCH_EXCLUDE_INVALID: bool = True  # drop facts invalidated/expired by newer ones
    SEARCH_RECENCY_WEIGHT: float = 0.15  # 0 = pure relevance ordering
    SEARCH_RECENCY_HALF_LIFE_DAYS: float = 180.0

    # Ingestion: skip LLM extraction for trivial acknowledgements ("ok", "спасибо")
    SKIP_TRIVIAL_MESSAGES: bool = True

    # Nightly consolidation ("sleep-time" maintenance)
    CONSOLIDATION_ENABLED: bool = True
    CONSOLIDATION_HOUR_UTC: int = 3
    CONSOLIDATION_DELETE_ORPHANS: bool = False  # report only by default
    CONSOLIDATION_COMMUNITIES: bool = True  # nightly incremental update + weekly rebuild

    # Communities (topic clusters). All LLM work uses LLM_FAST_MODEL only.
    COMMUNITY_NIGHTLY_LLM_BUDGET: int = 1000  # fast-model calls per night, 0 = unlimited
    COMMUNITY_MIN_SIZE: int = 3  # smaller clusters merge into a neighbour or wait
    COMMUNITY_FULL_REBUILD_DAYS: int = 7  # full rebuild if the group got new episodes
    COMMUNITY_RESUMMARY_GROWTH: float = 0.3  # rebuild a summary after 30% growth
    COMMUNITY_SUMMARY_MAX_MEMBERS: int = 200  # most connected members fed to the summary
    COMMUNITY_UPDATE_BATCH: int = 10  # changed members folded in per LLM call
    COMMUNITY_LLM_CONCURRENCY: int = 8
    SEARCH_COMMUNITIES_LIMIT: int = 2  # topics returned with /memory/query

    # Nightly instance backups (every group, full fidelity) with rotation
    BACKUP_ENABLED: bool = True
    BACKUP_DIR: str = "/backups"
    BACKUP_HOUR_UTC: int = 2
    BACKUP_KEEP: int = 14  # newest archives kept
    
    @property
    def allowed_origins_list(self) -> List[str]:
        """Parse ALLOWED_ORIGINS string into list"""
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

settings = Settings()
