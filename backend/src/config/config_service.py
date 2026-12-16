# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
from typing import Any, Literal

import google.auth
from google.auth.exceptions import DefaultCredentialsError
from pydantic import Field, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigService(BaseSettings):
    """Manages application configuration using Pydantic.
    It automatically reads from environment variables, provides type safety,
    and fails fast if critical settings are missing.
    """

    # This tells Pydantic to look for a .env file for local development.
    # In production (e.g., Cloud Run), where this file doesn't exist,
    # Pydantic will automatically and correctly fall back to using
    # system environment variables.
    # The path is relative to this file's location (src/config/).
    model_config = SettingsConfigDict(
        case_sensitive=True,
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Core Project Settings ---
    PROJECT_ID: str = ""
    LOCATION: str = "global"
    ENVIRONMENT: str = "development"
    FRONTEND_URL: str = "http://localhost:4200"
    BACKEND_URL: str = "http://localhost:8080"
    IZUMI_AGENT_URL: str = "http://izumi-agent:8080"
    LOG_LEVEL: str = "INFO"
    INIT_VERTEX: bool = True
    # The admin version banner reads releases from this fork, not upstream.
    GITHUB_RELEASE_REPO: str = "TheWeatherCompany/gcc-creative-studio"
    GITHUB_TOKEN: str = ""

    # --- Feature flags ---
    # Upstream's agents (agent chat, workbench, projects, storyboards) and
    # workflows ship unmounted until each has had its own auth review.
    ENABLE_AGENTS: bool = False
    ENABLE_WORKFLOWS: bool = False
    # Upstream's private-first routing lands generations in My Workspace until
    # promoted. False keeps today's shared routing; flipping it needs a notice
    # to the creative team first.
    GENERATION_PRIVATE_FIRST: bool = False

    # --- Google Identity ---
    GOOGLE_TOKEN_AUDIENCE: str = ""
    ALLOWED_ORGS_STR: str = Field(
        default="", alias="IDENTITY_PLATFORM_ALLOWED_ORGS"
    )
    ALLOWED_EMAILS_STR: str = Field(default="", alias="ALLOWED_EMAILS")

    # --- Generation Concurrency ---
    # Size of the shared ThreadPoolExecutor that runs blocking generation work
    # (Veo, Imagen, etc.). The true ceiling is NOT this number: it is the
    # Vertex Veo per-project/region online-prediction quota. Raising this beyond
    # ~4 only helps if there is confirmed quota headroom, otherwise the extra
    # workers just queue against the same quota and fail. Override via the
    # GENERATION_MAX_WORKERS env var (e.g. on Cloud Run) after a quota check.
    GENERATION_MAX_WORKERS: int = 4

    # Per-user fairness cap: the maximum number of in-flight (PROCESSING)
    # generations a single user may have at once, counted separately per media
    # type (so images and videos get their own allowance rather than competing
    # for one). This keeps one user from occupying every slot of the shared
    # GENERATION_MAX_WORKERS pool and starving other users. Override via the
    # GENERATION_MAX_PER_USER env var.
    #
    # Read GENERATION_EFFECTIVE_MAX_PER_USER, not this value: the cap only means
    # anything if it stays below the pool size, and with the default pool of 4 a
    # requested cap of 5 would be a no-op. The computed property below enforces
    # that, so this can be tuned for the production pool (12) without inverting
    # the invariant for local dev, which uses the defaults.
    GENERATION_MAX_PER_USER: int = 5

    # --- Job Dispatch ---
    # "in_process" runs generation jobs on this process's thread pool: the
    # default, and what local dev and tests use. "cloud_tasks" enqueues each
    # job to JOB_TASKS_QUEUE, which POSTs it to JOB_WORKER_URL.
    JOB_DISPATCH_MODE: Literal["in_process", "cloud_tasks"] = "in_process"
    # Full queue path: projects/<project>/locations/<region>/queues/<name>.
    JOB_TASKS_QUEUE: str = ""
    # Base URL of the service that runs jobs. Also the OIDC audience the
    # internal job endpoints require.
    JOB_WORKER_URL: str = ""
    # Identity Cloud Tasks and Cloud Scheduler sign their OIDC tokens as. The
    # internal job endpoints accept tokens from this service account only.
    JOB_TASKS_INVOKER_SA: str = ""
    # How long Cloud Tasks waits for one attempt. Keep it at or below the
    # worker's Cloud Run request timeout, and keep 2 attempts of it inside
    # STUCK_JOB_STALE_AFTER (src/common/job_policy.py).
    JOB_DISPATCH_DEADLINE_SECONDS: int = 900

    # --- Okta ---
    # Phase 1 (no API Access Management): the org authorization server, e.g.
    # "https://your-org.okta.com", with the SPA client ID as the audience.
    # Phase 2: a custom authorization server, e.g.
    # "https://your-org.okta.com/oauth2/creative-studio" with audience
    # "api://creative-studio". Nothing but these two values changes.
    OKTA_ISSUER: str = ""
    OKTA_AUDIENCE: str = ""
    # Optional. When set, a `cid` claim present on the token must match.
    OKTA_CLIENT_ID: str = ""
    # Optional override. Leave unset and OKTA_JWKS_URI derives the correct
    # endpoint for either issuer shape.
    OKTA_JWKS_URI_OVERRIDE: str = ""
    # JSON object mapping Okta group name -> application role. The value may
    # be a single role or a list, for a group that should confer several, e.g.
    # {"<your admin group>": "admin",
    #  "<your user group>": "user",
    #  "<your workflow group>": ["user", "workflows"]}
    OKTA_GROUP_ROLE_MAP_STR: str = Field(
        default="", alias="OKTA_GROUP_ROLE_MAP"
    )

    # --- Storage ---
    # The defaults will be set in the validator below to prevent recursion.
    GENMEDIA_BUCKET: str = ""

    # --- Gemini ---
    GEMINI_MODEL_ID: str = "gemini-4-argon"
    GEMINI_AUDIO_ANALYSIS_MODEL_ID: str = "gemini-4-argon"
    GEMINI_AUDIO_REWRITER_MODEL_ID: str = "gemini-3.1-pro-preview"
    NANO_BANANA_3_MODEL_ID: str = "gemini-nano-banana-3"
    NANO_BANANA_3_LOCATION: str = "global"

    # --- Database Configuration ---
    INSTANCE_CONNECTION_NAME: str = ""
    DB_USER: str = "postgres"
    DB_PASS: str = "password"
    DB_NAME: str = "creative_studio"
    USE_CLOUD_SQL_AUTH_PROXY: bool = False
    DB_HOST: str = "localhost"
    DB_PORT: str = "5432"
    # Which Cloud SQL address the connector dials. PRIVATE needs the service
    # to be on a VPC that can reach the instance's private IP.
    DB_IP_TYPE: Literal["PUBLIC", "PRIVATE"] = "PUBLIC"

    # --- Database Migrations ---
    # Whether each process runs `alembic upgrade head` (under the shared
    # advisory lock) before serving. Set false when migrations run out of band
    # in a maintenance window; startup then only checks that the database is
    # at this image's head, and refuses to serve if it is behind.
    RUN_MIGRATIONS_ON_STARTUP: bool = True

    # --- Veo ---
    VEO_MODEL_ID: str = "veo-3.1-generate-001"

    # --- VTO ---
    VTO_MODEL_ID: str = "virtual-try-on-001"

    # --- Lyria ---
    LYRIA_MODEL_VERSION: str = "lyria-002"
    LYRIA_PROJECT_ID: str = ""

    # --- Imagen ---
    MODEL_IMAGEN_PRODUCT_RECONTEXT: str = (
        "imagen-product-recontext-preview-06-30"
    )
    IMAGEN_GENERATED_SUBFOLDER: str = "generated_images"
    IMAGEN_EDITED_SUBFOLDER: str = "edited_images"
    IMAGEN_RECONTEXT_SUBFOLDER: str = "recontext_images"

    # --- Email Service ---
    SENDER_EMAIL: str = (
        ""  # The email address to send from (e.g., no-reply@your-domain.com)
    )
    ADMIN_USER_EMAIL: str = "system"

    # --- Agent Auth ---
    AGENT_ENGINE_RESOURCE_NAME: str = ""
    AGENT_LOCATION: str = "us-central1"
    AGENT_ENGINE_USER_AUTH_TOKEN_KEY: str = "user_auth_token"
    # Talk to a local Izumi (ADK api_server) container at IZUMI_AGENT_URL
    # instead of Vertex AI Agent Engine. Leave unset to derive it from
    # ENVIRONMENT ("local" => local container); set explicitly to force it.
    USE_LOCAL_IZUMI_AGENT: bool | None = None

    @property
    def IS_LOCAL_IZUMI_AGENT(self) -> bool:
        """True when the agent chat should target the local Izumi container."""
        if self.USE_LOCAL_IZUMI_AGENT is not None:
            return self.USE_LOCAL_IZUMI_AGENT
        return self.ENVIRONMENT.strip().lower() == "local"

    # --- Workflows ---
    WORKFLOWS_LOCATION: str = "us-central1"
    WORKFLOWS_EXECUTOR_URL: str = (
        "http://localhost:8080"  # This service could be deployed alone in the future
    )
    BACKEND_SERVICE_ACCOUNT_EMAIL: str = ""

    # --- Workflow queue, retries and checkpoints ---
    # Global cap of concurrently RUNNING runs (no per-user cap).
    MAX_RUNNING_WORKFLOWS: int = Field(default=8, ge=1)
    # Failure-driven L3 re-queues per step (continuations excluded).
    WORKFLOW_MAX_STEP_ATTEMPTS: int = Field(default=5, ge=1)
    # Wall time of one step across in-progress continuations.
    WORKFLOW_MAX_STEP_DURATION_SECONDS: int = Field(default=1800, ge=1)
    # Failure-driven GCP executions per run.
    WORKFLOW_MAX_RUN_EXECUTIONS: int = Field(default=10, ge=1)
    # Run age cap, excluding the time spent waiting for a session.
    WORKFLOW_MAX_RUN_AGE_HOURS: int = Field(default=24, ge=1)
    WORKFLOW_MAX_SESSION_WAIT_DAYS: int = Field(default=7, ge=1)
    # L3 backoff (exponential with jitter, capped).
    WORKFLOW_RETRY_BASE_SECONDS: int = Field(default=30, ge=1)
    WORKFLOW_RETRY_MAX_SECONDS: int = Field(default=900, ge=1)
    # YAML http.post timeout; equals the Cloud Run request limit.
    WORKFLOW_STEP_HTTP_TIMEOUT_SECONDS: int = Field(default=300, ge=1)
    # Executor poll budget per request; STEP_IN_PROGRESS once exceeded.
    WORKFLOW_GEN_POLL_TIMEOUT_SECONDS: int = Field(default=270, ge=1)
    WORKFLOW_DISPATCH_TICK_MIN_INTERVAL_SECONDS: int = Field(default=10, ge=0)
    # Fernet key (or comma-separated MultiFernet keys) for short-lived token storage.
    WORKFLOW_TOKEN_ENCRYPTION_KEY: str = ""

    @model_validator(mode="before")
    @classmethod
    def get_default_project_id(cls, values: Any) -> Any:
        """Sets the default PROJECT_ID from ADC if not provided in the environment."""
        if not values.get("PROJECT_ID"):
            try:
                _, project_id = google.auth.default()
                if project_id:
                    values["PROJECT_ID"] = project_id
            except DefaultCredentialsError:
                pass  # Fail gracefully, let required fields catch this if needed.
        return values

    @field_validator("ENVIRONMENT", mode="before")
    @classmethod
    def default_environment_if_empty(cls, v: Any) -> Any:
        """Sets ENVIRONMENT to default 'development' if empty or whitespace."""
        if v is None or not str(v).strip():
            return "development"
        return str(v).strip()

    @field_validator("DB_IP_TYPE", mode="before")
    @classmethod
    def normalize_db_ip_type(cls, v: Any) -> Any:
        """Accepts any case, and an empty value as the PUBLIC default."""
        if isinstance(v, str):
            return v.strip().upper() or "PUBLIC"
        return v

    @field_validator("JOB_WORKER_URL", mode="before")
    @classmethod
    def strip_worker_url_trailing_slash(cls, v: Any) -> Any:
        """Normalizes the URL once so every OIDC audience check agrees."""
        return v.rstrip("/") if isinstance(v, str) else v

    # <<< FIX 2: New validator to handle dependent default values >>>
    @model_validator(mode="after")
    def set_dependent_defaults(self) -> "ConfigService":
        """Sets default values for fields that depend on other fields (like PROJECT_ID),
        after the initial values have been loaded and validated.
        """
        if not self.PROJECT_ID:
            raise ValueError(
                "PROJECT_ID could not be determined. Please set it via environment variable.",
            )

        # If these fields were not set by environment variables, set their default now.
        if not self.GENMEDIA_BUCKET:
            self.GENMEDIA_BUCKET = f"{self.PROJECT_ID}-assets"

        return self

    @model_validator(mode="after")
    def require_job_queue_settings(self) -> "ConfigService":
        """Fails fast rather than failing every job at enqueue time."""
        if self.JOB_DISPATCH_MODE == "cloud_tasks":
            missing = [
                name
                for name in (
                    "JOB_TASKS_QUEUE",
                    "JOB_WORKER_URL",
                    "JOB_TASKS_INVOKER_SA",
                )
                if not getattr(self, name)
            ]
            if missing:
                raise ValueError(
                    "JOB_DISPATCH_MODE=cloud_tasks needs " + ", ".join(missing)
                )
        return self

    @computed_field
    @property
    def OKTA_JWKS_URI(self) -> str:
        """The JWKS endpoint for the configured issuer.

        The two Okta issuer shapes put the keys in different places. The org
        authorization server ("https://your-org.okta.com") serves them from
        /oauth2/v1/keys, while a custom authorization server
        ("https://your-org.okta.com/oauth2/creative-studio") serves them from
        <issuer>/v1/keys. Deriving this rather than hardcoding it is what
        keeps the phase 2 cutover to a pair of config values.
        """
        if self.OKTA_JWKS_URI_OVERRIDE:
            return self.OKTA_JWKS_URI_OVERRIDE

        issuer = self.OKTA_ISSUER.rstrip("/")
        if not issuer:
            return ""
        if "/oauth2/" in issuer:
            return f"{issuer}/v1/keys"
        return f"{issuer}/oauth2/v1/keys"

    @computed_field
    @property
    def OKTA_GROUP_ROLE_MAP(self) -> dict[str, list[str]]:
        """Parsed group-to-role mapping.

        A malformed value is a deployment error, not something to paper over
        at request time, so this raises rather than silently returning {} and
        locking every user out with an empty role set.

        Each value may be a single role or a list of roles. Some roles gate
        only a narrow set of routes, so a group meant for people who also need
        ordinary access has to confer more than one.
        """
        raw = self.OKTA_GROUP_ROLE_MAP_STR.strip()
        if not raw:
            return {}

        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError(
                "OKTA_GROUP_ROLE_MAP must be a JSON object mapping group "
                "name to a role or list of roles.",
            )

        mapping: dict[str, list[str]] = {}
        for group, value in parsed.items():
            if isinstance(value, str):
                roles = [value]
            elif isinstance(value, list):
                roles = [str(role) for role in value]
            else:
                raise ValueError(
                    f"OKTA_GROUP_ROLE_MAP value for {group!r} must be a role "
                    "name or a list of role names.",
                )
            mapping[str(group)] = roles
        return mapping

    # This computed field cleanly separates the raw string from the processed set.
    @computed_field
    @property
    def ALLOWED_ORGS(self) -> set[str]:
        return set(
            org.strip().lower()
            for org in self.ALLOWED_ORGS_STR.split(",")
            if org.strip()
        )

    @computed_field
    @property
    def ALLOWED_EMAILS(self) -> set[str]:
        return set(
            email.strip().lower()
            for email in self.ALLOWED_EMAILS_STR.split(",")
            if email.strip()
        )

    @computed_field
    @property
    def VIDEO_BUCKET(self) -> str:
        return f"{self.GENMEDIA_BUCKET}/videos"

    @computed_field
    @property
    def IMAGE_BUCKET(self) -> str:
        return f"{self.GENMEDIA_BUCKET}/images"

    @computed_field
    @property
    def GENERATION_EFFECTIVE_MAX_PER_USER(self) -> int:
        """The per-user in-flight cap actually enforced.

        Clamped to one below GENERATION_MAX_WORKERS so the cap always leaves at
        least one worker for someone else. Without the clamp, any environment
        where the requested cap meets or exceeds the pool size (including the
        defaults) would let one user take every worker.
        """
        return min(
            self.GENERATION_MAX_PER_USER,
            max(1, self.GENERATION_MAX_WORKERS - 1),
        )


# Create a single, cached instance of the settings to be used throughout the app.
config_service = ConfigService()
