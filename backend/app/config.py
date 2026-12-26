import os
from functools import lru_cache
from typing import List

from pydantic import model_validator, PositiveInt
from pydantic_settings import BaseSettings

PRODUCTION_QDRANT_COLLECTION = "documents"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    class Config:
        env_file = ".env"
        extra = "ignore"
        # A validation error is printed to the deploy log: never with the values,
        # which include every key above and below.
        hide_input_in_errors = True

    # Supabase
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_secret_key: str = ""

    # Qdrant
    qdrant_url: str
    qdrant_api_key: str
    # Staging shares the cluster with production, so it must set its own
    # collection: see `_staging_has_its_own_collection`.
    qdrant_collection: str = PRODUCTION_QDRANT_COLLECTION
    # Background ping interval to keep the Qdrant Cloud cluster from idling
    # into suspension. 0 disables the keep-alive loop. Default 300s (5 min).
    qdrant_keepalive_interval_s: int = 300

    # AI APIs
    # Primary LLM: when OPENROUTER_API_KEY is set it takes over from Kimi
    # direct (see app/services/llm.py). Kimi stays as the fallback path for
    # the evals harness and for deploys that have not switched yet.
    kimi_api_key: str = ""
    openrouter_api_key: str = ""
    openrouter_model: str = "deepseek/deepseek-v4.1-flash"
    # Provider price ceiling sent with every OpenRouter request, in USD per
    # million tokens. OpenRouter refuses to route above it, so a model whose
    # cheap endpoint is down cannot drift to a $1.50/M one. The default sits
    # ~3x over DeepSeek v4.1 Flash list ($0.05 in / $0.20 out, 2026-11-22).
    openrouter_max_price_prompt: float = 0.15
    openrouter_max_price_completion: float = 0.60
    # Optional spend guard for eval and overnight runs: when a path is set,
    # every LLM call appends its usage and estimated cost to that JSONL file,
    # and once the file's total reaches the cap (> 0) calls are refused.
    # Unset in production.
    llm_spend_ledger_path: str = ""
    llm_spend_cap_usd: float = 0.0
    openai_api_key: str = ""

    # URLs
    backend_url: str = "http://localhost:8000"
    frontend_url: str = "http://localhost:3000"

    # CORS - comma-separated list of allowed origins
    # Example: "https://autocoach-rho.vercel.app,http://localhost:3000"
    frontend_origins: str = (
        "https://autocoach-rho.vercel.app,http://localhost:3000,http://127.0.0.1:3000"
    )
    cors_allow_credentials: bool = False

    # Environment: "development", "test", "staging" or "production"
    environment: str = "development"

    # Abuse controls
    # Money lane settings: all production text leaves through OpenRouter.
    openrouter_fallback_model: str = "openai/gpt-4o-mini"
    health_deep_token: str = ""
    # One validated question has at most 2,000 chars each for question, key,
    # explanation and quote, plus four 500-char options: <= 10,000 chars.
    # 2,048 output tokens covers the single-question test fixtures; the
    # response validator rejects an incomplete response rather than retrying forever.
    quiz_model_max_tokens: int = 2048
    quiz_prompt_max_tokens: int = 50_000
    openrouter_max_price_embedding: float = 0.02
    quiz_request_timeout_seconds: float = 20.0
    model_request_timeout_seconds: float = 180.0
    admin_emails: str = ""
    max_document_mb: int = 20
    max_documents_per_user: int = 2
    max_quiz_sessions_per_day: int = 5
    # Review sessions do not use up the quiz count, so they have their own cap.
    review_sessions_daily_limit: int = 5
    quiz_requests_per_minute: int = 60

    # Adaptive loop / async generation
    # If a question row is stuck in 'generating' status for longer than this,
    # the next /next request marks it 'failed' and re-triggers generation.
    # 30s = ~6x the LLM p95; tune via env without redeploying.
    generation_stale_ttl_seconds: int = 30
    # Long-poll cap on GET /next. Higher than typical p95 LLM, lower than
    # browser request timeouts.
    next_question_max_wait_ms: int = 10000
    # Verified generation: a blind solver from a different model family than
    # the generator must pick the key from the passages alone. $0.10 in /
    # $0.50 out per million tokens on OpenRouter (2026-11-22).
    quiz_verifier_model: str = "openai/gpt-6-luna"
    # Q1 is generated inside the create-session request, so by default it
    # gets only the free checks (structure + verbatim quote), not the solver
    # call. Questions 2+ are generated in the background and always get both.
    quiz_verify_first_question: bool = False

    # Langfuse / observability
    # All optional — when any of the three credentials below is missing, the
    # observability module enters its NOOP path and `@observe()` decorators
    # become no-ops.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""
    langfuse_environment: str = "development"
    # Fraction of traces exported, 0.0-1.0. 1.0 = today's unsampled behaviour;
    # turn it down from the env if live traffic outgrows the Cloud free tier.
    langfuse_sample_rate: float = 1.0

    # Sentry
    sentry_dsn: str | None = None

    # Parser memory is budgeted per child; excess callers wait for a slot.
    extraction_children_limit: PositiveInt = 2

    @model_validator(mode="after")
    def _hosted_models_use_openrouter(self):
        if "RAILWAY_ENVIRONMENT_NAME" in os.environ and not self.is_hosted:
            raise ValueError("RAILWAY_ENVIRONMENT_NAME forbids test/development mode")
        if self.is_hosted and not self.openrouter_api_key.strip():
            raise ValueError("OPENROUTER_API_KEY is required in hosted environments")
        if self.openrouter_max_price_prompt < 0 or self.openrouter_max_price_completion < 0:
            raise ValueError("Model price ceilings must be nonnegative")
        if self.quiz_model_max_tokens < 1 or self.quiz_prompt_max_tokens < 1:
            raise ValueError("Quiz model bounds must be positive")
        if self.openrouter_max_price_embedding < 0 or self.model_request_timeout_seconds <= 0 or self.quiz_request_timeout_seconds <= 0:
            raise ValueError("Embedding price and model timeout must be valid")
        return self

    @property
    def is_hosted(self) -> bool:
        return str(getattr(self, "environment", "development")).strip().lower() not in {"test", "development"}

    @model_validator(mode="after")
    def _staging_has_its_own_collection(self):
        """Refuse to start rather than read, overwrite and delete production's
        vectors from staging."""
        if (
            self.environment.strip().lower() == "staging"
            and self.qdrant_collection.strip() == PRODUCTION_QDRANT_COLLECTION
        ):
            raise ValueError(
                f"ENVIRONMENT is staging, but the vector collection is "
                f"'{PRODUCTION_QDRANT_COLLECTION}', which belongs to production. "
                "Set QDRANT_COLLECTION to a name of its own, for example documents_staging."
            )
        return self

    def get_admin_emails(self) -> set[str]:
        """Return normalized emails eligible for the counted admin plan."""
        return {
            email.strip().lower()
            for email in self.admin_emails.split(",")
            if email.strip()
        }

    def get_cors_origins(self) -> List[str]:
        """Build list of allowed CORS origins based on environment."""
        origins: List[str] = [
            "https://autocoach-rho.vercel.app",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]

        # Add comma-separated origins from FRONTEND_ORIGINS (primary method)
        if self.frontend_origins:
            for origin in self.frontend_origins.split(","):
                origin = origin.strip()
                # Remove trailing slashes for consistency
                origin = origin.rstrip("/")
                if origin and origin not in origins:
                    origins.append(origin)

        # Add frontend_url if set (backward compat / fallback)
        if self.frontend_url:
            url = self.frontend_url.strip().rstrip("/")
            if url and url not in origins:
                origins.append(url)

        # Safety: ensure we have at least localhost if nothing else is configured
        if not origins:
            origins = ["http://localhost:3000"]

        return origins


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
