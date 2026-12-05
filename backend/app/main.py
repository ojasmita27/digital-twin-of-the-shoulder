import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from .config import settings, validate_startup_configuration
from .routers import health, cases, imaging, auth, models, research, registration, evidence
from .storage import close_storage, init_storage


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_startup_configuration()
    init_storage()
    try:
        yield
    finally:
        close_storage()


app = FastAPI(
    title="Digital Twin of the Shoulder API",
    description="Research-oriented FastAPI backend for patient-specific shoulder anatomy reconstruction and preoperative planning.",
    version=settings.VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# CORS configuration: allows explicit configured origins, preview domains, and popular frontend hosting domains
_default_origin_regex = r"^https://([a-zA-Z0-9-]+\.)*(run\.app|onrender\.com|vercel\.app|netlify\.app)$"
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=os.getenv("CORS_ORIGIN_REGEX", _default_origin_regex),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)

# Register routers
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(cases.router)
app.include_router(imaging.router)
app.include_router(models.router)
app.include_router(research.router)
app.include_router(registration.router)
app.include_router(evidence.router)


@app.get("/health")
def root_health():
    return health.get_health()


@app.get("/")
def root():
    is_postgres = bool(settings.DATABASE_URL and settings.DATABASE_URL.strip())
    return {
        "service": settings.SERVICE_NAME,
        "version": settings.VERSION,
        "storage": "postgresql" if is_postgres else "sqlite3",
        "database": "postgresql (active)" if is_postgres else settings.DATABASE_PATH,
        "docs": "/docs",
        "health": "/api/health",
        "cases": "/api/cases",
        "imagingUpload": "/api/cases/{case_id}/imaging/upload",
    }

