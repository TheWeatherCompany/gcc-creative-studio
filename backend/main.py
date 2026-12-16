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

# --- Setup Logging Globally First ---
from src.config.logger_config import setup_logging

setup_logging()

import logging

logger = logging.getLogger(__name__)
# Register SQLAlchemy event listeners
from src.common import events  # noqa: F401

# The hidden features' tables stay registered while their routers are not
# mounted: alembic/env.py autogenerates from Base.metadata after importing
# main, and would otherwise propose dropping them. Models only, no services.
from src.agents import agent_chat_event_model  # noqa: F401
from src.agents import agent_session_model  # noqa: F401
from src.projects.schema import project_model  # noqa: F401
from src.workbench.schema import timeline_model  # noqa: F401

from contextlib import asynccontextmanager
from os import getenv

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.admin.admin_controller import router as admin_router
from src.audios.audio_controller import router as audio_router
from src.brand_guidelines.brand_guideline_controller import (
    router as brand_guideline_router,
)
from src.common.generation_executor import fail_inflight_jobs
from src.common.log_utils import sanitize_for_log
from src.config.config_service import config_service
from src.galleries.gallery_controller import router as gallery_router
from src.generation_options.generation_options_controller import (
    router as generation_options_router,
)
from src.images.imagen_controller import router as imagen_router
from src.jobs.dispatch import build_executor
from src.jobs.internal_jobs_controller import router as internal_jobs_router
from src.media_templates.media_templates_controller import (
    router as media_template_router,
)
from src.multimodal.gemini_controller import router as gemini_router
from src.source_assets.source_asset_controller import (
    router as source_asset_router,
)
from src.tags.tags_controller import router as tags_router
from src.users.user_controller import router as user_router
from src.videos.veo_controller import router as video_router
from src.workflows.workflow_controller import router as workflow_router
from src.workflows_executor.workflows_executor_controller import (
    router as workflows_executor_router,
)
from src.workspaces.workspace_controller import router as workspace_router
from src.folders.folder_controller import router as folder_router


def configure_cors(app):
    """Configures CORS middleware based on the environment."""
    raw_env = config_service.ENVIRONMENT
    environment = (
        raw_env.strip() if raw_env and raw_env.strip() else "development"
    ).lower()
    allowed_origins = []

    if environment == "production":
        frontend_url = getenv("FRONTEND_URL")
        if not frontend_url:
            raise ValueError(
                "FRONTEND_URL environment variable not set in production"
            )
        allowed_origins.append(frontend_url)
    elif environment in ["development", "test", "local"]:
        allowed_origins.append("*")  # Allow all origins in development
    else:
        raise ValueError(
            f"Invalid ENVIRONMENT: {environment}. Must be 'production', 'development' or 'local'",
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=environment == "production",
        allow_methods=["*"],
        allow_headers=["*"],
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan context manager for the FastAPI application.
    Handles startup and shutdown logic.
    """
    # --- Startup ---
    logger.info("Starting up application...")

    # Refuse to serve on an unusable Okta configuration. Uncaught on purpose:
    # every value it checks is otherwise read lazily per request, so a typo in
    # OKTA_GROUP_ROLE_MAP would present as a 500 on every authenticated call
    # with nothing at deploy time to point at it. Failing here means Cloud Run
    # keeps traffic on the previous revision instead.
    from src.auth.okta_verifier import validate_configuration

    validate_configuration()

    # Advisory only. Logs early if ADC looks broken, which saves guessing when
    # the first Vertex or Storage call fails instead. It cannot gate startup:
    # the check needs resourcemanager.projects.get, which the Cloud Run runtime
    # service account is not granted, so in a deployed environment this is
    # expected to warn. Locally it catches expired credentials.
    try:
        from src.common.adc_health_check import check_adc_authentication

        check_adc_authentication()
    except Exception as e:
        logger.warning(f"ADC authentication check did not pass: {e}")

    # Run Database Migrations
    try:
        from src.database_migrations import run_pending_migrations

        await run_pending_migrations()
    except Exception as e:
        logger.error(f"Failed to run database migrations: {e}")
        # We might want to stop startup here if migrations fail
        raise e

    logger.info("Creating ThreadPoolExecutor...")
    # Create the pool and attach it to the app's state. The worker count is
    # env-overridable via GENERATION_MAX_WORKERS. Note the real ceiling is the
    # Vertex Veo per-project/region online-prediction quota, not this pool:
    # raising it beyond ~4 requires confirmed quota headroom, otherwise the
    # extra workers simply contend for the same quota.
    # That holds for the default in-process mode. With
    # JOB_DISPATCH_MODE=cloud_tasks, generation jobs only enqueue here and run
    # on the worker; the queue's max_concurrent_dispatches (Terraform) is the
    # quota guard. Brand guidelines still run on this pool.
    app.state.executor = build_executor()

    # Register workflow session store + dispatcher hooks.
    from src.auth.auth_guard import (
        clear_post_auth_hooks,
        register_post_auth_hook,
    )
    from src.auth.iam_signer_credentials_service import (
        shutdown_signing_executor,
    )
    from src.workflows.queue.run_state_service import set_dispatch_hook
    from src.workflows.queue.workflow_dispatcher import (
        drain_post_auth_tasks,
        run_default_dispatch,
        schedule_post_auth_session,
    )

    # The post-auth hook stores every caller's token for Cloud Workflows, so
    # it only runs while workflows are enabled.
    if config_service.ENABLE_WORKFLOWS:
        register_post_auth_hook(schedule_post_auth_session)
        set_dispatch_hook(run_default_dispatch)

    try:
        yield
    finally:
        clear_post_auth_hooks()
        set_dispatch_hook(None)

        logger.info("Application shutdown terminating")

        # Fail this process's in-flight jobs before anything that can wait:
        # the post-auth drain and shutdown(wait=True) both block, and on
        # Cloud Run SIGKILL usually lands first. The shared engine is never
        # disposed here, so it is still usable.
        await fail_inflight_jobs(app.state.executor.inflight_job_ids())

        await drain_post_auth_tasks()
        shutdown_signing_executor()

        logger.info("Closing ThreadPoolExecutor...")
        # Queued jobs were just marked failed, so don't start them.
        app.state.executor.shutdown(wait=True, cancel_futures=True)
        logger.info("Closing Cloud SQL Python Connector...")
        try:
            from src.database import cleanup_connector

            await cleanup_connector()
        except Exception as e:
            logger.error(f"Error during database connector cleanup: {e}")


app = FastAPI(
    lifespan=lifespan,
    title="Creative Studio API",
    description="""GenMedia Creative Studio is an app that highlights the capabilities
    of Google Cloud Vertex AI generative AI creative APIs, including Imagen, Veo, Lyria, Chirp and more! 🚀""",
)


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    """This is the global 'catch-all' exception handler.
    It catches any exception that is not specifically handled by other exception handlers.
    """
    # Log the full error for debugging purposes
    logger.error(
        "Unhandled exception for request %s %s: %s",
        request.method,
        sanitize_for_log(request.url),
        sanitize_for_log(exc),
        exc_info=True,
    )

    # Return a standardized 500 Internal Server Error response
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "An internal server error occurred."},
    )


@app.get("/", tags=["Health Check"])
async def root():
    return "You are calling Creative Studio Backend"


configure_cors(app)

app.include_router(imagen_router)
app.include_router(admin_router)
app.include_router(audio_router)
app.include_router(video_router)
app.include_router(gallery_router)
app.include_router(gemini_router)
app.include_router(user_router)
app.include_router(generation_options_router)
app.include_router(media_template_router)
app.include_router(source_asset_router)
app.include_router(tags_router)
app.include_router(workspace_router)
app.include_router(brand_guideline_router)
if config_service.ENABLE_WORKFLOWS:
    app.include_router(workflow_router)
    app.include_router(workflows_executor_router)
# Imported only when enabled: the agent service calls vertexai.init at import,
# and the projects controller imports it.
if config_service.ENABLE_AGENTS:
    from src.agents.agent_controller import router as agent_router
    from src.projects.project_controller import (
        projects_router,
        storyboards_router,
    )
    from src.workbench.workbench_controller import router as workbench_router

    app.include_router(workbench_router)
    app.include_router(agent_router)
    app.include_router(storyboards_router)
    app.include_router(projects_router)
app.include_router(folder_router)
app.include_router(internal_jobs_router)
