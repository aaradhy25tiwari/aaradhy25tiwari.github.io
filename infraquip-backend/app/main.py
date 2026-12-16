"""
InfraQuip FastAPI Application — Main Entry Point
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from sqlalchemy.exc import SQLAlchemyError
import logging
import asyncio
import httpx
import os

from app.config import settings
from app.core.rate_limiter import limiter, custom_rate_limit_exceeded_handler
from app.routers import (
    auth, machines, search, vendor, customer,
    enquiries, subscriptions, admin, notifications, categories,
    chat, chatbot, account_requests, public_leads, contact
)

logging.basicConfig(level=logging.INFO if not settings.DEBUG else logging.DEBUG)
logger = logging.getLogger(__name__)


async def self_ping():
    """Background task to ping the app and keep the Render instance alive."""
    url = os.getenv("RENDER_EXTERNAL_URL")
    if not url:
        logger.info("RENDER_EXTERNAL_URL not set; skipping self-ping.")
        return
        
    ping_url = f"{url.rstrip('/')}/health"
    # Render spins down free instances after 15 mins of inactivity. Ping every 14 minutes.
    interval = 14 * 60 

    logger.info(f"Starting self-ping task for {ping_url} every {interval}s")
    async with httpx.AsyncClient() as client:
        while True:
            await asyncio.sleep(interval)
            try:
                response = await client.get(ping_url, timeout=10.0)
                logger.info(f"Self-ping successful: {response.status_code}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Self-ping failed: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup / shutdown events."""
    logger.info(f"Starting {settings.APP_NAME} [{settings.APP_ENV}]")

    # Safe idempotent migration check for enquiry enhancements
    try:
        from app.database import engine
        from sqlalchemy import text
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL lock_timeout = '2s';"))
            await conn.execute(text("SET LOCAL statement_timeout = '5s';"))
            await conn.execute(text("ALTER TABLE enquiries ADD COLUMN IF NOT EXISTS enquiry_number VARCHAR(50);"))
            await conn.execute(text("ALTER TABLE enquiries ADD COLUMN IF NOT EXISTS duration_unit VARCHAR(20);"))
            await conn.execute(text("ALTER TABLE enquiries ADD COLUMN IF NOT EXISTS duration_value INTEGER;"))
            await conn.execute(text("ALTER TABLE enquiries ADD COLUMN IF NOT EXISTS pincode VARCHAR(20);"))
            await conn.execute(text("ALTER TABLE enquiries ADD COLUMN IF NOT EXISTS negotiation_offers JSONB;"))
            await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS idx_enquiries_enquiry_number ON enquiries (enquiry_number);"))
            await conn.execute(text("""
                CREATE TABLE IF NOT EXISTS companies (
                    id UUID PRIMARY KEY,
                    name VARCHAR(300) NOT NULL,
                    gstin VARCHAR(20) UNIQUE,
                    pan VARCHAR(15) UNIQUE,
                    city VARCHAR(100),
                    state VARCHAR(100),
                    is_verified BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_id UUID REFERENCES companies(id) ON DELETE SET NULL;"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_company_primary BOOLEAN NOT NULL DEFAULT TRUE;"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_approved BOOLEAN NOT NULL DEFAULT TRUE;"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_approved_at TIMESTAMPTZ;"))
            await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_approved_by UUID;"))
            await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_users_company_id ON users (company_id);"))
            await conn.execute(text("ALTER TABLE machines ADD COLUMN IF NOT EXISTS is_duplicate_flag BOOLEAN NOT NULL DEFAULT FALSE;"))
            await conn.execute(text("ALTER TABLE machines ADD COLUMN IF NOT EXISTS duplicate_of_machine_id UUID REFERENCES machines(id) ON DELETE SET NULL;"))
            await conn.execute(text("ALTER TABLE machines ADD COLUMN IF NOT EXISTS ownership_docs_requested BOOLEAN NOT NULL DEFAULT FALSE;"))
            await conn.execute(text("ALTER TABLE machines ADD COLUMN IF NOT EXISTS ownership_docs_requested_at TIMESTAMPTZ;"))
            await conn.execute(text("ALTER TABLE machines ADD COLUMN IF NOT EXISTS ownership_docs_note TEXT;"))
            await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_machines_duplicate_flag ON machines (is_duplicate_flag);"))
        logger.info("Enquiries schema columns verified/updated.")
    except Exception as e:
        logger.warning(f"Auto-schema check note: {e}")
        # Verify required columns and unique index are present before permitting startup
        try:
            from app.database import engine
            from sqlalchemy import text
            async with engine.connect() as check_conn:
                res_cols = await check_conn.execute(
                    text("""
                        SELECT a.attname
                        FROM pg_attribute a
                        WHERE a.attrelid = 'enquiries'::regclass
                          AND a.attnum > 0
                          AND NOT a.attisdropped
                          AND a.attname IN ('enquiry_number', 'duration_unit', 'duration_value', 'pincode', 'negotiation_offers');
                    """)
                )
                cols = {row[0] for row in res_cols.fetchall()}
                required_cols = {"enquiry_number", "duration_unit", "duration_value", "pincode", "negotiation_offers"}

                res_user_cols = await check_conn.execute(
                    text("""
                        SELECT a.attname
                        FROM pg_attribute a
                        WHERE a.attrelid = 'users'::regclass
                          AND a.attnum > 0
                          AND NOT a.attisdropped
                          AND a.attname IN ('company_id', 'is_company_primary', 'company_approved');
                    """)
                )
                user_cols = {row[0] for row in res_user_cols.fetchall()}
                required_user_cols = {"company_id", "is_company_primary", "company_approved"}

                res_machine_cols = await check_conn.execute(
                    text("""
                        SELECT a.attname
                        FROM pg_attribute a
                        WHERE a.attrelid = 'machines'::regclass
                          AND a.attnum > 0
                          AND NOT a.attisdropped
                          AND a.attname IN ('is_duplicate_flag', 'duplicate_of_machine_id', 'ownership_docs_requested', 'ownership_docs_note');
                    """)
                )
                machine_cols = {row[0] for row in res_machine_cols.fetchall()}
                required_machine_cols = {"is_duplicate_flag", "duplicate_of_machine_id", "ownership_docs_requested", "ownership_docs_note"}

                res_idx = await check_conn.execute(
                    text("""
                        SELECT 1
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                        WHERE i.indrelid = 'enquiries'::regclass
                          AND a.attname = 'enquiry_number'
                          AND i.indisunique
                          AND i.indisvalid
                          AND i.indisready
                          AND i.indpred IS NULL
                        LIMIT 1;
                    """)
                )
                has_index = res_idx.scalar_one_or_none() is not None

                if (
                    cols != required_cols
                    or user_cols != required_user_cols
                    or machine_cols != required_machine_cols
                    or not has_index
                ):
                    missing = (required_cols - cols) | (required_user_cols - user_cols) | (required_machine_cols - machine_cols)
                    logger.error(
                        f"Schema incompatible after failed migration: missing_columns={missing}, has_index={has_index}"
                    )
                    raise RuntimeError(
                        f"Database schema is incompatible and auto-migration failed: {e}"
                    ) from e
                logger.info("Database schema confirmed compatible despite migration note.")
        except RuntimeError:
            raise
        except Exception as check_err:
            logger.error(f"Failed to verify enquiries schema compatibility: {check_err}")
            raise RuntimeError(
                f"Cannot verify database schema compatibility after migration failure: {e}"
            ) from check_err

    ping_task = asyncio.create_task(self_ping())
    yield
    logger.info("Shutting down...")
    ping_task.cancel()


# ── App Factory ───────────────────────────────────────────────
def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        description="InfraQuip — Construction Equipment Rental & Sales API",
        docs_url="/docs" if settings.DEBUG else None,
        redoc_url="/redoc" if settings.DEBUG else None,
        openapi_url="/openapi.json" if settings.DEBUG else None,
        lifespan=lifespan,
    )

    # ── Rate limiter ──────────────────────────────────────────
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, custom_rate_limit_exceeded_handler)


    # ── Middleware ─────────────────────────────────────────────
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Requested-With"],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts_list)

    # ── Security headers middleware ──────────────────────────────
    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(self)"
        return response

    # ── Global exception handlers ──────────────────────────────
    @app.exception_handler(SQLAlchemyError)
    async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
        logger.error(f"Database error during request {request.method} {request.url.path}: {exc}", exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": "A database error occurred. Please try again later."},
        )

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        logger.error(f"Unhandled exception during request {request.method} {request.url.path}: {exc}", exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": "An unexpected error occurred. Please try again."},
        )

    # ── Health check ───────────────────────────────────────────
    @app.get("/health", tags=["Health"])
    async def health():
        return {"status": "ok", "version": "1.0.0", "env": settings.APP_ENV}

    # ── Register Routers ───────────────────────────────────────
    prefix = settings.API_V1_PREFIX

    app.include_router(auth.router,          prefix=f"{prefix}/auth",          tags=["Authentication"])
    app.include_router(machines.router,      prefix=f"{prefix}/machines",      tags=["Machines"])
    app.include_router(search.router,        prefix=f"{prefix}/search",        tags=["Search"])
    app.include_router(categories.router,    prefix=f"{prefix}/categories",    tags=["Categories"])
    app.include_router(vendor.router,        prefix=f"{prefix}/vendor",        tags=["Vendor Dashboard"])
    app.include_router(customer.router,      prefix=f"{prefix}/customer",      tags=["Customer Dashboard"])
    app.include_router(enquiries.router,     prefix=f"{prefix}/enquiries",     tags=["Enquiries"])
    app.include_router(subscriptions.router, prefix=f"{prefix}/subscriptions", tags=["Subscriptions"])
    app.include_router(notifications.router, prefix=f"{prefix}/notifications", tags=["Notifications"])
    app.include_router(admin.router,              prefix=f"{prefix}/admin",            tags=["Admin"])
    app.include_router(account_requests.router,   prefix=f"{prefix}/account-requests", tags=["Account Requests"])
    app.include_router(chat.router,               prefix=f"{prefix}/chat",             tags=["Chat"])
    app.include_router(chatbot.router,            prefix=f"{prefix}/chatbot",          tags=["Chatbot"])
    app.include_router(public_leads.router,       prefix=f"{prefix}/live-leads",       tags=["Public Leads"])
    app.include_router(contact.router,            prefix=f"{prefix}/contact",          tags=["Contact"])

    return app


app = create_app()
