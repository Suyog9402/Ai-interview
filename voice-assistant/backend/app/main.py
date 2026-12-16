import os
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from app.api import api_router
from app.db.database import engine, Base
from app.core.config import settings
from app.core.llm_provider import has_any_llm_configured, get_deepgram_key
from app.core.rate_limiter import RateLimitExceeded

# Validate production configuration on startup
settings.validate_production_settings()

# Import all models to ensure they're registered with Base
from app.models import (
    user, qa, interview, candidate, recording, jd, matching, admin, memory
)

# Create database tables for all models
Base.metadata.create_all(bind=engine)

app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    debug=settings.debug
)

# Add CORS middleware (allow all localhost ports and production origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)

# Include API routes
app.include_router(api_router, prefix="/api/v1")


@app.exception_handler(RateLimitExceeded)
async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": exc.detail},
        headers={"Retry-After": str(exc.retry_after)},
    )

@app.get("/")
def read_root():
    return {
        "message": "Interview Assistant API",
        "version": settings.version,
        "docs": "/docs"
    }

@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.get("/ready")
def readiness_check():
    """Readiness probe verifying database connectivity and required API keys."""
    checks = {
        "database": False,
        "llm_provider": has_any_llm_configured(),
        "deepgram": bool(get_deepgram_key()),
        "livekit": bool(
            (settings.livekit_url or os.getenv("LIVEKIT_URL"))
            and (settings.livekit_api_key or os.getenv("LIVEKIT_API_KEY"))
            and (settings.livekit_api_secret or os.getenv("LIVEKIT_API_SECRET"))
        ),
    }
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception as exc:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not_ready", "checks": checks, "error": str(exc)},
        )

    if settings.is_production and not (checks["llm_provider"] and checks["deepgram"] and checks["livekit"]):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not_ready", "checks": checks},
        )

    return {"status": "ready", "checks": checks}