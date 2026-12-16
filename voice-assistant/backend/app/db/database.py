import logging
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from ..core.config import settings

logger = logging.getLogger(__name__)


def _normalize_database_url(url: str) -> str:
    """Normalize postgres:// (used by some PaaS/Neon configs) to postgresql://."""
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def create_db_engine():
    """Create database engine. In production, fail fast if PostgreSQL is unreachable."""
    db_url = _normalize_database_url(settings.database_url)
    if "postgresql" in db_url:
        try:
            eng = create_engine(
                db_url,
                pool_pre_ping=True,
                pool_size=settings.database_pool_size,
                max_overflow=settings.database_max_overflow,
                pool_timeout=settings.database_pool_timeout,
                pool_recycle=settings.database_pool_recycle,
                connect_args={"connect_timeout": settings.database_pool_timeout},
            )
            with eng.connect() as conn:
                pass
            logger.info("Connected to PostgreSQL database successfully.")
            return eng
        except Exception as e:
            if settings.is_production:
                logger.error(f"PostgreSQL connection failed in production: {e}")
                raise RuntimeError(
                    f"Database connection failed in production environment: {e}"
                ) from e
            logger.warning(
                f"PostgreSQL server not reachable at configured host ({e}). "
                "Falling back to local SQLite database (interview_assistant.db)."
            )
            sqlite_url = "sqlite:///./interview_assistant.db"
            return create_engine(sqlite_url, connect_args={"check_same_thread": False})
    elif "sqlite" in db_url:
        if settings.is_production:
            raise RuntimeError("SQLite is not permitted when ENVIRONMENT=production.")
        return create_engine(db_url, connect_args={"check_same_thread": False})
    else:
        return create_engine(db_url)


engine = create_db_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    """Dependency to get database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()