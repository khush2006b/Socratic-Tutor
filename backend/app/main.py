import logging
import shutil
from contextlib import asynccontextmanager  # this is used for the lifespan context manager means th

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .routers import problems, tutor, hints, sessions, notes, execute, dashboard
from .services.llm import model_chain

# ── Logging ────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# ── Lifespan ───────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Startup: report configuration problems early.
    Shutdown: clean up resources.
    """
    settings = get_settings()
    logger.info("SocraticDS backend starting — env=%s", settings.app_env)
    logger.info("Gemini models: %s", " → ".join(model_chain()))

    if not settings.gemini_api_keys:
        logger.error("No Gemini API key — set GEMINI_API_KEY_1 in backend/.env")
    if settings.gemini_model.startswith(("gemini-1.", "gemini-2.0", "gemini-2.5-flash"))             and not settings.gemini_model.startswith("gemini-2.5-flash-lite"):
        logger.warning(
            "GEMINI_MODEL=%s is retired or rerouted by Google — update backend/.env",
            settings.gemini_model,
        )
    if not settings.auth_required:
        logger.warning("Auth is OFF (no Supabase configured) — local development only")
    if settings.code_execution_enabled:
        if settings.execution_backend == "docker":
            logger.info("Code execution: isolated Docker containers")
            if not shutil.which("docker"):
                logger.error("EXECUTION_BACKEND=docker but docker was not found — execution will fail")
        else:
            logger.warning("Code execution is ON and unsandboxed — do not expose this server publicly")

    yield

    logger.info("SocraticDS backend shutting down")


# ── App factory ────────────────────────────────────────────────────

def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="SocraticDS API",
        description="Adaptive Socratic DSA tutoring backend",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # CORS — allow frontend dev server and production domain
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Session-Id"],   # must be listed for JS to read custom headers
    )

    # Register routers
    app.include_router(problems.router)
    app.include_router(tutor.router)
    app.include_router(hints.router)
    app.include_router(sessions.router)
    app.include_router(notes.router)
    app.include_router(execute.router)
    app.include_router(dashboard.router)

    @app.get("/health", tags=["health"])
    async def health_check():
        """Health check endpoint for deployment monitoring."""
        return {
            "status": "ok",
            "model": settings.gemini_model,
            "env": settings.app_env,
        }

    return app


app = create_app()
